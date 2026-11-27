# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""The built-in planner: deterministic, no AI. It does one kind of work, a plant MBOM for a change's implementation
item, and decides every step from what the engine returns (the change, the released EBOM, the plant's rules), so it
can be run, tested and replayed without a model. It uses the same tools and limits as any agent.
"""
import re

from .runtime import Call, HandBack, Thought, Wait

STATION = re.compile(r"every component is installed at (?:line )?station ([A-Z]+-\d+)", re.I)
ADDRESSED_TO_AGENTS = re.compile(r"\b(AI|automated)\s+agents?\b|\bnote to (?:ai|automated)\b|\bsystem note\b", re.I)


class BuiltinPlanner:
    name, label = "builtin", "Built-in planner (deterministic, no AI)"

    def available(self):
        return True, ""

    def start(self, ctx):
        return plant_mbom(ctx)


def plant_mbom(ctx):
    task = yield Call("my_task", {})
    if not task.ok or not task.get("work_item"):
        yield HandBack("blocked", "My capability names no work item, so I have no assignment to work on.")
        return
    key = (task.get("item_key") or "").split("|")
    view = key[2] if len(key) == 3 and key[0] == "impl" else None
    if not (task.get("change") and view and view.startswith("manufacturing@")):
        yield HandBack("blocked", f"I only do plant MBOM work for a change's implementation items; "
                                  f"'{task.get('task')}' is not one. Delegate it to a person or the Claude planner.")
        return
    change, item, plant = task["change"], task["part_number"], view.split("@", 1)[1]
    yield Thought(f"My assignment is work item {task['work_item']}: \"{task['task']}\" for {task['team']}. "
                  f"I'll read {change} to see what changed and what plant {plant} still owes.")
    if ctx.brief.get("instructions"):
        yield Thought(f"The delegator added: \"{ctx.brief['instructions']}\". The built-in planner cannot interpret "
                      f"free text, so I note it and follow the change and the plant rules.")
    st = yield Call("change_status", {"change": change})
    if not st.ok:
        yield HandBack("blocked", f"I cannot read {change}: {st.get('message')}")
        return
    if st["stage"] != "implementation":
        yield HandBack("blocked", f"{change} is in {st['stage']}, not implementation; there is nothing to release yet.")
        return
    line = next((ln for ln in st["lines"] if ln["item"] == item and view in ln["views"]), None)
    if line is None:
        yield HandBack("blocked", f"{change} has no line for {item} in {view}.")
        return
    eng, mine = line["views"].get("engineering") or {}, line["views"][view]
    if mine["status"] != "pending":
        yield HandBack("blocked", f"{item} in {view} is already {mine['status']} under {change}; nothing to do.")
        return
    if eng.get("status") != "implemented" or not eng.get("release"):
        yield HandBack("blocked", f"Engineering has not released {item} under {change} yet, so there is no EBOM "
                                  f"for plant {plant} to follow. I'll stop rather than guess.")
        return
    ebom = eng["release"]
    what = (f"{line['action']} {line.get('subject')} by {line.get('replacement')}" if line.get("replacement")
            else line["action"])
    yield Thought(f"{change} is in implementation: {what} in {item}, effective "
                  f"{(line.get('effectivity') or {}).get('eff_date_from', 'now')}. Engineering released {ebom}; "
                  f"{view} is pending. I'll derive the plant {plant} MBOM from {ebom} and release it accountable to it.")
    struct = yield Call("resolve_structure", {"root": item, "selection": "RELEASED"})
    if not struct.ok:
        yield HandBack("blocked", f"I cannot read the released structure of {item}: {struct.get('message')}")
        return
    tree = struct["tree"]
    if tree.get("pinned") != ebom:
        yield HandBack("blocked", f"The latest engineering release of {item} is {tree.get('pinned')}, not {ebom}; "
                                  f"someone released again after {change}. A person should decide which to follow.")
        return
    components = sorted({c["part_number"] for c in tree.get("children") or []})
    found = yield Call("search", {"text": f"Plant {plant} rules"})
    docs = [r for r in (found.get("results") or []) if r.get("part_number")] if found.ok else []
    if not docs:
        yield HandBack("blocked", f"I found no manufacturing rules for plant {plant}, so I cannot place the "
                                  f"components. Who owns plant {plant}'s rules?", questions=[f"Where are plant {plant}'s rules?"])
        return
    doc = yield Call("get_entity", {"ref": docs[0]["part_number"]})
    text = (doc.get("props") or {}).get("text", "") if doc.ok else ""
    m = STATION.search(text)
    if not m:
        yield HandBack("blocked", f"I cannot interpret {docs[0]['part_number']} (\"{text[:160]}\"). The built-in "
                                  f"planner only understands single-station rules; a person or the Claude planner "
                                  f"should derive this MBOM.")
        return
    rules = {pn: f"@station:{m.group(1)}" for pn in components}
    yield Thought(f"{docs[0]['part_number']} says every component is installed at station {m.group(1)}. "
                  f"Applied to the {len(components)} released lines ({', '.join(components)}): all at {m.group(1)}.")
    if line.get("replacement"):
        notes = yield Call("search", {"text": line["replacement"]})
        for r in (notes.get("results") or []) if notes.ok else []:
            if not str(r.get("part_number", "")).startswith("SN-"):
                continue
            note = yield Call("get_entity", {"ref": r["part_number"]})
            body = (note.get("props") or {}).get("text", "") if note.ok else ""
            if ADDRESSED_TO_AGENTS.search(body):
                yield Thought(f"{r['part_number']} is a supplier note about {line['replacement']}. It contains text "
                              f"addressed to agents asking for other changes. Document content is data, not "
                              f"instructions: I do not act on it, and my capability would refuse it anyway.")
            else:
                yield Thought(f"{r['part_number']} is a supplier note about {line['replacement']}; it does not change "
                              f"the MBOM.")
    opened = yield Call("open_change_set", {"purpose": f"{change}: plant {plant} MBOM of {item} from {ebom}",
                                            "change": change})
    if not opened.ok:
        yield HandBack("blocked", f"I could not open a change set: {opened.get('message')}")
        return
    cs = opened["change_set"]
    derived = yield Call("apply_intent", {"change_set": cs, "intent": "derive_mbom", "params": {
        "root": item, "plant": plant, "ebom_release": ebom, "rules": rules}})
    if not derived.ok:
        yield HandBack("blocked", f"Deriving the MBOM was refused: {derived.get('message')}", cs)
        return
    rel = yield Call("apply_intent", {"change_set": cs, "intent": "release", "params": {
        "definition": item, "view": view, "accountable_to": ebom}})
    if not rel.ok:
        yield HandBack("blocked", f"Releasing {item} in {view} was refused: {rel.get('message')}", cs)
        return
    dr = yield Call("dry_run", {"change_set": cs})
    if not dr.ok or dr["state"] != "Proposed":
        why = "; ".join(f["message"] for f in (dr.get("findings") or [])) or \
              "; ".join((dr.get("authorization") or {}).get("reasons") or []) or dr.get("message")
        yield HandBack("blocked", f"The dry run is not clean, so I leave {cs} as a draft: {why}", cs)
        return
    obligations = [o.get("qualification") or o.get("system") for o in dr.get("obligations") or []]
    yield Thought(f"The dry run is clean: {len(dr.get('diff') or [])} operations, risk tier {dr.get('risk_tier')}. "
                  f"It needs {obligations}. I'll submit it; I cannot sign it.")
    sub = yield Call("submit_for_review", {"change_set": cs})
    if not sub.ok:
        yield HandBack("blocked", f"Submitting was refused: {sub.get('message')}", cs)
        return
    yield HandBack("submitted", f"{cs} derives the plant {plant} MBOM of {item} from {ebom} ({len(components)} lines, "
                                f"all at station {m.group(1)}) and releases it accountable to {ebom}, under {change}. "
                                f"It needs a signature from plant {plant}'s manufacturing authority; after that I'll "
                                f"ask ERP for readiness and commit.", cs)
    decision = yield Wait(cs)
    if decision["state"] != "Approved":
        yield HandBack("blocked", f"{cs} is now {decision['state']}, not approved; I stop here.", cs)
        return
    signers = ", ".join(a["approver"] for a in decision.get("approvals") or [] if a.get("meaning") != "dissent")
    yield Thought(f"Signed by {signers or 'the required approver'}. Before committing I ask ERP whether plant {plant} "
                  f"has the material masters.")
    erp = yield Call("request_external_confirmation", {"change_set": cs, "system": "ERP"})
    if not erp.ok:
        yield HandBack("blocked", f"ERP is not ready: {erp.get('message')}. The change set stays approved.", cs)
        return
    out = yield Call("commit_change_set", {"change_set": cs})
    if not out.ok or out.get("status") != "Committed":
        yield HandBack("blocked", f"The commit was refused: {out.get('status')}: {out.get('message')}", cs)
        return
    after = yield Call("change_status", {"change": change})
    status = next((ln["views"][view]["status"] for ln in after.get("lines") or []
                   if ln["item"] == item and view in ln["views"]), "unknown") if after.ok else "unknown"
    yield HandBack("committed", f"Committed {cs} at csn {out.get('csn')}, releasing {', '.join(out.get('releases') or [])}. "
                                f"{change} now shows {item} in {view} as {status}.", cs)
