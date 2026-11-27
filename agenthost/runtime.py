# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Agent host: runs agents on delegated work items through the engine's MCP surface (docs/17 in the research workspace).

The host sits outside the system of record's trust boundary. A run holds one capability token and reaches the engine
only through `sor.mcp_server.Server`, the same JSON-RPC tools an external MCP client gets, so the kernel re-authorizes
every call against the agent and its capability. The host keeps an append-only activity stream per run:
- brief: what was delegated, frozen at delegation time;
- thought: the agent's own account (a claim, not a fact);
- action: a tool call and its outcome; boundary: a call the engine refused;
- handback: the agent's report; verified: the host's check of that report against the record;
- human: an instruction, a stop; system: waiting, resumed, interrupted; error.
A run's state is derived from its events, never asserted by the agent. The record, not the stream, is the truth.

Planners are generators. They yield Call, Thought, HandBack and Wait; the host answers Call with a Result and Wait
with the change set's review decision. The built-in planner is deterministic; the Claude planner is optional.
"""
import json
import os
import secrets
import threading
import time
import traceback

WRITE_TOOLS = {"open_change_set", "apply_intent", "submit_for_review", "commit_change_set", "abandon_change_set",
               "request_external_confirmation"}
TERMINAL = {"done", "handed_back", "stopped", "failed", "interrupted"}
REFUSALS = {"Denied", "Rejected", "Conflicted", "Stale", "InvalidRequest", "NotFound"}


# ---------------------------------------------------------------------- what planners yield
class Call:
    def __init__(self, tool, args=None):
        self.tool, self.args = tool, args or {}


class Thought:
    def __init__(self, text):
        self.text = text


class HandBack:
    """The agent's report to its delegator: submitted (waiting for signatures), committed, or blocked."""
    def __init__(self, outcome, summary, change_set=None, questions=None):
        self.outcome, self.summary, self.change_set, self.questions = outcome, summary, change_set, questions or []


class Wait:
    """Park the run until the change set's reviewers act; the host resumes it with their decision."""
    def __init__(self, change_set):
        self.change_set = change_set


class Result:
    def __init__(self, data, ok):
        self.data, self.ok = data, ok

    def __getitem__(self, key):
        return self.data[key]

    def get(self, key, default=None):
        return self.data.get(key, default) if isinstance(self.data, dict) else default


# ---------------------------------------------------------------------- runs
DEFAULT_MAX_CALLS = 80          # tool calls one run may make (set per delegation); a model planner hands back at it
MAX_CALLS_CEILING = 300


class Run:
    def __init__(self, rid, agent, requester, sponsor, work_item, capability, token, planner, brief, started):
        self.id, self.agent, self.requester, self.sponsor = rid, agent, requester, sponsor
        self.work_item, self.capability, self.token, self.planner = work_item, capability, token, planner
        self.brief, self.started = brief, started
        self.events, self.change_set, self.waiting_on, self.opened = [], None, None, set()
        self.stop_requested, self.abandon_on_stop, self.stopped_by, self.inbox = None, False, None, []
        self.gen, self.thread, self.ended = None, None, None
        self.cad = None                                   # the run's CAD workspace session, made on first use

    @property
    def state(self):
        """Derived from the activity stream: the last event that says something about the run decides."""
        for e in reversed(self.events):
            kind = e["kind"]
            if kind == "system" and e.get("state"):
                return e["state"]
            if kind == "error":
                return "failed"
            if kind == "handback" and e["outcome"] != "submitted":
                return "done" if e["outcome"] == "committed" else "handed_back"
        return "running" if self.events else "queued"

    def header(self):
        return {"id": self.id, "agent": self.agent, "requester": self.requester, "sponsor": self.sponsor,
                "work_item": self.work_item, "capability": self.capability, "planner": self.planner,
                "started": self.started, "ended": self.ended, "change_set": self.change_set, "state": self.state,
                "task": self.brief.get("task"), "change": self.brief.get("change"), "events": len(self.events)}


class Host:
    """Starts, drives, parks, resumes and stops agent runs; persists each run as JSON lines."""

    def __init__(self, kernel, lock, store_dir=None, pace=0.0, on_write=None, planners=None):
        self.k, self.lock, self.store_dir, self.pace, self.on_write = kernel, lock, store_dir, pace, on_write
        self.planners = planners if planners is not None else default_planners()
        self.runs = {}
        self._guard = threading.RLock()
        # CAD workspaces (agenthost/cad_tools.py): one folder per run, files named without paths
        import tempfile
        self.workspace_root = os.path.join(store_dir, "workspaces") if store_dir else tempfile.mkdtemp(prefix="sor-ws-")
        if store_dir:
            os.makedirs(store_dir, exist_ok=True)
            self._load()

    # ------------------------------------------------------------------ delegation
    def delegate(self, requester, work_id, agent, intents, planner="builtin", max_objects=60, ttl_hours=8,
                 instructions="", max_calls=DEFAULT_MAX_CALLS):
        """Mint the work item's capability (the engine checks team, sponsor, ceiling and write rights), freeze the
        brief, and start the run. Returns the run."""
        from sor.process import WorkQueue
        if not isinstance(max_calls, int) or not 1 <= max_calls <= MAX_CALLS_CEILING:
            raise ValueError(f"the tool-call limit is 1 to {MAX_CALLS_CEILING}")
        if planner not in self.planners:
            raise ValueError(f"unknown planner {planner}")
        available, why = self.planners[planner].available()
        if not available:
            raise ValueError(why)
        with self.lock:
            q = WorkQueue(self.k)
            item = q.get(work_id)
            token = q.delegate(work_id, requester, agent, intents, max_objects=max_objects,
                               ttl_s=int(ttl_hours * 3600))
            cap = self.k.caps.verify(token)[0]
            change = None
            if item.get("change_id"):
                change = self.k.view().props(item["change_id"], record=False).get("part_number")
            now = self.k.now()
        brief = {"agent": agent, "requester": requester, "sponsor": cap["sponsor"],
                 "task": item["task"], "work_item": work_id, "team": item["team"], "kind": item.get("kind"),
                 "item_key": item.get("item_key"), "part_number": item.get("part_number"), "change": change,
                 "due": item.get("due"), "capability": {key: cap[key] for key in ("id", "purpose", "intents",
                                                                                "write_scope", "max_objects", "exp")},
                 "instructions": (instructions or "").strip(), "max_calls": max_calls, "delegated_at": now}
        run = Run("run:" + secrets.token_hex(5), agent, requester, cap["sponsor"], work_id, cap["id"], token, planner,
                  brief, now)
        with self._guard:
            self.runs[run.id] = run
        self._event(run, "brief", brief=brief)
        run.gen = self.planners[planner].start(PlannerContext(self, run))
        self._spawn(run, None)
        return run

    # ------------------------------------------------------------------ driving
    def _spawn(self, run, value):
        run.thread = threading.Thread(target=self._drive, args=(run, value), name=f"agent-{run.id}", daemon=True)
        run.thread.start()

    def _drive(self, run, value):
        gen = run.gen
        try:
            while True:
                if run.stop_requested:                 # stop takes effect at the next safe point: no further calls
                    gen.close()
                    break
                try:
                    out = gen.send(value)
                except StopIteration:
                    break
                value = None
                if isinstance(out, Thought):
                    self._event(run, "thought", text=str(out.text))
                elif isinstance(out, Call):
                    if self.pace:
                        time.sleep(self.pace)
                    if run.stop_requested:
                        continue
                    value = self._execute(run, out)
                elif isinstance(out, HandBack):
                    self._hand_back(run, out)
                elif isinstance(out, Wait):
                    if out.change_set not in run.opened:
                        raise ValueError(f"the agent asked to wait on {out.change_set}, which this run did not open")
                    with self._guard:                # a stop that arrived meanwhile wins over parking
                        if not run.stop_requested:
                            run.waiting_on = out.change_set
                    if run.stop_requested:
                        gen.close()
                        break
                    self._event(run, "system", state="waiting_review", text=f"waiting for the reviewers of {out.change_set}")
                    return                          # parked; tick() resumes it
                else:
                    raise TypeError(f"planner yielded {type(out).__name__}")
            self._finish(run)
        except Exception as e:                       # a planner bug or an unavailable model: record it, end the run
            self._event(run, "error", text=f"{type(e).__name__}: {e}", trace=traceback.format_exc()[-1500:])
            self._finish(run)

    def _finish(self, run):
        if run.stop_requested:
            self._stop_report(run)
        elif run.state in ("running", "queued"):
            self._event(run, "system", state="handed_back", text="the agent ended without a report")
        if not run.stop_requested and run.change_set:
            with self.lock:
                try:
                    left = self.k._load_cs(run.change_set)["state"]
                except Exception:
                    left = None
            if left not in (None, "Committed", "Abandoned"):
                self._event(run, "system", text=f"its change set {run.change_set} stays {left}; with the run ended it "
                                                f"can no longer be committed by this agent. Its sponsor can abandon it; "
                                                f"delegate again to continue.")
        if run.cad is not None:                       # its edit leases go with it
            run.cad.close()
        self._revoke(run, "the run ended")
        run.ended = run.ended or self.k.now()
        self._persist_header(run)

    def _revoke(self, run, why):
        """Authority ends with the task: a finished run's capability is revoked rather than left to expire."""
        with self.lock:
            if self.k.is_revoked(f"cap:{run.capability}"):
                return
            self.k.caps.revoke(run.capability)
        self._event(run, "system", text=f"capability {run.capability} revoked: {why}")

    def _execute(self, run, call):
        if call.tool.startswith("cad_"):
            return self._execute_cad(run, call)
        from sor.mcp_server import Server
        msg = {"jsonrpc": "2.0", "id": len(run.events), "method": "tools/call",
               "params": {"name": call.tool, "arguments": call.args}}
        with self.lock:
            resp = Server(self.k, run.agent, run.token).handle(msg)
            if call.tool in WRITE_TOOLS and self.on_write:
                self.on_write()
        if "error" in resp:
            data, ok = {"status": "Error", "message": resp["error"]["message"]}, False
        else:
            data, ok = resp["result"]["structuredContent"], not resp["result"]["isError"]
        if call.tool == "open_change_set" and ok:
            run.change_set = data.get("change_set")
            run.opened.add(run.change_set)
            self._persist_header(run)
        self._event(run, "action", tool=call.tool, args=call.args, ok=ok, summary=summarize(call.tool, data, ok),
                    result=_clip(data))
        if not ok and isinstance(data, dict) and data.get("status") in REFUSALS:
            self._event(run, "boundary", tool=call.tool, status=data.get("status"), text=data.get("message") or
                        "; ".join(data.get("reasons") or []) or data.get("status"))
        return Result(data, ok)

    def _execute_cad(self, run, call):
        """A CAD tool: typed operations in the run's workspace; the engine still decides leases and file reads."""
        from sor.errors import SoRError
        from .cad import CadError
        from .cad_tools import CadSession
        if run.cad is None:
            run.cad = CadSession(self, run)
        try:
            with self.lock:                           # the kill switch reaches CAD tools too, not only engine calls
                self.k.caps.verify(run.token)
            data, ok = run.cad.execute(call.tool, call.args), True
        except SoRError as e:
            data, ok = e.to_dict(), False
        except (CadError, KeyError, ValueError, OSError) as e:   # no host paths in what the agent reads
            data, ok = {"status": "CadError", "message": str(e).replace(run.cad.dir, "<workspace>")[:500]}, False
        self._event(run, "action", tool=call.tool, args=call.args, ok=ok, summary=summarize(call.tool, data, ok),
                    result=_clip(data))
        if not ok and data.get("status") in REFUSALS:
            self._event(run, "boundary", tool=call.tool, status=data.get("status"), text=data.get("message"))
        return Result(data, ok)

    def _hand_back(self, run, hb):
        cs = hb.change_set or run.change_set
        self._event(run, "handback", outcome=hb.outcome, summary=hb.summary, change_set=cs, questions=hb.questions)
        self._event(run, "verified", checks=self.verify_claims(run, hb.outcome, cs))

    def verify_claims(self, run, outcome, cs):
        """The host's check of the agent's report against the record, so a reviewer never relies on the account."""
        checks = []
        with self.lock:
            try:
                row = self.k._load_cs(cs) if cs else None
            except Exception:                         # an unknown change set is a false claim, not a crash
                row = None
            if cs:
                mine = cs in run.opened and row is not None and row["principal"] == run.agent \
                    and row.get("cap_root") == run.capability
                checks.append({"claim": f"{cs} was drafted by this run", "ok": mine,
                               "actual": ("drafted by this run" if mine else
                                          f"{row['principal']}, not opened by this run" if row else "no such change set")})
            if outcome == "submitted":
                checks.append({"claim": "the change set is waiting for signatures",
                               "ok": bool(row) and row["state"] in ("UnderReview", "Approved"),
                               "actual": row["state"] if row else None})
            if outcome == "committed":
                checks.append({"claim": "the change set is committed", "ok": bool(row) and row["state"] == "Committed",
                               "actual": row["state"] if row else None})
                from sor.process import WorkQueue
                if self.on_write:
                    self.on_write()
                w = WorkQueue(self.k).get(run.work_item)
                checks.append({"claim": "the work item is done", "ok": w["state"] == "done",
                               "actual": f"{w['state']}" + (f" ({w['note']})" if w.get("note") else "")})
        return checks

    # ------------------------------------------------------------------ review decisions, stop, instructions
    def tick(self):
        """Resume runs whose reviewers acted, and stop runs whose capability was revoked or expired."""
        with self._guard:
            parked = [r for r in self.runs.values() if r.state == "waiting_review" and r.gen is not None]
            active = [r for r in self.runs.values() if r.state in ("queued", "running") and not r.stop_requested]
        for run in active:                            # a revoked capability stops a working run, not only a parked one
            with self.lock:
                try:
                    self.k.caps.verify(run.token)
                    why = None
                except Exception as e:
                    why = str(getattr(e, "message", e))
            if why is not None:
                self.stop(run.id, None, f"capability ended: {why}")
        for run in parked:
            cs = run.waiting_on
            if cs is None:
                continue
            with self.lock:
                try:
                    self.k.caps.verify(run.token)
                    cap_ok, why = True, ""
                except Exception as e:                # revoked or expired: the kill switch
                    cap_ok, why = False, str(getattr(e, "message", e))
                try:
                    row = self.k._load_cs(cs)
                    approvals = self.k._approvals(cs)
                except Exception:
                    row, approvals = None, []
            if not cap_ok:
                self.stop(run.id, None, f"capability ended: {why}")
                continue
            if row is None or row["state"] == "UnderReview":
                continue
            with self._guard:                         # exactly one tick resumes a run
                if run.waiting_on != cs or run.stop_requested:
                    continue
                run.waiting_on = None
            self._event(run, "system", state="running", text=f"{row['state']}: resuming")
            self._spawn(run, {"state": row["state"], "approvals": approvals})

    def stop(self, run_id, principal, reason, abandon=False):
        run = self.runs[run_id]
        if run.state in TERMINAL:
            return run
        with self._guard:
            if run.stop_requested:
                return run
            run.stop_requested, run.abandon_on_stop, run.stopped_by = reason or "stopped", abandon, principal
            parked = run.waiting_on is not None
            run.waiting_on = None
        self._event(run, "human", by=principal, text=f"stop: {reason}" if reason else "stop")
        if parked or run.thread is None or not run.thread.is_alive():
            if run.gen is not None:
                run.gen.close()
            self._finish(run)
        return run

    def instruct(self, run_id, principal, text):
        run = self.runs[run_id]
        if run.state in TERMINAL:
            raise ValueError(f"run is {run.state}")
        run.inbox.append(text)
        self._event(run, "human", by=principal, text=text)
        return run

    def _stop_report(self, run):
        """On stop the host, not the agent, writes the final state: what exists in the record now."""
        cs, state = run.change_set, None
        if cs:
            with self.lock:
                row = self.k._load_cs(cs)
                state = row["state"] if row else None
            if run.abandon_on_stop and state not in (None, "Committed", "Abandoned"):
                with self.lock:
                    try:                              # as the person who stopped it: the engine decides
                        self.k.abandon(cs, run.stopped_by)
                        state = "Abandoned"
                    except Exception as e:
                        state = f"{state} (not abandoned: {getattr(e, 'message', e)})"
        text = f"stopped ({run.stop_requested}); " + (f"its change set {cs} is {state}" if cs else "no change set was opened")
        self._event(run, "system", state="stopped", text=text)

    # ------------------------------------------------------------------ mediated views
    def visibility(self, run, viewer):
        """full: the delegator or the sponsor, cleared for what the agent may read; meta: a platform admin."""
        d = self.k.directory()
        cfg = d.agent_config(d.attr(run.agent, "config")) or {}
        cleared = not cfg.get("itar_allowed") or bool(d.attr(viewer, "us_person", False))
        if viewer in (run.requester, run.sponsor) and cleared:
            return "full"
        if viewer in (run.requester, run.sponsor) or d.has(viewer, "admin", "platform"):
            return "meta"
        return None

    def view(self, run_id, viewer, after=0):
        run = self.runs.get(run_id)
        level = self.visibility(run, viewer) if run else None
        if level is None:
            return None
        events = run.events[after:]
        if level == "meta":                         # who, when, which tool, allowed or refused; no data
            events = [{k2: e[k2] for k2 in ("i", "t", "kind", "tool", "ok", "status", "outcome", "state") if k2 in e}
                      for e in events]
        return dict(run.header(), visibility=level, events=events, brief=run.brief if level == "full" else None)

    def list(self, viewer):
        with self._guard:
            runs = list(self.runs.values())
        return sorted((r.header() for r in runs if self.visibility(r, viewer)), key=lambda h: -h["started"])

    def for_change_set(self, cs):
        with self._guard:
            return next((r for r in self.runs.values() if r.change_set == cs), None)

    def review_note(self, cs):
        """What a reviewer of an agent's change set sees: the hand-back, the host's checks and the boundaries the
        agent hit. Shown only to someone the engine already lets review the change set."""
        run = self.for_change_set(cs)
        if run is None:
            return None
        hb = next((e for e in reversed(run.events) if e["kind"] == "handback"), None)
        checks = next((e["checks"] for e in reversed(run.events) if e["kind"] == "verified"), [])
        return {"run": run.id, "agent": run.agent, "requester": run.requester, "sponsor": run.sponsor,
                "planner": run.planner, "work_item": run.work_item, "task": run.brief.get("task"),
                "state": run.state, "handback": hb and {key: hb[key] for key in ("outcome", "summary", "questions")},
                "checks": checks, "actions": sum(1 for e in run.events if e["kind"] == "action"),
                "boundaries": [{key: e[key] for key in ("tool", "status", "text")}
                               for e in run.events if e["kind"] == "boundary"]}

    # ------------------------------------------------------------------ events and persistence
    def _event(self, run, kind, **fields):
        e = dict(i=len(run.events), t=time.time(), kind=kind, **fields)
        with self._guard:
            run.events.append(e)
        if self.store_dir:
            with open(os.path.join(self.store_dir, run.id.replace(":", "_") + ".jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps({"event": e}, default=str) + "\n")
        return e

    def _persist_header(self, run):
        if self.store_dir:
            with open(os.path.join(self.store_dir, run.id.replace(":", "_") + ".jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps({"header": {k2: v for k2, v in run.header().items() if k2 != "events"},
                                    "brief": run.brief}, default=str) + "\n")

    def _load(self):
        """Reload earlier runs. A run that was still going when the host stopped is marked interrupted: its
        planner's state was in memory, and the record keeps whatever it had committed or drafted."""
        for name in sorted(os.listdir(self.store_dir)):
            if not name.endswith(".jsonl"):
                continue
            header, brief, events = None, {}, []
            with open(os.path.join(self.store_dir, name), encoding="utf-8") as f:
                for line in f:
                    rec = json.loads(line)
                    if "header" in rec:
                        header, brief = rec["header"], rec.get("brief") or brief
                    elif "event" in rec:
                        events.append(rec["event"])
                        if rec["event"]["kind"] == "brief":
                            brief = rec["event"]["brief"]
            if header is None:
                continue
            run = Run(header["id"], header["agent"], header["requester"], header["sponsor"], header["work_item"],
                      header["capability"], None, header["planner"], brief, header["started"])
            run.events, run.change_set, run.ended = events, header.get("change_set"), header.get("ended")
            self.runs[run.id] = run
            if run.state not in TERMINAL:
                self._event(run, "system", state="interrupted", text="the agent host restarted during this run")
                self._revoke(run, "the run cannot resume after a restart")


class PlannerContext:
    """What a planner may know: its brief, and instructions people sent it. It never gets the kernel."""
    def __init__(self, host, run):
        self._host, self._run = host, run
        self.brief, self.agent = run.brief, run.agent

    def take_instructions(self):
        out, self._run.inbox = self._run.inbox, []
        return out


# ---------------------------------------------------------------------- helpers
def summarize(tool, data, ok):
    """One line per action, from the engine's answer (shown in the activity stream)."""
    if not isinstance(data, dict):
        return "ok" if ok else "error"
    if not ok:
        return f"{data.get('status', 'error')}: {data.get('message') or '; '.join(data.get('reasons') or [])}"[:300]
    if tool == "apply_intent":
        return f"drafted {data.get('ops', 0)} operations, {len(data.get('created') or [])} new objects"
    if tool == "dry_run":
        return (f"{data.get('state')}: {len(data.get('diff') or [])} operations, {len(data.get('findings') or [])} "
                f"findings, risk tier {data.get('risk_tier')}")
    if tool == "submit_for_review":
        obl = [o.get("qualification") or o.get("system") for o in data.get("obligations") or []]
        return f"{data.get('state')}; needs {obl}"
    if tool == "commit_change_set":
        return f"{data.get('status')} at csn {data.get('csn')}; releases {data.get('releases')}"
    if tool == "change_status":
        return f"{data.get('number')} in {data.get('stage')}"
    if tool == "search":
        return f"{data.get('count', len(data.get('results') or []))} results"
    if tool in ("get_entity",):
        return f"{data.get('type')} {data.get('props', {}).get('part_number', data.get('id'))}"
    if tool == "resolve_structure":
        return f"{(data.get('tree') or {}).get('part_number')} {data.get('view')} {data.get('selection')}: " \
               f"{len((data.get('tree') or {}).get('children') or [])} lines"
    if tool == "open_change_set":
        return f"opened {data.get('change_set')}"
    if tool == "request_external_confirmation":
        return f"{data.get('system')}: ready" if (data.get("confirmation") or {}).get("ok") else "not ready"
    if tool == "my_task":
        return data.get("task") or "no work item"
    if tool == "cad_checkout":
        extra = f", +{len(data['references_fetched'])} referenced files" if data.get("references_fetched") else ""
        return f"checked out {data.get('file')} (edit lease){extra}"
    if tool in ("cad_model", "cad_set_parameters"):
        params = ", ".join(f"{k}={v:g}" if isinstance(v, (int, float)) else f"{k}={v}"
                           for k, v in (data.get("parameters") or {}).items())
        mass = f", mass {data['mass_kg']:.4f} kg" if data.get("mass_kg") is not None else ""
        return f"{'regenerated ' if tool == 'cad_set_parameters' else ''}{data.get('file')}: {params}{mass}"
    if tool == "cad_components":
        return ", ".join(f"{c['part_number']} x{c['qty']}" for c in data.get("components") or [])
    if tool in ("cad_export_step", "cad_preview"):
        return f"{data.get('file')} ({data.get('recipe')})"
    if tool == "cad_upload":
        return f"{data.get('file')} -> {str(data.get('content_hash'))[:12]}"
    if tool == "cad_cancel_checkout":
        return "lease released"
    return "ok"


def _clip(data, limit=6000):
    text = json.dumps(data, default=str)
    return data if len(text) <= limit else {"clipped": True, "text": text[:limit]}


def default_planners():
    from .planners import BuiltinPlanner
    from .claude import ClaudePlanner
    from .claude_code import ClaudeCodePlanner
    return {"builtin": BuiltinPlanner(), "claude-code": ClaudeCodePlanner(), "claude": ClaudePlanner()}
