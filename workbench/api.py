# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""JSON API of the workbench: one route per engine read or write, always as the signed-in principal.

Routes map one to one onto engine calls (kernel, workspace, changes, compare, search, process, admin). The
workbench adds no business rules of its own; it only shapes requests and responses for the browser and runs the
engine's background services (work queue, change driver, search projection) after writes and on a timer.
"""
import json
import sys
import threading
import time
import traceback

from .server import Binary, HttpError, Router, Sessions, COOKIE


class App:
    def __init__(self, kernel, driver_interval=20, verbose=False, agent_store=None, agent_pace=0.0):
        from sor import admin as AD
        from sor import changes as CH
        from sor import compare as CMP
        from sor import enterprise as EN
        from sor import search as SR
        from sor import workspace as W
        from sor.errors import SoRError
        from sor.process import WorkQueue
        self.k, self.AD, self.CH, self.CMP, self.EN, self.SR, self.W = kernel, AD, CH, CMP, EN, SR, W
        if "ERP" not in kernel.external:                # the engine's simulated ERP: readiness for plant releases
            from sor.integration import SimulatedERP
            kernel.external["ERP"] = SimulatedERP(kernel.now)
        self.SoRError = SoRError
        self.lock = threading.RLock()                 # one engine connection: calls are serialized
        self.sessions = Sessions()
        self.router = Router()
        self.queue = WorkQueue(kernel)
        self.driver = CH.ChangeDriver(kernel)
        self.projector = SR.SearchProjector(kernel)
        self.verbose = verbose
        self.allowed_hosts = set()
        self.driver_interval = driver_interval
        self._stop = threading.Event()
        from agenthost.runtime import Host
        # Agents run in this process but outside the engine's trust boundary: each holds one capability token and
        # reaches the engine only through its MCP tools (agenthost/runtime.py).
        self.agents = Host(kernel, self.lock, agent_store, pace=agent_pace, on_write=self._after_agent_write)
        self._routes()
        self.services()

    def _after_agent_write(self):
        self.queue.pump()
        self.driver.on_events()

    # ------------------------------------------------------------------ background services
    def services(self):
        """The engine's coordination services: work queue, change driver, search projection. They hold no authority;
        the driver commits only what its stage model lets it, and the kernel re-checks everything."""
        with self.lock:
            self.queue.pump()
            self.driver.on_events()
            self.driver.resync()
            self.AD.expire(self.k)                    # time-bound grants whose time has passed
            self.projector.sync()
        self.agents.tick()                            # resume runs whose reviewers acted; stop revoked ones

    def start_timer(self):
        def loop():
            while not self._stop.wait(self.driver_interval):
                try:
                    self.services()
                except Exception as e:                    # keep the timer alive; log and carry on
                    self.log_error(e)
        threading.Thread(target=loop, name="workbench-services", daemon=True).start()

    def stop(self):
        self._stop.set()

    def log_error(self, e):
        sys.stderr.write("workbench error: " + "".join(traceback.format_exception(e))[-2000:] + "\n")

    # ------------------------------------------------------------------ helpers
    def disabled(self, principal):
        with self.lock:
            return self.k.is_revoked(f"principal:{principal}")

    def call(self, fn, *a, **kw):
        with self.lock:
            return fn(*a, **kw)

    def profile(self, principal):
        d = self.k.directory()
        roles = d.roles_of(principal)
        relations = sorted({tuple(r) for role in roles for r in d.data["roles"].get(role, [])}
                           | {(r, o) for s, r, o in d.data["relations"] if s == principal})
        return {"principal": principal, "kind": d.kind(principal), "org": d.org(principal),
                "us_person": bool(d.attr(principal, "us_person", False)), "roles": sorted(set(roles)),
                "teams": sorted(d.groups_of(principal)), "relations": [list(r) for r in relations],
                "admin": d.has(principal, "admin", "platform"),
                "agents": sorted(p for p, v in d.data["principals"].items()
                                 if v["kind"] == "agent" and v["attrs"].get("sponsor") == principal)}

    # ------------------------------------------------------------------ routes
    def _routes(self):
        r = self.router.add
        k = self.k
        W, CH, EN, CMP, SR, AD = self.W, self.CH, self.EN, self.CMP, self.SR, self.AD

        # --- development sign-in (no authentication: the workbench is a local research tool) ---------------
        def principals(req):
            with self.lock:
                d = k.directory()
                return {"dev_signin": True, "principals": [
                    {"principal": p, "org": v["org"], "roles": sorted(set(d.roles_of(p))),
                     "teams": sorted(d.groups_of(p)), "disabled": k.is_revoked(f"principal:{p}")}
                    for p, v in sorted(d.data["principals"].items()) if v["kind"] == "human"]}

        def session(req):
            if req.principal is None:
                return {"principal": None}
            return self.call(self.profile, req.principal)

        def sign_in(req):
            principal = req.field("principal", required=True)
            with self.lock:
                d = k.directory()
                if d.kind(principal) != "human":
                    raise HttpError(403, "Denied", "only people sign in to the workbench; agents use the MCP surface")
                if k.is_revoked(f"principal:{principal}"):
                    raise HttpError(403, "Denied", f"{principal} is disabled")
            token = self.sessions.create(principal)
            req.headers["Set-Cookie"] = f"{COOKIE}={token}; HttpOnly; SameSite=Strict; Path=/"
            return self.call(self.profile, principal)

        def sign_out(req):
            if req.token:
                self.sessions.drop(req.token)
            req.headers["Set-Cookie"] = f"{COOKIE}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"
            return {"principal": None}

        r("GET", "/api/session", session, public=True)
        r("GET", "/api/session/principals", principals, public=True)
        r("POST", "/api/session", sign_in, public=True)
        r("DELETE", "/api/session", sign_out, public=True)

        # --- home and lists ------------------------------------------------------------------------------
        def home(req):
            p = req.principal
            with self.lock:
                return {"profile": self.profile(p), "inbox": W.inbox(k, p), "drafts": W.my_change_sets(k, p),
                        "work": W.my_work(k, p), "changes": W.changes(k, p), "releases": W.releases(k, p, 8),
                        "activity": W.activity(k, p, 12), "now": k.now()}

        r("GET", "/api/home", home)
        r("GET", "/api/inbox", lambda req: self.call(W.inbox, k, req.principal))
        r("GET", "/api/changesets", lambda req: self.call(W.my_change_sets, k, req.principal))
        r("GET", "/api/changes", lambda req: self.call(W.changes, k, req.principal))
        def work(req):
            with self.lock:
                rows = W.my_work(k, req.principal, include_closed=req.arg("closed") == "1")
                runs = {}
                for x in self.agents.list(req.principal):     # newest first: the latest run this person may see
                    runs.setdefault(x["work_item"], x)
            for row in rows:
                run = runs.get(row["id"])
                row["run"] = run and {"id": run["id"], "state": run["state"], "agent": run["agent"]}
            return rows

        r("GET", "/api/work", work)
        r("GET", "/api/releases", lambda req: self.call(W.releases, k, req.principal, req.arg("limit", int, 50)))
        r("GET", "/api/activity", lambda req: self.call(W.activity, k, req.principal, req.arg("limit", int, 30)))

        # --- search and items ----------------------------------------------------------------------------
        def search(req):
            text = (req.arg("q") or "").strip()
            if not text:
                return {"rows": [], "count": 0, "text": ""}
            with self.lock:
                self.projector.sync()
                return SR.quick_search(k, req.principal, text, limit=req.arg("limit", int, 25))

        def item(req):
            with self.lock:
                out = W.item_overview(k, req.principal, req.params["ref"], csn=req.arg("csn", int), as_of=req.arg("as_of"))
                for f in out.get("files") or []:             # who has the model checked out (an edit lease)
                    f["lease"] = EN.lease_holder(k, f["id"])
            return out

        def structure(req):
            return self.call(k.resolve, req.principal, req.params["ref"], req.arg("view", default="engineering"),
                             req.arg("selection", default="WORKING"), req.arg("unit", int), csn=req.arg("csn", int),
                             date=req.arg("date"), as_of=req.arg("as_of"))

        def history(req):
            return self.call(EN.report, k, req.principal, "audit_trail", req.params["ref"])

        def compare(req):
            try:
                left, right = json.loads(req.arg("left", default="{}")), json.loads(req.arg("right", default="{}"))
            except json.JSONDecodeError:
                raise HttpError(400, "InvalidRequest", "left and right are JSON context objects")
            return self.call(CMP.compare_structures, k, req.principal, req.arg("root"), left, right,
                             req.arg("mode", default="lines"))

        def release(req):
            with self.lock:
                rel = k.release_row(req.params["tag"])
                if rel is None or not k._visible(k.directory(), k.read_chain(req.principal), k.view(), rel["definition"]):
                    raise HttpError(404, "NotFound", "not found")
                tree = k.resolve(req.principal, rel["definition"], rel["view"], "RELEASED", csn=rel["csn"])
                return {"tag": rel["tag"], "definition": rel["definition"], "view": rel["view"],
                        "label": rel["label"], "csn": rel["csn"], "merkle_root": rel["merkle_root"],
                        "accountable_to": rel["manifest"].get("accountable_to"), "at": CH.commit_time(k, rel["csn"]),
                        "tree": tree["tree"]}

        MEDIA = {"png": "image/png", "jpg": "image/jpeg", "step": "model/step", "stp": "model/step",
                 "fcstd": "application/x-freecad", "pdf": "application/pdf"}

        def file_content(req):
            """A file of an item the reader may see (the engine mediates it; the hash is verified on read)."""
            with self.lock:
                f = EN.get_file(k, req.principal, req.params["rep"], csn=req.arg("csn", int))
            return Binary(f["bytes"], MEDIA.get((f["format"] or "").lower(), "application/octet-stream"),
                          f["name"] or f["representation"])

        def change_set_file(req):
            """A file a change set brings in, before it is committed: only for someone the engine lets review it."""
            with self.lock:
                r = W.review(k, req.principal, req.params["cs"])
                digest = req.params["hash"]
                for e in r.get("entities") or []:
                    ch = e["props"].get("content_hash") if e["type"] == "Representation" else None
                    if ch and digest in (ch.get("before"), ch.get("after")):
                        owner = k.view().props(e["entity"], record=False).get("of")
                        if owner and not k._visible(k.directory(), k.read_chain(req.principal), k.view(), owner):
                            break                     # the item is hidden from this reader now: so are its files
                        fmt = (e["props"].get("format") or {}).get("after") or k.view().props(e["entity"], record=False).get("format") or ""
                        data = EN._blob_bytes(k, digest)
                        return Binary(data, MEDIA.get(fmt.lower(), "application/octet-stream"), f"{digest[:12]}.{fmt}")
            raise HttpError(404, "NotFound", "not found")

        # --- CAD connectors (docs/18 §8): the designer's CAD session checks files out and in through these ------
        def upload(req):
            """Store bytes in the vault: possession, not authority. Only a change set the engine accepts (and a person
            signs) puts a file into the record."""
            if not req.raw:
                raise HttpError(400, "InvalidRequest", "send the file as application/octet-stream")
            media = (req.arg("media_type") or "application/octet-stream")[:100]
            with self.lock:
                digest = EN.put_blob(k, req.raw, media, principal=req.principal)
            return {"content_hash": digest, "size": len(req.raw)}

        def lease(req):
            ttl = req.field("ttl_s", default=8 * 3600)
            if not isinstance(ttl, (int, float)) or not 60 <= ttl <= 7 * 86400:
                raise HttpError(400, "InvalidRequest", "ttl_s is 60 seconds to 7 days")
            return self.call(EN.acquire_lease, k, req.principal, req.params["rep"], ttl_s=ttl)

        def unlease(req):
            with self.lock:
                f = EN.get_file(k, req.principal, req.params["rep"])         # mediated: unknown if hidden
                EN.release_lease(k, req.principal, f["representation"])
            return {"representation": req.params["rep"], "lease": None}

        r("POST", "/api/blobs", upload)
        r("POST", "/api/files/(?P<rep>e:[0-9a-f]+)/lease", lease)
        r("POST", "/api/files/(?P<rep>e:[0-9a-f]+)/lease/release", unlease)
        r("GET", "/api/files/(?P<rep>e:[0-9a-f]+)/content", file_content)
        r("GET", "/api/changesets/(?P<cs>cs:[0-9a-f]+)/files/(?P<hash>[0-9a-f]{64})", change_set_file)
        r("GET", "/api/search", search)
        r("GET", "/api/items/(?P<ref>[^/]+)", item)
        r("GET", "/api/items/(?P<ref>[^/]+)/structure", structure)
        r("GET", "/api/items/(?P<ref>[^/]+)/where-used", lambda req: self.call(k.where_used, req.principal,
                                                                              req.params["ref"]))
        r("GET", "/api/items/(?P<ref>[^/]+)/history", history)
        r("GET", "/api/compare", compare)
        r("GET", "/api/releases/(?P<tag>[^/]+)", release)
        r("GET", "/api/schema", lambda req: self.call(schema_summary, k))

        # --- change sets: draft -> dry run -> submit -> sign -> commit ------------------------------------
        def open_cs(req):
            purpose = (req.field("purpose") or "").strip()
            if not purpose:
                raise HttpError(400, "InvalidRequest", "a change set needs a purpose")
            return {"change_set": self.call(k.open_change_set, req.principal, purpose, change=req.field("change"))}

        def cs_detail(req):
            out = self.call(W.review, k, req.principal, req.params["cs"])   # the engine decides who may review
            note = self.agents.review_note(req.params["cs"])
            if note:                                    # the agent's account, the host's checks, its boundaries
                run = self.agents.runs[note["run"]]
                level = self.call(self.agents.visibility, run, req.principal)
                if level != "full":                     # free text from the agent only for readers of the whole run
                    note["handback"] = note["handback"] and {"outcome": note["handback"]["outcome"]}
                    note["boundaries"] = [{"tool": b["tool"], "status": b["status"]} for b in note["boundaries"]]
                out["agent_run"] = dict(note, run_visible=level is not None)
            return out

        def add_intent(req):
            out = self.call(k.apply_intent, req.params["cs"], req.principal, req.field("intent", required=True),
                            req.field("params", default={}))
            return out

        def dry_run(req):
            with self.lock:
                dr = k.dry_run(req.params["cs"], req.principal)
                return {key: dr[key] for key in ("change_set", "state", "findings", "obligations", "risk_tier",
                                                 "impact", "authorization", "reactions", "rendering")}

        def submit(req):
            return self.call(k.submit, req.params["cs"], req.principal)

        def approve(req):
            meaning = req.field("meaning", default="approval")
            if req.field("confirm") is not True:
                raise HttpError(400, "InvalidRequest", "signing needs an explicit confirmation")
            expect = req.field("expect")
            if not isinstance(expect, dict) or not expect.get("diff_hash"):
                raise HttpError(400, "InvalidRequest", "signing names the version reviewed (expect.diff_hash)")
            with self.lock:
                # Re-authentication is simulated in the workbench (development sign-in); the engine still requires
                # a human approver outside the actor chain with a qualification the change set needs, who can read
                # everything it touches, and refuses if it changed since the version the signer reviewed.
                out = k.approve(req.params["cs"], req.principal, meaning=meaning, reauthenticated=True, expect=expect)
                self.services()
                return out

        def confirm_external(req):
            return self.call(k.confirm_external, req.params["cs"], req.field("system", default="ERP"),
                             principal=req.principal)

        def commit(req):
            with self.lock:
                out = k.commit(req.params["cs"], req.principal)
                if out.get("status") == "Committed":
                    self.services()
                return out

        def abandon(req):
            self.call(k.abandon, req.params["cs"], req.principal)
            return {"change_set": req.params["cs"], "state": "Abandoned"}

        cs = "/api/changesets/(?P<cs>cs:[0-9a-f]+)"
        r("POST", "/api/changesets", open_cs)
        r("GET", cs, cs_detail)
        r("POST", cs + "/intents", add_intent)
        r("POST", cs + "/dry-run", dry_run)
        r("POST", cs + "/submit", submit)
        r("POST", cs + "/approve", approve)
        r("POST", cs + "/confirm-external", confirm_external)
        r("POST", cs + "/commit", commit)
        r("POST", cs + "/abandon", abandon)

        # --- changes (ECNs), work, agents --------------------------------------------------------------------
        r("GET", "/api/changes/(?P<ref>[^/]+)", lambda req: self.call(CH.change_status, k, req.principal,
                                                                     req.params["ref"], csn=req.arg("csn", int),
                                                                     as_of=req.arg("as_of")))

        def claim(req):
            with self.lock:
                self.queue.claim(req.params["id"], req.principal)
                return {"id": req.params["id"], "state": self.queue.get(req.params["id"])["state"]}

        def complete(req):
            with self.lock:
                self.queue.complete(req.params["id"], req.principal, change_set=req.field("change_set") or None,
                                    note=req.field("note"))
                self.services()
                return {"id": req.params["id"], "state": self.queue.get(req.params["id"])["state"]}

        r("POST", "/api/work/(?P<id>work:[0-9a-f]+)/claim", claim)
        r("POST", "/api/work/(?P<id>work:[0-9a-f]+)/complete", complete)

        # --- delegating work to agents, and watching them work (agenthost) ---------------------------------
        def delegation(req):
            """What the delegation dialog offers: agents whose sponsor is in the item's team, their ceilings, the
            intents the item suggests, the scope the capability will get, and the planners available."""
            with self.lock:
                item = self.queue.get(req.params["id"])
                view = k.view()
                if item["subject"] and view.meta(item["subject"]) and                         not k._visible(k.directory(), k.read_chain(req.principal), view, item["subject"]):
                    raise HttpError(404, "NotFound", "not found")
                if not self.queue._member(req.principal, item["team"]):
                    raise HttpError(403, "Denied", f"only {item['team']} delegates its work")
                d = k.directory()
                agents = []
                for p, v in sorted(d.data["principals"].items()):
                    sponsor = v["attrs"].get("sponsor")
                    if v["kind"] != "agent" or not sponsor or k.is_revoked(f"principal:{p}") \
                            or not self.queue._member(sponsor, item["team"]):
                        continue
                    cfg = d.agent_config(v["attrs"].get("config")) or {}
                    agents.append({"agent": p, "sponsor": sponsor, "config": v["attrs"].get("config"),
                                   "ceiling": sorted(cfg.get("ceiling") or []), "harness": cfg.get("harness")})
            key = (item.get("item_key") or "").split("|")
            view = key[2] if len(key) == 3 and key[0] == "impl" else None
            if (view or "").startswith("manufacturing@"):
                suggested = ["derive_mbom", "release", "add_usage", "allocate"]
            elif view == "engineering":                  # a design change: the CAD model, its renditions, release
                suggested = ["update_file", "accept_extracted_properties", "set_attributes", "release"]
            elif key[0] == "evidence":                   # a change's analysis: the evidence, and the lines it finds
                suggested = ["record_change_evidence", "add_change_line"]
            else:
                suggested = []
            planners = []
            for name, pl in self.agents.planners.items():
                ok, why = pl.available()
                planners.append({"name": name, "label": pl.label, "available": ok, "why": why})
            return {"work": {key2: item.get(key2) for key2 in ("id", "task", "team", "kind", "state", "part_number",
                                                                "claimed_by", "due")},
                    "scope": {"root": item.get("part_number"), "view": view} if view else
                             {"entities": [item.get("part_number")]},
                    "agents": agents, "suggested": suggested, "planners": planners}

        def delegate(req):
            intents = req.field("intents", required=True)
            if not isinstance(intents, list) or not intents or not all(isinstance(i, str) for i in intents):
                raise HttpError(400, "InvalidRequest", "choose at least one intent the agent may draft")
            try:
                max_objects = int(req.field("max_objects", default=60))
                ttl_hours = float(req.field("ttl_hours", default=8))
                max_calls = int(req.field("max_calls", default=80))
            except (TypeError, ValueError):
                raise HttpError(400, "InvalidRequest", "budget and expiry are numbers")
            if not (1 <= max_objects <= 500 and 0.25 <= ttl_hours <= 72):
                raise HttpError(400, "InvalidRequest", "budget 1–500 objects, expiry 15 minutes to 72 hours")
            try:
                run = self.agents.delegate(req.principal, req.params["id"], req.field("agent", required=True), intents,
                                           planner=req.field("planner", default="builtin"), max_objects=max_objects,
                                           ttl_hours=ttl_hours, instructions=req.field("instructions", default=""),
                                           max_calls=max_calls)
            except ValueError as e:
                raise HttpError(400, "InvalidRequest", str(e))
            return run.header()

        def run_view(req):
            with self.lock:
                out = self.agents.view(req.params["id"], req.principal, after=req.arg("after", int, 0))
            if out is None:
                raise HttpError(404, "NotFound", "not found")
            return out

        def run_control(action):
            def handler(req):
                run = self.agents.runs.get(req.params["id"])
                with self.lock:
                    level = self.agents.visibility(run, req.principal) if run else None
                    admin = k.directory().has(req.principal, "admin", "platform")
                if level is None:
                    raise HttpError(404, "NotFound", "not found")
                if action == "stop":
                    if not (req.principal in (run.requester, run.sponsor) or admin):
                        raise HttpError(403, "Denied", "only the delegator, the sponsor or a platform admin stops a run")
                    self.agents.stop(run.id, req.principal, (req.field("reason") or "").strip() or "stopped by a person",
                                     abandon=req.field("abandon") is True)
                else:
                    if req.principal not in (run.requester, run.sponsor):
                        raise HttpError(403, "Denied", "only the delegator or the sponsor instructs an agent")
                    text = (req.field("text") or "").strip()
                    if not text:
                        raise HttpError(400, "InvalidRequest", "write the instruction")
                    try:
                        self.agents.instruct(run.id, req.principal, text[:2000])
                    except ValueError as e:
                        raise HttpError(400, "InvalidRequest", str(e))
                return run.header()
            return handler

        r("GET", "/api/work/(?P<id>work:[0-9a-f]+)/delegation", delegation)
        r("POST", "/api/work/(?P<id>work:[0-9a-f]+)/delegate", delegate)
        r("GET", "/api/agents/runs", lambda req: self.call(self.agents.list, req.principal))
        r("GET", "/api/agents/runs/(?P<id>run:[0-9a-f]+)", run_view)
        r("POST", "/api/agents/runs/(?P<id>run:[0-9a-f]+)/stop", run_control("stop"))
        r("POST", "/api/agents/runs/(?P<id>run:[0-9a-f]+)/instruct", run_control("instruct"))
        r("GET", "/api/capabilities", lambda req: self.call(W.capabilities, k, req.principal))
        r("POST", "/api/capabilities/(?P<id>cap:[0-9a-f]+)/revoke",
          lambda req: self.call(W.revoke_capability, k, req.principal, req.params["id"]))

        # --- administration --------------------------------------------------------------------------------
        r("GET", "/api/admin/overview", lambda req: self.call(AD.overview, k, req.principal))
        r("GET", "/api/admin/directory", lambda req: self.call(AD.directory_view, k, req.principal))
        r("GET", "/api/admin/requests", lambda req: self.call(AD.requests, k, req.principal))
        r("GET", "/api/admin/log", lambda req: self.call(AD.log, k, req.principal, req.arg("limit", int, 100)))
        r("POST", "/api/admin/requests", lambda req: self.call(AD.propose, k, req.principal,
                                                             req.field("ops", required=True), req.field("reason", "")))

        def decide(req):
            with self.lock:
                out = AD.decide(k, req.principal, req.params["id"], req.field("decision", required=True),
                                req.field("note", ""))
                return out

        r("POST", "/api/admin/requests/(?P<id>dr:[0-9a-f]+)/decide", decide)
        r("GET", "/api/admin/verify", lambda req: self.call(AD.verify, k, req.principal))

        def time_now(req):
            return {"now": time.time(), "engine_now": self.call(k.now)}

        r("GET", "/api/time", time_now)


def schema_summary(k):
    """Types, properties and vocabularies for forms; stage models and change control for the change pages."""
    from sor import schema as S
    from sor import changes as CH
    doc = k.view().schema()
    types = {}
    for name, t in sorted(doc["types"].items()):
        types[name] = {"system": bool(t.get("system")), "annotation": bool(t.get("annotation")),
                       "props": {p: {k2: v for k2, v in s.items() if k2 in ("type", "required", "vocabulary", "unit",
                                                                            "group")}
                                 for p, s in sorted((S.effective_props(doc, name) or {}).items())}}
    procs = {key: {"initial": p["initial"], "path": CH.stage_order(p), "evidence": sorted(p.get("evidence") or {}),
                   "transitions": {t: {"from": v["from"], "to": v["to"]} for t, v in p["transitions"].items()}}
             for key, p in sorted(CH.processes(doc).items())}
    return {"version": doc["version"], "types": types, "processes": procs,
            "change_control": doc.get("change_control"), "groups": doc.get("groups") or {}}
