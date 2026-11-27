# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Multi-step change processes (docs/15): change objects, declared stage models, change-scoped authorization, a
driver without authority, a status read model and a sealed change record.

Authority stays where docs/15 §2 puts it:
- The stage is record data. Only `advance_change` and `migrate_change` write it (rule change.stage_by_transition).
- Each transition names guards from a closed vocabulary. They run at commit inside the serializable transaction
  (rule change.transition), and the intent reads their inputs, so approvals bind to what the guards checked.
- Approvals are computed from the stage model, the classification and the track. A board member's dissent is
  recorded but does not count toward the quorum.
- change.authorized: a commit that modifies or releases released content must be bound to a change in an
  implementing stage and stay within that change's lines.
- ChangeDriver derives work items from unmet guards, tracks due times, escalates and proposes transitions. It cannot
  write a stage except through `advance_change`, satisfy a guard or approve: if it stops, work waits and the record
  stays valid (ADR-019).
"""
import datetime
import json
import re

from . import policy as P
from . import validation as V
from .errors import InvalidRequest, NotFound, SoRError
from .hashing import canon, h

CHANGE_TYPES = P.CHANGE_TYPES
LINE_ACTIONS = ("revise", "supersede", "add", "remove", "release", "obsolete")
GUARDS = ("fields", "lines", "evidence", "lines_implemented", "work_closed", "elapsed", "no_conflicts",
          "track_allowed")
EDITABLE_PROPS = ("title", "reason", "classification", "track", "coordinator")
MARK = "transition"         # set on stage/process ops by the change-process intents only, never by set_attributes
DRIVER = "svc:change-driver"
DAY = 86400.0

# Reference stage model (docs/15 §3.2), the subset the prototype runs. Registered through `add_process`.
_DISPOSITION = [{"qualification": ["change_board", "{program}"], "quorum": 2, "when": {"track": "full"}},
                {"qualification": ["design_authority", "{program}"], "when": {"track": "fast"}}]
CM_BASIC = {
    "id": "cm-basic", "version": "1.0", "initial": "draft",
    "classify": ["configuration_management", "{program}"],
    "stages": {
        "draft": {"editable": True, "forward": "submit"},
        "analysis": {"editable": True, "forward": "propose", "due": "P10D"},
        "decision": {"forward": "approve", "due": "P5D"},
        "implementation": {"implementing": True, "forward": "implemented", "due": "P30D"},
        "verification": {"forward": "close", "due": "P10D"},
        "closed": {"final": True, "seal": True},
        "rejected": {"final": True},
        "cancelled": {"final": True},
    },
    "evidence": {
        "impact_analysis": {"by": ["member", "{program}"], "approval": ["member", "{program}"]},
        "verification": {"by": ["quality", "{program}"], "approval": ["design_authority", "{program}"],
                         "team": "team:quality"},
        "not_applicable": {"by": ["planner", "{plant}"], "approval": ["manufacturing_authority", "{plant}"]},
    },
    "transitions": {
        "submit": {"from": ["draft"], "to": "analysis",
                   "guards": [{"fields": ["title", "reason"]}, {"lines": {"min": 1}}]},
        "propose": {"from": ["analysis"], "to": "decision",
                    "guards": [{"fields": ["classification", "track"]}, {"evidence": {"kind": "impact_analysis"}},
                               {"track_allowed": {"fast": ["minor"], "full": ["minor", "major"]}},
                               {"no_conflicts": {"severity": "warning"}}]},
        "approve": {"from": ["decision"], "to": "implementation", "driver": "propose",
                    "guards": [{"no_conflicts": {}}], "approvals": _DISPOSITION},
        "reject": {"from": ["decision"], "to": "rejected", "approvals": _DISPOSITION},
        "implemented": {"from": ["implementation"], "to": "verification", "driver": "commit",
                        "guards": [{"lines_implemented": {}}, {"work_closed": {}}]},
        "close": {"from": ["verification"], "to": "closed", "driver": "propose",
                  "guards": [{"evidence": {"kind": "verification", "per": "line", "result": "pass"}}],
                  "approvals": [{"qualification": ["configuration_management", "{program}"]}]},
        "cancel": {"from": ["draft", "analysis", "decision", "implementation", "verification"], "to": "cancelled",
                   "approvals": [{"qualification": ["design_authority", "{program}"]}]},
    },
}


def iso(ts):
    return datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).strftime("%Y-%m-%d")


# ------------------------------------------------------------------------------------------- registration
def _qual(spec, where):
    if not (isinstance(spec, list) and len(spec) == 2 and all(isinstance(x, str) for x in spec)):
        raise InvalidRequest(f"{where}: a qualification is [relation, object]")


def _days(due, where="due"):
    m = re.fullmatch(r"P(\d+)D", due if isinstance(due, str) else "")
    if not m:
        raise InvalidRequest(f"{where}: due times are ISO durations in days, e.g. P10D")
    return int(m.group(1))


def _check_guard(where, name, params, evidence):
    if name in ("lines_implemented", "work_closed"):
        ok = params == {}
    elif name == "fields":
        ok = isinstance(params, list) and params and all(isinstance(f, str) for f in params)
    elif name == "lines":
        ok = isinstance(params, dict) and set(params) <= {"min"} and isinstance(params.get("min", 1), int) \
            and params.get("min", 1) >= 1
    elif name == "evidence":
        ok = isinstance(params, dict) and set(params) <= {"kind", "per", "result"} and \
            params.get("kind") in evidence and params.get("per", "change") in ("change", "line", "line_view") and \
            params.get("result") in (None, "pass", "fail")
    elif name == "elapsed":
        ok = isinstance(params, dict) and set(params) == {"days"} and isinstance(params["days"], int) \
            and params["days"] >= 0
    elif name == "no_conflicts":
        ok = isinstance(params, dict) and set(params) <= {"severity"} and \
            params.get("severity", "error") in ("error", "warning")
    else:                                                              # track_allowed
        ok = isinstance(params, dict) and params and all(
            t in ("fast", "full", "emergency") and isinstance(c, list) and set(c) <= {"minor", "major"}
            for t, c in params.items())
    if not ok:
        raise InvalidRequest(f"{where}: invalid parameters for guard {name}: {params!r}")


def check_process(p):
    """Registration-time checks (docs/15 §3.2): a small declared skeleton, guards from the closed vocabulary with
    checked parameters, approvals as qualifications. There is no expression language to register."""
    if not isinstance(p, dict):
        raise InvalidRequest("a process is an object")
    for key in ("id", "version", "initial", "stages", "transitions"):
        if not p.get(key):
            raise InvalidRequest(f"process needs {key}")
    unknown = set(p) - {"id", "version", "initial", "stages", "transitions", "evidence", "classify"}
    if unknown:
        raise InvalidRequest(f"process: unknown keys {sorted(unknown)}")
    pid = f"{p['id']}@{p['version']}"
    stages, transitions, evidence = p["stages"], p["transitions"], p.get("evidence") or {}
    if p["initial"] not in stages:
        raise InvalidRequest(f"{pid}: initial stage {p['initial']} is not declared")
    for kind, spec in evidence.items():
        if set(spec) - {"by", "approval", "team"}:
            raise InvalidRequest(f"{pid}: evidence {kind}: keys are by, approval, team")
        for key in ("by", "approval"):
            if spec.get(key) is not None:
                _qual(spec[key], f"{pid} evidence {kind}")
    if p.get("classify") is not None:
        _qual(p["classify"], f"{pid} classify")
    for name, st in stages.items():
        if set(st) - {"editable", "implementing", "final", "seal", "forward", "due"}:
            raise InvalidRequest(f"{pid}: stage {name}: unknown keys {sorted(set(st) - {'editable', 'implementing', 'final', 'seal', 'forward', 'due'})}")
        if st.get("due") is not None:
            _days(st["due"], f"{pid} stage {name}")
        if st.get("forward") is not None and (st["forward"] not in transitions or
                                              name not in transitions[st["forward"]].get("from", [])):
            raise InvalidRequest(f"{pid}: stage {name}: forward must name a transition from this stage")
        if st.get("seal") and not st.get("final"):
            raise InvalidRequest(f"{pid}: stage {name}: only a final stage seals a change record")
    for tname, t in transitions.items():
        where = f"{pid} transition {tname}"
        if tname in ("create", "migrate"):
            raise InvalidRequest(f"{where}: create and migrate are reserved for the change intents")
        if set(t) - {"from", "to", "guards", "approvals", "driver"}:
            raise InvalidRequest(f"{where}: keys are from, to, guards, approvals, driver")
        if t.get("to") not in stages:
            raise InvalidRequest(f"{where}: unknown target stage {t.get('to')}")
        frm = t.get("from") or []
        if not frm or any(s not in stages or stages[s].get("final") for s in frm):
            raise InvalidRequest(f"{where}: from must list non-final stages")
        if t.get("driver") not in (None, "commit", "propose"):
            raise InvalidRequest(f"{where}: driver is commit or propose")
        if t.get("driver") == "commit" and t.get("approvals"):
            raise InvalidRequest(f"{where}: the driver commits only transitions that need no approval")
        for g in t.get("guards") or []:
            if not isinstance(g, dict) or len(g) != 1:
                raise InvalidRequest(f"{where}: each guard is {{name: parameters}}")
            (gname, params), = g.items()
            if gname not in GUARDS:
                raise InvalidRequest(f"{where}: unknown guard {gname}; guards come from a closed vocabulary "
                                     f"{list(GUARDS)}")
            _check_guard(where, gname, params, evidence)
        for a in t.get("approvals") or []:
            if set(a) - {"qualification", "quorum", "when"}:
                raise InvalidRequest(f"{where}: approvals have qualification, quorum, when")
            _qual(a.get("qualification"), where)
            if not isinstance(a.get("quorum", 1), int) or a.get("quorum", 1) < 1:
                raise InvalidRequest(f"{where}: quorum is a positive integer")
            if set(a.get("when") or {}) - {"track", "classification"}:
                raise InvalidRequest(f"{where}: approvals depend only on track and classification")
    return p


def check_change_control(cfg):
    if not isinstance(cfg, dict) or set(cfg) - {"programs", "teams", "coordinator"}:
        raise InvalidRequest("change control has programs, teams (view -> team) and coordinator")
    if not cfg.get("programs") or not all(isinstance(x, str) for x in cfg["programs"]):
        raise InvalidRequest("change control needs the controlled programs")
    if not isinstance(cfg.get("teams") or {}, dict):
        raise InvalidRequest("teams maps a view to the team that implements it")
    return {"programs": sorted(cfg["programs"]), "teams": dict(cfg.get("teams") or {}),
            "coordinator": cfg.get("coordinator")}


# ------------------------------------------------------------------------------------------- lookups
def processes(doc):
    return doc.get("processes") or {}


def resolve_process(doc, ref):
    """'cm-basic@1.0' names a version; 'cm-basic' means its latest version (pinned at creation)."""
    procs = processes(doc)
    if ref in procs:
        return ref
    versions = [key for key in procs if key.split("@", 1)[0] == ref]
    if not versions:
        return None
    return max(versions, key=lambda key: tuple(int(x) if x.isdigit() else 0 for x in key.split("@", 1)[1].split(".")))


def stage_order(proc):
    """The forward path from the initial stage (each stage's `forward` transition), then the remaining stages:
    the order a stage path shows. The stored model is canonical JSON, so key order cannot be relied on."""
    path, stage = [], proc["initial"]
    while stage in proc["stages"] and stage not in path:
        path.append(stage)
        fwd = proc["stages"][stage].get("forward")
        stage = proc["transitions"][fwd]["to"] if fwd else None
    rest = sorted(s for s in proc["stages"] if s not in path)
    return path + [s for s in rest if not proc["stages"][s].get("final")] + \
        [s for s in rest if proc["stages"][s].get("final")]


def process_of(view, cid):
    return processes(view.schema()).get(view.props(cid, record=False).get("process"))


def find_change(view, ref):
    if not isinstance(ref, str):
        return None
    eid = ref if ref.startswith("e:") else view.find_by_pn(ref)
    return eid if eid and (view.meta(eid) or {}).get("type") == "Change" else None


def _members(view, cid, type_, record):
    out = []
    for e in view.entities_with("change", cid, type_):
        p = view.props(e, record=record)
        if p.get("status") != "obsolete":
            out.append((e, p))
    return out


def lines_of(view, cid, record=False):
    return _members(view, cid, "ChangeLine", record)


def evidence_of(view, cid, record=False):
    return _members(view, cid, "ChangeEvidence", record)


def qualify(q, program, view_name=None):
    rel, obj = q
    return [rel, obj.replace("{program}", program or "?").replace("{plant}", P.plant_of_view(view_name) or "?")]


def released(k, eid, csn):
    return k.db.execute("SELECT 1 FROM releases WHERE definition=? AND csn<=? LIMIT 1", (eid, csn)).fetchone() \
        is not None


def _stage_rows(k, cid, csn):
    return k.db.execute("SELECT from_csn, value, cited, change_set FROM assertions WHERE entity_id=? AND prop='stage' "
                        "AND from_csn<=? ORDER BY from_csn", (cid, csn)).fetchall()


def stage_entered(k, view, cid):
    """csn at which the change entered its current stage in the record (None while it is being created)."""
    rows = _stage_rows(k, cid, view.csn)
    return rows[-1][0] if rows else None


def commit_time(k, csn):
    row = k.db.execute("SELECT at FROM commits WHERE csn=?", (csn,)).fetchone()
    return row[0] if row else None


def stage_due(k, view, cid, proc, stage):
    due = proc["stages"].get(stage, {}).get("due")
    entered = stage_entered(k, view, cid)
    at = commit_time(k, entered) if entered else None
    return None if due is None or at is None else at + _days(due) * DAY


# ------------------------------------------------------------------------------------------- guards
class GuardContext:
    """The record facts a change's guards read. record=True puts them in the change set's read set."""

    def __init__(self, k, view, cid, record=False):
        self.k, self.view, self.cid, self.record = k, view, cid, record
        self.props = view.props(cid, record=record)
        self.proc = processes(view.schema()).get(self.props.get("process"))
        self.number = self.props.get("part_number")
        self.lines = lines_of(view, cid, record)
        self.evidence = evidence_of(view, cid, record)
        self._statuses = None
        self._bound = {}

    def pn(self, eid):
        return (self.view.props(eid, record=False).get("part_number") or eid) if eid else None

    def bound_change(self, cs_id):
        if cs_id not in self._bound:
            self._bound[cs_id] = (receipt(self.k, cs_id) or {}).get("change")
        return self._bound[cs_id]

    def implementation_entered(self):
        implementing = {s for s, st in self.proc["stages"].items() if st.get("implementing")}
        for from_csn, value, _, _ in _stage_rows(self.k, self.cid, self.view.csn):
            if json.loads(value) in implementing:
                return from_csn
        return None

    def statuses(self):
        """Per line and view (docs/15 §3.4): implemented = released in that view, under this change, after the
        change entered implementation; or not applicable by evidence; otherwise pending. Computed, never stored."""
        if self._statuses is not None:
            return self._statuses
        entered = self.implementation_entered()
        out = {}
        for line, lp in self.lines:
            items = [x for x in (lp.get("item"), lp.get("replacement")) if x]
            views = {}
            for v in lp.get("views") or []:
                na = [(e, ep) for e, ep in self.evidence if ep.get("kind") == "not_applicable"
                      and ep.get("line") == line and ep.get("view") == v]
                if na:
                    views[v] = {"status": "not_applicable", "evidence": na[0][0], "reason": na[0][1].get("text")}
                    continue
                found = None
                if entered is not None:
                    marks = ",".join("?" * len(items))
                    for tag, rcsn, cs_id in self.k.db.execute(
                            f"SELECT r.tag, r.csn, c.change_set FROM releases r JOIN commits c ON c.csn = r.csn "
                            f"WHERE r.definition IN ({marks}) AND r.view=? AND r.csn>? AND r.csn<=? ORDER BY r.csn",
                            (*items, v, entered, self.view.csn)).fetchall():
                        if self.bound_change(cs_id) == self.cid:
                            found = {"status": "implemented", "release": tag, "change_set": cs_id, "csn": rcsn}
                views[v] = found or {"status": "pending"}
            out[line] = views
        self._statuses = out
        return out


def _g_fields(g, params):
    return [{"text": f"{f} is not set"} for f in params if g.props.get(f) in (None, "", [])]


def _g_lines(g, params):
    n = params.get("min", 1)
    return [] if len(g.lines) >= n else [{"text": f"needs at least {n} line(s)"}]


def _g_evidence(g, params):
    kind, per, result = params["kind"], params.get("per", "change"), params.get("result")
    found = [ep for _, ep in g.evidence if ep.get("kind") == kind and (result is None or ep.get("result") == result)]
    want = f"{kind} evidence" + (f" with result {result}" if result else "")
    if per == "change":
        return [] if found else [{"text": f"no {want}"}]
    out = []
    for line, lp in g.lines:
        for v in (lp.get("views") or []) if per == "line_view" else [None]:
            if not any(ep.get("line") == line and (v is None or ep.get("view") == v) for ep in found):
                out.append({"text": f"no {want} for line {g.pn(lp['item'])}" + (f" in {v}" if v else ""),
                            "line": line, "view": v})
    return out


def _g_lines_implemented(g, params):
    out = []
    for line, lp in g.lines:
        for v, st in g.statuses()[line].items():
            if st["status"] == "pending":
                out.append({"text": f"{g.pn(lp['item'])} not released in {v} under {g.number}", "line": line,
                            "view": v})
    return out


def _g_work_closed(g, params):
    """Tasks raised for this change (reactions, manual work) are closed. The driver's own items mirror guards and
    are not counted; closing a task never satisfies a data guard."""
    rows = g.k.db.execute("SELECT id, team, task, subject FROM work_items WHERE change_id=? AND state IN "
                          "('open','claimed') AND COALESCE(kind, 'reaction') NOT IN ('change','escalation') "
                          "ORDER BY id", (g.cid,)).fetchall()
    return [{"text": f"open work item {r[0]} ({r[1]}: {r[2]})", "entity": r[3]} for r in rows]


def _g_elapsed(g, params):
    entered = stage_entered(g.k, g.view, g.cid)
    at = (commit_time(g.k, entered) if entered else None) or g.k.now()
    until = at + params["days"] * DAY
    return [] if g.k.now() >= until else [{"text": f"{params['days']} days must elapse in this stage (until {iso(until)})"}]


def _g_no_conflicts(g, params):
    out = []
    for line, lp in g.lines:
        for other in g.view.entities_with("item", lp["item"], "ChangeLine"):
            op = g.view.props(other, record=False)
            if op.get("change") == g.cid or op.get("status") == "obsolete":
                continue
            shared = sorted(set(op.get("views") or []) & set(lp.get("views") or []))
            oc = op.get("change")
            oproc, ostage = process_of(g.view, oc), g.view.props(oc, record=False).get("stage")
            if not shared or (oproc and oproc["stages"].get(ostage, {}).get("final")):
                continue
            out.append({"text": f"{g.pn(oc)} (stage {ostage}) also changes {g.pn(lp['item'])} in {', '.join(shared)}",
                        "line": line, "other": oc})
    return out


def _g_track_allowed(g, params):
    track, cls = g.props.get("track"), g.props.get("classification")
    allowed = params.get(track)
    if allowed is None:
        return [{"text": f"track {track} is not allowed by this process"}]
    return [] if cls in allowed else [{"text": f"track {track} needs classification {' or '.join(allowed)} (is {cls})"}]


GUARD_FNS = {"fields": _g_fields, "lines": _g_lines, "evidence": _g_evidence,
             "lines_implemented": _g_lines_implemented, "work_closed": _g_work_closed, "elapsed": _g_elapsed,
             "no_conflicts": _g_no_conflicts, "track_allowed": _g_track_allowed}


def evaluate(k, view, cid, transition, record=False):
    """Each guard of `transition`: satisfied or not, with reasons that name the line they concern."""
    g = GuardContext(k, view, cid, record)
    out = []
    for spec in g.proc["transitions"][transition].get("guards") or []:
        (name, params), = spec.items()
        params = params if params is not None else {}
        reasons = GUARD_FNS[name](g, params)
        severity = params.get("severity", "error") if isinstance(params, dict) else "error"
        out.append({"guard": name, "params": params, "severity": severity, "satisfied": not reasons,
                    "reasons": reasons})
    return out


def blocking(results):
    return [r for r in results if not r["satisfied"] and r["severity"] == "error"]


def transition_approvals(proc, transition, props, excluding=()):
    """The computed approvals of a transition. `excluding` (the change's author) may not count toward them, even
    when someone else, such as the driver, drafted the transition."""
    out = []
    for a in proc["transitions"][transition].get("approvals") or []:
        if all(props.get(key) == v for key, v in (a.get("when") or {}).items()):
            out.append({"kind": "approval", "qualification": qualify(a["qualification"], props.get("program")),
                        "independent_of_chain": True, "quorum": a.get("quorum", 1), "for": transition,
                        "excluding": sorted(set(excluding))})
    return out


def receipt(k, cs_id):
    """The commit receipt of a change set: immutable and hash-bound (its id is a hash of it), so the actor chain
    and the change a commit was bound to are read from here, not from the mutable change-set row."""
    row = k.db.execute("SELECT payload FROM receipts WHERE change_set=?", (cs_id,)).fetchone()
    return json.loads(row[0]) if row else None


def author_of(k, view, cid, cs=None):
    """The actor chain that created the change (the current change set's while it is being created)."""
    rows = _stage_rows(k, cid, view.csn)
    if rows:
        return (receipt(k, rows[0][3]) or {}).get("chain") or []
    return list((cs or {}).get("chain") or [])


# ------------------------------------------------------------------------------------------- mediation
def line_visible(k, d, chain, view, line):
    lp = view.props(line, record=False)
    return all(k._visible(d, chain, view, x) for x in (lp.get("item"), lp.get("subject"), lp.get("replacement")) if x)


def mediate(k, d, chain, view, reasons):
    """Drop reasons about lines (or other changes) the reader may not see; report whether any were dropped."""
    shown, hidden = [], False
    for r in reasons:
        ok = (r.get("line") is None or line_visible(k, d, chain, view, r["line"])) and \
            (r.get("other") is None or k._visible(d, chain, view, r["other"])) and \
            (r.get("entity") is None or view.meta(r["entity"]) is None or k._visible(d, chain, view, r["entity"]))
        if ok:
            shown.append(r)
        else:
            hidden = True
    return shown, hidden


def _guard_text(shown, satisfied):
    if satisfied:
        return []
    return [r["text"] for r in shown] or ["not satisfied (details restricted)"]


# ------------------------------------------------------------------------------------------- intents
def _change(ix, ref):
    cid = find_change(ix.view, ref)
    ix.require(cid is not None and ix.readable(cid), f"unknown change {ref}")     # write-path mediation
    return cid


def create_change(ix, p):
    doc = ix.view.schema()
    key = resolve_process(doc, p.get("process"))
    ix.require(key is not None, f"unknown process {p.get('process')}")
    number = p["number"]
    ix.require(ix.view.find_by_pn(number) is None, f"{number} is already in use")
    ix.require(isinstance(p.get("program"), str), "a change names its program; its approvals follow from it")
    props = {"part_number": number, "title": p.get("title"), "reason": p.get("reason"), "program": p.get("program"),
             "classification": p.get("classification"), "track": p.get("track"),
             "coordinator": p.get("coordinator"), "labels": p.get("labels")}
    eid = ix.create("Change", props, local=f"change:{number}")
    for prop, value in (("process", key), ("stage", processes(doc)[key]["initial"])):
        ix.emit({"op": "set", "id": eid, "prop": prop, "value": value, "cited": "transition:create", MARK: "create"})
    ix.emit({"op": "pn", "domain": ix.cs["domain"], "pn": number, "id": eid})
    return eid


def add_change_line(ix, p):
    cid = _change(ix, p["change"])
    item = ix.entity(p["item"])
    ix.require(p.get("action") in LINE_ACTIONS, f"action must be one of {list(LINE_ACTIONS)}")
    views = p.get("views") or ["engineering"]
    ix.require(isinstance(views, list) and all(isinstance(v, str) for v in views) and len(set(views)) == len(views),
               "views is a list of distinct view names")
    props = {"change": cid, "item": item, "action": p["action"], "views": views,
             "subject": ix.entity(p["subject"]) if p.get("subject") else None,
             "replacement": ix.entity(p["replacement"]) if p.get("replacement") else None,
             "eff_from": p.get("eff_from"), "eff_date_from": p.get("eff_date_from"),
             "disposition": p.get("disposition")}
    ix.require(p["action"] != "supersede" or (props["subject"] and props["replacement"]),
               "a supersede line names the subject and its replacement")
    return ix.create("ChangeLine", props, local=f"line:{cid}:{item}:{p['action']}")


def record_change_evidence(ix, p):
    cid = _change(ix, p["change"])
    kind = p.get("kind")
    ix.require(kind in ((process_of(ix.view, cid) or {}).get("evidence") or {}),
               f"the stage model of this change declares no evidence kind {kind}")
    line = ix.entity(p["line"]) if p.get("line") else None
    if line:
        lp = ix.view.props(line)
        ix.require(ix.view.meta(line)["type"] == "ChangeLine" and lp.get("change") == cid, "line is not on this change")
        ix.require(p.get("view") is None or p["view"] in (lp.get("views") or []), "view is not on this line")
    return ix.create("ChangeEvidence", {"change": cid, "kind": kind, "line": line, "view": p.get("view"),
                                        "result": p.get("result"), "text": p.get("text")},
                     local=f"evidence:{cid}:{kind}:{line}:{p.get('view')}")


def advance_change(ix, p):
    """The only way a stage changes: an explicit transition, its own commit, with its guards' inputs read (so
    approvals bind to them) and the guards themselves checked at commit by rule change.transition."""
    cid = _change(ix, p["change"])
    props = ix.view.props(cid)
    proc = process_of(ix.view, cid)
    ix.require(proc is not None, f"unknown process {props.get('process')}")
    name = p.get("transition")
    t = proc["transitions"].get(name)
    ix.require(t is not None, f"{props.get('process')} has no transition {name}")
    ix.require(props.get("stage") in t["from"],
               f"{props.get('part_number')} is in stage {props.get('stage')}; {name} starts from {' or '.join(t['from'])}")
    evaluate(ix.k, ix.view, cid, name, record=True)
    ix.emit({"op": "set", "id": cid, "prop": "stage", "value": t["to"], "cited": f"transition:{name}", MARK: name})


STAGE_FLAGS = ("editable", "implementing", "final")


def migrate_change(ix, p):
    """Move a change to another version of its stage model: a governed intent (admin approval), docs/15 §3.2.
    A migration never moves a change forward: it keeps a stage that exists unchanged in the new version, and
    otherwise sends the change back to an editable stage, from where it passes the new version's guards."""
    cid = _change(ix, p["change"])
    props = ix.view.props(cid)
    doc = ix.view.schema()
    to = p.get("to_process")
    ix.require(to in processes(doc), f"unknown process {to}")
    ix.require(to != props.get("process"), f"{props.get('part_number')} already runs {to}")
    current = processes(doc)[props["process"]]["stages"].get(props["stage"], {})
    ix.require(not current.get("final"), "a final change is not migrated")
    target = processes(doc)[to]["stages"]
    same = target.get(props["stage"])
    if same is not None and all(bool(same.get(f)) == bool(current.get(f)) for f in STAGE_FLAGS):
        stage = props["stage"]
        ix.require((p.get("stage_map") or {}).get(stage, stage) == stage,
                   f"stage {stage} exists unchanged in {to} and keeps its name")
    else:
        stage = (p.get("stage_map") or {}).get(props["stage"])
        ix.require(stage in target and target[stage].get("editable") and not target[stage].get("final"),
                   f"stage {props['stage']} has no equivalent in {to}: map it back to an editable stage")
    cite = f"migrate:{props['process']}->{to}"
    ix.emit({"op": "set", "id": cid, "prop": "process", "value": to, "cited": cite, MARK: "migrate"})
    if stage != props["stage"]:
        ix.emit({"op": "set", "id": cid, "prop": "stage", "value": stage, "cited": cite, MARK: "migrate"})


INTENTS = {"create_change": create_change, "add_change_line": add_change_line,
           "record_change_evidence": record_change_evidence, "advance_change": advance_change,
           "migrate_change": migrate_change}


# ------------------------------------------------------------------------------------------- obligations
def _change_ops(view, ops):
    """(op, type, change id) for each create/set op on a change object."""
    for o in ops:
        if o["op"] not in ("create", "set"):
            continue
        meta = view.meta(o["id"])
        if meta and meta["type"] in CHANGE_TYPES:
            yield o, meta["type"], (o["id"] if meta["type"] == "Change" else
                                    view.props(o["id"], record=False).get("change"))


def obligations(view, ops):
    """Approvals the stage model computes for change-object ops (docs/15 §3.2): evidence is signed by the role the
    model names, a transition by its approvals (quorum per qualification) and a migration by an admin. Who may
    classify is a writer check (rule change.scope), not an approval. Returns (obligations, whether a transition
    with approvals is included)."""
    out, transition = [], False

    def add(o):
        if o not in out:
            out.append(o)
    for o, type_, cid in _change_ops(view, ops):
        proc = process_of(view, cid) if cid else None
        if proc is None:
            continue
        cp = view.props(cid, record=False)
        if type_ == "ChangeEvidence":
            ep = view.props(o["id"], record=False)
            spec = (proc.get("evidence") or {}).get(ep.get("kind")) or {}
            if spec.get("approval"):
                add({"kind": "approval", "qualification": qualify(spec["approval"], cp.get("program"), ep.get("view")),
                     "independent_of_chain": True, "quorum": 1, "for": f"evidence:{ep.get('kind')}"})
        mark = o.get(MARK)
        if mark == "migrate":
            add({"kind": "approval", "qualification": ["admin", "platform"], "independent_of_chain": True,
                 "quorum": 1, "for": "migrate"})
        elif mark and mark != "create" and mark in proc["transitions"]:
            for a in transition_approvals(proc, mark, cp, author_of(view.k, view, cid)):
                add(a)
                transition = True
    return out, transition


# ------------------------------------------------------------------------------------------- invariants
@V.rule("change.stage_by_transition", "1.0", "V2", "F")
def stage_by_transition(ctx):
    return [("change.stage_by_transition", o["id"],
             f"Change.{o['prop']} changes only through advance_change (or a governed migrate_change)")
            for o, type_, _ in _change_ops(ctx.view, ctx.ops)
            if type_ == "Change" and o["op"] == "set" and o["prop"] in ("stage", "process") and not o.get(MARK)]


@V.rule("change.transition", "1.0", "V4", "C")
def transition_guards(ctx):
    """Every guard of every transition in the change set, evaluated on the post-state at commit."""
    out = []
    k, view = ctx.kernel, ctx.view
    chain = (ctx.cs or {}).get("chain")
    d = k.directory() if chain else None
    steps = {}
    for o, type_, cid in _change_ops(view, ctx.ops):
        if type_ == "Change" and o.get(MARK):
            steps.setdefault(cid, []).append((o[MARK], o["prop"]))
    for cid, marks in sorted(steps.items()):
        if len({m for m, _ in marks}) > 1 or sum(1 for _, p in marks if p == "stage") > 1:
            out.append(("change.one_step", cid, f"{view.props(cid, record=False).get('part_number')}: one transition "
                                                f"per change set; each step is its own commit"))
    for o, type_, cid in _change_ops(view, ctx.ops):
        mark = o.get(MARK)
        if type_ != "Change" or o.get("prop") != "stage" or mark in (None, "create", "migrate"):
            continue
        proc, props = process_of(view, cid), view.props(cid, record=False)
        if proc["transitions"][mark].get("approvals") and not transition_approvals(proc, mark, props):
            out.append(("change.approval_path", cid, f"{mark}: no approval path for track {props.get('track')}"))
        for r in evaluate(k, view, cid, mark):
            if r["satisfied"]:
                continue
            shown = mediate(k, d, chain, view, r["reasons"])[0] if chain else r["reasons"]
            out.append((f"guard:{r['guard']}", cid, f"{mark}: " + "; ".join(_guard_text(shown, False)), r["severity"]))
    return out


@V.rule("change.scope", "1.0", "V2", "C")
def scope(ctx):
    """Lines, classification and track are fixed once the change leaves its editable stages; evidence is added
    until the change is final, by the role the stage model names, against a line and view of this change."""
    out, seen = [], set()
    view = ctx.view
    d = None
    chain = (ctx.cs or {}).get("chain") or []

    def holds(q):
        nonlocal d
        d = d or ctx.kernel.directory()
        return any(P.approval_qualified(d, p, q) for p in chain if d.kind(p) != "agent")

    def once(key, finding):
        if key not in seen:
            seen.add(key)
            out.append(finding)
    for o, type_, cid in _change_ops(view, ctx.ops):
        if o.get(MARK) or (type_ == "Change" and o["op"] == "create"):
            continue
        proc = process_of(view, cid) if cid and view.meta(cid) else None
        if proc is None:
            out.append(("change.scope", o["id"], "change object without a known change and process"))
            continue
        before = proc["initial"] if cid in view.created else view.db_props(cid).get("stage")
        st = proc["stages"].get(before, {})
        cp = view.props(cid, record=False)
        number, program = cp.get("part_number"), cp.get("program")
        checked = ctx.cs is not None and not ctx.bootstrap
        if type_ == "Change" and o["prop"] == "program" and cid not in view.created:
            out.append(("change.scope", cid, f"the program of {number} is fixed at creation: its approvals follow from it"))
        if type_ == "ChangeEvidence":
            ep = view.props(o["id"], record=False)
            if st.get("final"):
                once((o["id"], "final"), ("change.scope_frozen", o["id"], f"{number} is {before}: its record is final"))
            if o["op"] == "set" and o["id"] not in view.created and o["prop"] in ("kind", "view", "line"):
                out.append(("change.scope", o["id"], f"evidence {o['prop']} is its identity; record new evidence"))
            spec = (proc.get("evidence") or {}).get(ep.get("kind"))
            if spec is None:
                once((o["id"], "kind"), ("change.scope", o["id"], f"evidence kind {ep.get('kind')} is not declared"))
            elif spec.get("by") and checked:                # creating or editing evidence: the named role only
                q = qualify(spec["by"], program, ep.get("view"))
                if not holds(q):
                    once((o["id"], "role"), ("change.evidence_role", o["id"],
                                             f"{ep.get('kind')} evidence is recorded by {q[0]}({q[1]})"))
        elif type_ == "ChangeLine" or o["prop"] in EDITABLE_PROPS:
            if not st.get("editable"):
                once((o["id"], "frozen"), ("change.scope_frozen", o["id"],
                                           f"{number} is in stage {before}: its lines, classification and track are fixed"))
            if type_ == "ChangeLine" and o["op"] == "create":
                lp = view.props(o["id"], record=False)
                for ref in (lp.get("item"), lp.get("subject"), lp.get("replacement")):
                    other = view.props(ref, record=False).get("program") if ref and view.meta(ref) else program
                    if other != program:
                        out.append(("change.scope", o["id"], f"{view.props(ref, record=False).get('part_number')} "
                                                             f"belongs to {other}; a change covers one program ({program})"))
            if type_ == "Change" and o["prop"] in ("classification", "track") and proc.get("classify") and checked:
                q = qualify(proc["classify"], program)
                if not holds(q):
                    once((cid, "classify"), ("change.classify_role", o["id"], f"{o['prop']} is set by {q[0]}({q[1]}), "
                                                                             f"who is then recorded as the classifier"))
                elif set(author_of(ctx.kernel, view, cid, ctx.cs)) & set(chain):
                    once((cid, "classify"), ("change.classify_role", o["id"],
                                             f"the author of {number} does not classify it"))
    return out


def _controlled(k, view, cc, t):
    """Released content of a controlled program (docs/15 §3.3). New items stay free until their first release;
    annotations and facets owned by another team are not engineering changes."""
    if t["kind"] == "schema" or t.get("type") in CHANGE_TYPES or t.get("program") not in cc["programs"]:
        return False
    if t.get("owned") and not t.get("unowned"):
        return False
    if t["kind"] == "release":
        return released(k, t["entity"], view.csn)
    if view.schema()["types"].get(t.get("type"), {}).get("annotation"):
        return False
    if P.plant_of_view(t["view"]):            # a plant structure is controlled once its product is released
        return any(released(k, a, view.csn) for a in t["ancestors"] if a not in view.created)
    return t["root"] not in view.created and released(k, t["root"], view.csn)


def covers(lp, t):
    if t["view"] not in (lp.get("views") or []):
        return False
    root = t.get("root") or t["entity"]
    if t.get("type") == "Lineage":
        return lp.get("action") == "supersede" and root == lp.get("subject")
    items = {lp.get("item"), lp.get("replacement")} - {None}
    if P.plant_of_view(t["view"]):
        return bool(items & set(t.get("ancestors") or [root]))
    return root in items


@V.rule("change.authorized", "1.0", "V4", "C")
def authorized(ctx):
    """No change to controlled content without an approved change (docs/15 §3.3): bound to a change in an
    implementing stage, within one of its lines (item and view). Drafting and dry runs stay free."""
    cc = ctx.view.schema().get("change_control")
    if not cc or ctx.bootstrap:
        return []
    k, view = ctx.kernel, ctx.view
    targets = [t for t in k._targets(view, ctx.ops) if _controlled(k, view, cc, t)]
    if not targets:
        return []

    def label(t):
        root = t.get("root") or t["entity"]
        return f"{view.props(root, record=False).get('part_number') or root} ({t['view']})"
    cid = (ctx.cs or {}).get("change")
    out, seen = [], set()

    def finding(subject, message):
        if message not in seen:
            seen.add(message)
            out.append(("change.authorized", subject, message))
    if cid is None or view.meta(cid) is None:
        for t in targets:
            finding(t["entity"], f"{label(t)} is released: commit under an approved change (open the change set "
                                 f"with change=...)")
        return out
    # The stage before this change set: a transition into implementation and the work it authorizes are two commits.
    props = view.props(cid, record=False)
    before = {} if cid in view.created else view.db_props(cid)
    proc = processes(view.schema()).get(before.get("process"))
    if not proc or not proc["stages"].get(before.get("stage"), {}).get("implementing"):
        finding(cid, f"{props.get('part_number')} is in stage {before.get('stage') or props.get('stage')}: released "
                     f"content changes only under a change in its implementation stage")
        return out
    lines = lines_of(view, cid)
    for t in targets:
        if not any(covers(lp, t) for _, lp in lines):
            finding(t["entity"], f"{label(t)} is not within the lines of {props.get('part_number')}")
    return out


# ------------------------------------------------------------------------------------------- status
def transitions(k, view, cid, current=None):
    """Transition history from the record: commit, time, actor chain and signatures with their meanings."""
    out = []
    for from_csn, value, cited, cs_id in _stage_rows(k, cid, view.csn):
        at = commit_time(k, from_csn)
        if at is None and current and current[0] == from_csn:
            at = current[1]
        signatures = k.db.execute("SELECT approver, meaning FROM approvals WHERE change_set=? "
                                  "ORDER BY at, approver, meaning", (cs_id,)).fetchall()
        chain = (receipt(k, cs_id) or {}).get("chain") or k._load_cs(cs_id)["chain"]   # no receipt yet: sealing commit
        out.append({"csn": from_csn, "stage": json.loads(value), "by": (cited or "").split(":", 1)[-1],
                    "change_set": cs_id, "at": at, "chain": chain, "signatures": [list(r) for r in signatures]})
    return out


def _work_rows(k, cid):
    cols = ("id", "kind", "item_key", "team", "task", "subject", "state", "claimed_by", "due", "change_set",
            "result", "note")
    rows = k.db.execute(f"SELECT {', '.join(cols)} FROM work_items WHERE change_id=? ORDER BY csn, id",
                        (cid,)).fetchall()
    return [dict(zip(cols, r)) for r in rows]


def change_status(k, principal, ref, csn=None, as_of=None):
    """"Where is ECN-201?" (docs/15 §3.5): stage, transitions, per line and view status, each guard of the next
    transitions, work and due times. Mediated: lines (and their work) the caller may not read are omitted, and a
    guard blocked only by them reads "not satisfied (details restricted)". Work items are live coordination data;
    everything else is reproducible at `csn`."""
    csn = k._as_of(csn, as_of)
    view = k.view(csn)
    d, chain = k.directory(), k.read_chain(principal)
    cid = find_change(view, ref)
    if cid is None or not k._visible(d, chain, view, cid):
        raise NotFound("not found")
    g = GuardContext(k, view, cid)
    props, proc = g.props, g.proc
    stage = props.get("stage")
    st = proc["stages"].get(stage, {})
    now = k.now()
    due = stage_due(k, view, cid, proc, stage)
    visible = {line for line, _ in g.lines if line_visible(k, d, chain, view, line)}
    g.lines.sort(key=lambda x: (str(g.pn(x[1].get("item"))), x[0]))
    work = [w for w in _work_rows(k, cid) if w["subject"] is None or view.meta(w["subject"]) is None
            or k._visible(d, chain, view, w["subject"])]
    for w in work:
        w["overdue"] = w["state"] in ("open", "claimed") and w["due"] is not None and now > w["due"]
    by_key = {w["item_key"]: w for w in work if w["state"] in ("open", "claimed")}
    lines = []
    for line, lp in g.lines:
        if line not in visible:
            continue
        views = {}
        for v, s in g.statuses()[line].items():
            entry = dict(s)
            w = by_key.get(f"impl|{line}|{v}")
            if w:
                entry["work"] = {key: w[key] for key in ("id", "team", "state", "due", "overdue")}
            views[v] = entry
        lines.append({"line": line, "item": g.pn(lp["item"]), "action": lp.get("action"),
                      "subject": g.pn(lp.get("subject")), "replacement": g.pn(lp.get("replacement")),
                      "effectivity": {key: lp.get(key) for key in ("eff_from", "eff_date_from") if lp.get(key)},
                      "views": views})
    nxt = []
    for tname, t in sorted(proc["transitions"].items()):
        if st.get("final") or stage not in t["from"]:
            continue
        guards = []
        for r in evaluate(k, view, cid, tname):
            shown, _ = mediate(k, d, chain, view, r["reasons"])
            status = "satisfied" if r["satisfied"] else ("warning" if r["severity"] == "warning" else "unsatisfied")
            guards.append({"guard": r["guard"], "status": status, "reasons": _guard_text(shown, r["satisfied"])})
        pending = by_key.get(f"approve|{tname}")
        nxt.append({"transition": tname, "to": t["to"], "forward": st.get("forward") == tname, "guards": guards,
                    "approvals": [{"qualification": a["qualification"], "quorum": a["quorum"]}
                                  for a in transition_approvals(proc, tname, props)],
                    "pending_change_set": pending["change_set"] if pending else None})
    evidence = [{"evidence": e, "kind": ep.get("kind"), "line": ep.get("line"), "view": ep.get("view"),
                 "result": ep.get("result")} for e, ep in sorted(g.evidence)
                if ep.get("line") is None or ep["line"] in visible]
    sealed = k.db.execute("SELECT csn, hash FROM change_records WHERE change_id=? AND csn<=?", (cid, view.csn)).fetchone()
    return {"change": cid, "number": g.number, "title": props.get("title"), "stage": stage,
            "process": props.get("process"), "classification": props.get("classification"),
            "track": props.get("track"), "coordinator": props.get("coordinator"), "program": props.get("program"),
            "csn": view.csn, "path": [{"stage": s, "final": bool(proc["stages"][s].get("final"))}
                                      for s in stage_order(proc)], "due": due, "overdue": bool(due and not st.get("final") and now > due),
            "transitions": transitions(k, view, cid), "lines": lines, "next": nxt, "evidence": evidence,
            "work": work, "record": {"csn": sealed[0], "hash": sealed[1]} if sealed else None}


def render_status(s):
    """The change page as text (docs/15 §4)."""
    head = f"{s['number']}  stage {s['stage']}  ({s['process']})"
    if s["due"]:
        head += f"  due {iso(s['due'])}" + ("  OVERDUE" if s["overdue"] else "")
    out = [head]
    for ln in s["lines"]:
        what = f"{ln['subject']} -> {ln['replacement']} in {ln['item']}" if ln["action"] == "supersede" else ln["item"]
        out.append(f"  line {ln['action']} {what}")
        for v, e in ln["views"].items():
            if e["status"] == "implemented":
                detail = f"{e['release']}  ({e['change_set']})"
            elif e["status"] == "not_applicable":
                detail = f"({e.get('reason') or 'not applicable'})"
            elif e.get("work"):
                w = e["work"]
                detail = f"{w['id']} ({w['team']}, {w['state']}" + (f", due {iso(w['due'])}" if w["due"] else "") + ")" \
                    + ("  OVERDUE" if w["overdue"] else "")
            else:
                detail = ""
            out.append(f"    {v:<17} {e['status']:<14} {detail}".rstrip())
    for n in s["next"]:
        if not n["forward"]:
            continue
        parts = [f"{g['guard']} {g['status'].upper() if g['status'] != 'satisfied' else 'ok'}"
                 + (f" ({'; '.join(g['reasons'])})" if g["reasons"] else "") for g in n["guards"]]
        if n["approvals"]:
            parts.append("approvals " + ", ".join(f"{a['qualification'][0]} x{a['quorum']}" for a in n["approvals"]))
        if n["pending_change_set"]:
            parts.append(f"pending {n['pending_change_set']}")
        out.append(f"  next: {n['transition']}   " + "   ".join(parts))
    if s["record"]:
        out.append(f"  sealed change record at csn {s['record']['csn']}  {s['record']['hash'][:16]}…")
    return "\n".join(out)


# ------------------------------------------------------------------------------------------- change record
def build_record(k, view, cid, current=None):
    """The record part of a sealed change record (docs/15 §3.8), recomputable from the record at its csn."""
    g = GuardContext(k, view, cid)
    statuses = g.statuses()
    return {"change": cid, "number": g.number, "process": g.props.get("process"), "csn": view.csn,
            "lines": [{"line": line, "item": lp["item"], "action": lp.get("action"), "subject": lp.get("subject"),
                       "replacement": lp.get("replacement"), "views": statuses[line]} for line, lp in sorted(g.lines)],
            "transitions": transitions(k, view, cid, current),
            "evidence": [{"evidence": e, "kind": ep.get("kind"), "line": ep.get("line"), "view": ep.get("view"),
                          "result": ep.get("result"), "content_hash": h(ep)} for e, ep in sorted(g.evidence)]}


def write_seals(k, view, ops, at, cs_id):
    """At a sealing transition (e.g. close), write the change record. Returns [(change, hash)]; the kernel anchors
    the hashes in the commit (receipts hash), so the record is part of the hash chain. The work item that was
    waiting for this very commit is closed with it, so the record shows the loop closed."""
    out = []
    for o, type_, cid in _change_ops(view, ops):
        if type_ != "Change" or o.get("prop") != "stage" or o.get(MARK) in (None, "create", "migrate"):
            continue
        if not process_of(view, cid)["stages"].get(o["value"], {}).get("seal"):
            continue
        k.db.execute("UPDATE work_items SET state='done', result=?, note=?, updated=? WHERE change_id=? AND "
                     "change_set=? AND state IN ('open','claimed')", (cs_id, f"committed {o[MARK]}", at, cid, cs_id))
        work = [{key: w[key] for key in ("id", "kind", "item_key", "team", "state", "result", "note")}
                for w in _work_rows(k, cid)]
        manifest = {"record": build_record(k, view, cid, (view.csn, at)), "work": work}
        digest = h(manifest)
        k.db.execute("INSERT INTO change_records(change_id, csn, manifest, hash) VALUES (?,?,?,?)",
                     (cid, view.csn, canon(manifest), digest))
        out.append((cid, digest))
    return sorted(out)


def anchor(receipt_id, seals):
    return h([receipt_id] + [digest for _, digest in sorted(seals)])


def verify_records(k):
    problems, by_csn = [], {}
    for cid, csn, manifest, digest in k.db.execute(
            "SELECT change_id, csn, manifest, hash FROM change_records ORDER BY csn, change_id").fetchall():
        stored = json.loads(manifest)
        if h(stored) != digest:
            problems.append({"change_record": cid, "problem": "change record differs from its hash"})
        if h(build_record(k, k.view(csn), cid)) != h(stored.get("record")):
            problems.append({"change_record": cid, "problem": "change record differs from the record at its csn"})
        by_csn.setdefault(csn, []).append((cid, digest))
    # Every commit: its receipt is the one its hash names (the receipt carries the actor chain and the bound
    # change), and its anchor covers exactly the change records sealed at it, so a removed record shows too.
    for csn, cs_id, receipts_hash in k.db.execute(
            "SELECT csn, change_set, receipts_hash FROM commits ORDER BY csn").fetchall():
        row = k.db.execute("SELECT id, payload FROM receipts WHERE change_set=?", (cs_id,)).fetchone()
        if row is None or row[0] != "rcpt:" + h(json.loads(row[1]))[:16]:
            problems.append({"csn": csn, "problem": "commit receipt is missing or differs from its id"})
            continue
        if anchor(row[0], by_csn.get(csn, [])) != receipts_hash:
            problems.append({"change_record_csn": csn, "problem": "change records do not match their commit's anchor"})
    return problems


# ------------------------------------------------------------------------------------------- driver
class ChangeDriver:
    """svc:change-driver (docs/15 §3.6): level-triggered and deterministic. For each change it derives the desired
    work from its stage and unmet guards, creates what is missing and closes what is obsolete (with the reason),
    escalates overdue work to the change's coordinator, and drafts or commits the forward transition the stage
    model lets it drive. It holds no approval and no signing authority; the kernel re-checks everything at commit."""

    CURSOR = "change_driver_cursor"

    def __init__(self, kernel, principal=DRIVER):
        self.k, self.principal = kernel, principal

    # ----------------------------------------------------------------- triggers
    def on_events(self):
        """Reconcile the changes touched by commits since the cursor (a missed event only delays work)."""
        k = self.k
        cursor = int(k.meta_get(self.CURSOR) or 0)
        rows = k.db.execute("SELECT id, payload FROM outbox WHERE event='ChangeCommitted' AND id>? ORDER BY id",
                            (cursor,)).fetchall()
        view, touched = k.view(), set()
        for oid, payload in rows:
            touched |= self._touched(view, json.loads(payload)["change_set"])
            cursor = oid
        out = {cid: self._safe(cid) for cid in sorted(touched)}
        if rows:
            k.meta_set(self.CURSOR, str(cursor))         # a change that failed is retried by the next resync
        return out

    def resync(self):
        """Periodic full reconcile: every change, whatever events were seen."""
        ids = [r[0] for r in self.k.db.execute("SELECT id FROM entities WHERE type='Change' ORDER BY id").fetchall()]
        return {cid: self._safe(cid) for cid in ids}

    def _safe(self, cid):
        """One change's failure (say, a program the driver does not serve) never stops the others."""
        try:
            return self.reconcile(cid)
        except SoRError as e:
            return {"error": e.to_dict(), "created": [], "closed": [], "proposal": None}

    def _touched(self, view, cs_id):
        cs = self.k._load_cs(cs_id)
        out = {cs["change"]} if cs.get("change") else set()
        for o in self.k.committed_ops(cs_id) or []:
            if o["op"] in ("create", "set"):
                meta = view.meta(o["id"])
                if meta and meta["type"] in CHANGE_TYPES:
                    out.add(o["id"] if meta["type"] == "Change" else view.props(o["id"], record=False).get("change"))
            elif o["op"] == "release":
                for prop in ("item", "replacement"):
                    out |= {view.props(line, record=False).get("change")
                            for line in view.entities_with(prop, o["definition"], "ChangeLine")}
        return {c for c in out if c}

    # ----------------------------------------------------------------- reconcile
    def reconcile(self, cid):
        k = self.k
        view = k.view()
        g = GuardContext(k, view, cid)
        proc, stage = g.proc, g.props.get("stage")
        st = proc["stages"].get(stage, {})
        cc = view.schema().get("change_control") or {}
        coordinator = g.props.get("coordinator") or cc.get("coordinator")
        desired, resolved, satisfied = ({}, {}, set()) if st.get("final") else self._desired(g, st, cc, coordinator)
        due = stage_due(k, view, cid, proc, stage)
        now = k.now()
        if due is not None and now > due:
            # Escalation goes to the coordinator as more work. It never moves signing authority: approvals stay
            # with their qualifications, and a stand-in must hold the qualification by ordinary delegation.
            for key, spec in list(desired.items()):
                desired["escalate|" + key] = {"kind": "escalation", "team": coordinator, "subject": spec["subject"],
                                              "task": f"overdue since {iso(due)}: {spec['team']}: {spec['task']}"}
        observed = {w["item_key"]: w for w in _work_rows(k, cid)
                    if w["kind"] in ("change", "escalation") and w["state"] in ("open", "claimed")}
        created, closed = [], []
        for key, spec in sorted(desired.items()):
            if key not in observed:
                created.append(self._open_item(g, key, spec, due))
        for key, w in sorted(observed.items()):
            if key in desired:
                continue
            prefix, _, rest = key.partition("|")
            if key in resolved:
                state, result, note = resolved[key]
            elif prefix == "escalate":
                state, result, note = "done", None, "resolved: the overdue work is no longer open"
            elif prefix in satisfied or (prefix == "guard" and rest in satisfied):
                state, result, note = "done", None, "satisfied"
            elif st.get("final"):
                state, result, note = "cancelled", None, f"change is {stage}"
            else:
                state, result, note = "cancelled", None, f"no longer required in stage {stage}"
            if prefix == "approve" and w["change_set"] and \
                    k._load_cs(w["change_set"])["state"] not in ("Committed", "Abandoned"):
                k.abandon(w["change_set"], self.principal)       # its draft transition is no longer wanted
            k.db.execute("UPDATE work_items SET state=?, result=?, note=?, updated=? WHERE id=? AND state IN "
                         "('open','claimed')", (state, result, note, now, w["id"]))
            closed.append({"id": w["id"], "key": key, "state": state, "note": note})
        proposal = None if st.get("final") else self._advance(g, st)
        return {"stage": stage, "created": created, "closed": closed, "proposal": proposal}

    def _desired(self, g, st, cc, coordinator):
        desired, resolved, satisfied = {}, {}, set()
        fwd = st.get("forward")
        if not fwd:
            return desired, resolved, satisfied
        results = evaluate(self.k, g.view, g.cid, fwd)
        teams = cc.get("teams") or {}
        for r in results:
            if r["satisfied"]:
                satisfied.add(r["guard"])
            if r["guard"] == "lines_implemented":
                for line, lp in g.lines:
                    for v, s in g.statuses()[line].items():
                        key = f"impl|{line}|{v}"
                        if s["status"] == "pending":
                            desired[key] = {"kind": "change", "team": teams.get(v) or coordinator, "subject": lp["item"],
                                            "task": f"release {g.pn(lp['item'])} in {v} under {g.number}"}
                        elif s["status"] == "implemented":
                            resolved[key] = ("done", s["change_set"], f"satisfied by release {s['release']}")
                        else:
                            resolved[key] = ("cancelled", None, f"not applicable: {s.get('reason') or ''}".strip())
            elif r["guard"] == "evidence" and not r["satisfied"]:
                kind = r["params"]["kind"]
                team = ((g.proc.get("evidence") or {}).get(kind) or {}).get("team") or coordinator
                for reason in r["reasons"]:
                    line = reason.get("line")
                    subject = dict(g.lines).get(line, {}).get("item") if line else g.cid
                    desired[f"evidence|{kind}|{line or ''}|{reason.get('view') or ''}"] = {
                        "kind": "change", "team": team, "subject": subject,
                        "task": f"{g.number}: record {reason['text'][3:]}"}
            elif not r["satisfied"] and r["severity"] == "error" and r["guard"] != "elapsed":
                # The task names the guard only: its reasons may concern lines some team members cannot read.
                desired[f"guard|{r['guard']}"] = {"kind": "change", "team": coordinator, "subject": g.cid,
                                                  "task": f"{g.number} {fwd}: guard {r['guard']} is not satisfied "
                                                          f"(see change_status)"}
        approvals = transition_approvals(g.proc, fwd, g.props)
        if approvals and not blocking(results):
            quals = ", ".join(f"{a['qualification'][0]}({a['qualification'][1]}) x{a['quorum']}" for a in approvals)
            desired[f"approve|{fwd}"] = {"kind": "change", "team": coordinator, "subject": g.cid,
                                         "task": f"{g.number}: obtain approvals for {fwd}: {quals}"}
        return desired, resolved, satisfied

    def _open_item(self, g, key, spec, due):
        k = self.k
        n = k.db.execute("SELECT COUNT(*) FROM work_items WHERE change_id=? AND item_key=?", (g.cid, key)).fetchone()[0]
        wid = "work:" + h("change", g.cid, key, n)[:16]
        subject = spec["subject"]
        k.db.execute(
            "INSERT INTO work_items(id, reaction, version, subject, part_number, team, task, facets, csn, change_set, "
            "state, updated, change_id, kind, item_key, due) VALUES (?,?,?,?,?,?,?,?,?,?,'open',?,?,?,?,?) "
            "ON CONFLICT(id) DO NOTHING",
            (wid, "change-driver", g.props.get("process"), subject, g.pn(subject), spec["team"], spec["task"], "[]",
             k.head(), None, k.now(), g.cid, spec["kind"], key, due if spec["kind"] == "change" else None))
        return wid

    def _approval_item(self, cid, transition):
        row = self.k.db.execute("SELECT id, change_set FROM work_items WHERE change_id=? AND item_key=? AND state IN "
                                "('open','claimed')", (cid, f"approve|{transition}")).fetchone()
        return row

    def _advance(self, g, st):
        """Draft (and, without approvals, commit) the forward transition once every guard holds."""
        k, me = self.k, self.principal
        fwd = st.get("forward")
        t = g.proc["transitions"].get(fwd) if fwd else None
        if not t or not t.get("driver") or blocking(evaluate(k, g.view, g.cid, fwd)):
            return None
        item = self._approval_item(g.cid, fwd) if t["driver"] == "propose" else None
        if item and item[1]:
            state = k._load_cs(item[1])["state"]
            if state == "Approved":
                out = k.commit(item[1], me)
                if out["status"] == "Committed":
                    k.db.execute("UPDATE work_items SET state='done', result=?, note=?, updated=? WHERE id=? AND "
                                 "state IN ('open','claimed')", (item[1], f"committed {fwd}", k.now(), item[0]))
                    return {"transition": fwd, "change_set": item[1], **out}
                if out["status"] not in ("Stale", "Conflicted"):
                    return {"transition": fwd, "change_set": item[1], **out}
            elif state == "UnderReview":
                return {"transition": fwd, "change_set": item[1], "status": "UnderReview"}
        # Earlier drafts of this transition (stale, or left by a cancelled item) are abandoned before drafting again.
        for (old,) in k.db.execute("SELECT change_set FROM work_items WHERE change_id=? AND item_key=? AND "
                                   "change_set IS NOT NULL", (g.cid, f"approve|{fwd}")).fetchall():
            if k._load_cs(old)["state"] not in ("Committed", "Abandoned"):
                k.abandon(old, me)
        cs = None
        try:
            cs = k.open_change_set(me, f"{g.number}: {fwd}", change=g.cid)
            k.apply_intent(cs, me, "advance_change", {"change": g.cid, "transition": fwd})
            dr = k.dry_run(cs, me)
            if dr["state"] != "Proposed":
                k.abandon(cs, me)
                return {"transition": fwd, "status": "Draft", "findings": dr["findings"]}
            if t["driver"] == "commit":
                out = k.commit(cs, me)
                if out["status"] != "Committed":
                    k.abandon(cs, me)
                return {"transition": fwd, "change_set": cs, **out}
            k.submit(cs, me)
        except SoRError as e:                     # e.g. the driver does not serve this program, or the stage moved
            if cs is not None:
                k.abandon(cs, me)
            return {"transition": fwd, "change_set": cs, "status": e.code, "message": e.message}
        if item:
            k.db.execute("UPDATE work_items SET change_set=?, updated=? WHERE id=?", (cs, k.now(), item[0]))
        return {"transition": fwd, "change_set": cs, "status": "UnderReview"}
