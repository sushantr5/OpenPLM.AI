# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""ECN-201 across two plants: a multi-step change process without a workflow engine (docs/15 §4).

P-200 replaces P-100 in A-10 for builds from 2027-07-01, in engineering and in plants A and B.
- The change object and its stage are record data; every step is an explicit transition, its own commit.
- An agent drafts the impact analysis under a capability scoped to the change; it never approves.
- Released content changes only under the approved change, within its lines (change.authorized).
- The driver (svc:change-driver) opens work per plant, escalates when plant B is overdue, commits the
  `implemented` transition when the join holds, and proposes the board and closure decisions. It signs nothing.
- Closure seals a change record that verify_history checks.

Usage (from prototype/):  python demo/change_process.py [--db demo/change_process.db]
"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from sor import changes as CH  # noqa: E402
from sor.changes import ChangeDriver  # noqa: E402
from sor.integration import SimulatedERP  # noqa: E402
from sor.kernel import Kernel  # noqa: E402
from sor.seed import seed  # noqa: E402

ECN = "ECN-201"
ENG, DA, CM = "human:e.mueller", "human:r.chen", "human:c.meyer"
BOARD = ("human:b.one", "human:b.two", "human:b.three")
ANALYST = "agent:change-analyst#3"
VIEWS = ["engineering", "manufacturing@A", "manufacturing@B"]
CONTROL = {"programs": ["program:X"], "coordinator": "team:change-office",
           "teams": {"engineering": "group:design-x", "manufacturing@A": "team:plant-a",
                     "manufacturing@B": "team:plant-b"}}
EBOM = "A-10:engineering:B"
RULES = {"A": {"H-100": "K-1", "P-100": "K-1", "P-200": "K-1", "F-8": "K-1", "S-3": "K-2", "S-7": "@station:FA-3"},
         "B": {pn: "@station:B-1" for pn in ("H-100", "P-100", "P-200", "F-8", "S-3", "S-7")}}
PLANTS = {"A": ("human:j.ortiz", "human:m.ali"), "B": ("human:b.kumar", "human:b.weber")}
DAY = 86400.0


def organisation(d):
    for p in BOARD + (CM, "human:b.kumar", "human:b.weber"):
        d.add_principal(p, "human", org="org:acme", us_person=True)
    d.define_role("ChangeBoard@X", [["change_board", "program:X"]])
    d.define_role("ConfigMgmt@X", [["configuration_management", "program:X"]])
    d.define_role("PlantPlanner@B", [["planner", "plant:B"]])
    d.define_role("PlantMfgAuthority@B", [["manufacturing_authority", "plant:B"]])
    for p in BOARD:
        d.assign_role(p, "ChangeBoard@X")
    d.assign_role(CM, "ConfigMgmt@X")
    d.assign_role("human:b.kumar", "PlantPlanner@B")
    d.assign_role("human:b.weber", "PlantMfgAuthority@B")
    d.add_group("team:plant-a", ["human:j.ortiz", "human:k.lee"])
    d.add_group("team:plant-b", ["human:b.kumar"])
    d.add_group("team:quality", ["human:q.nguyen"])
    d.add_group("team:change-office", [CM])
    d.add_principal(CH.DRIVER, "service", org="org:acme")
    d.add_relation(CH.DRIVER, "change_driver", "program:X")
    d.add_agent_config("agentcfg:change-analyst@1.0", ["record_change_evidence"])
    d.add_agent(ANALYST, "agentcfg:change-analyst@1.0", ENG, "org:acme")


class Flow:
    def __init__(self, k, out=print):
        self.k, self.out = k, out
        self.driver = ChangeDriver(k)

    def say(self, text=""):
        self.out(text)

    def step(self, title, principal, intents, approvers=(), dissent=(), change=None, token=None, erp=False):
        """Draft → dry run → submit → approve → commit. Returns (change set, outcome or dry run)."""
        k = self.k
        cs = k.open_change_set(principal, title, capability=token, change=change)
        for name, params in intents:
            k.apply_intent(cs, principal, name, params)
        dr = k.dry_run(cs, principal)
        needs = ", ".join(f"{o['qualification'][0]}({o['qualification'][1]})" + (f" x{o['quorum']}" if o.get("quorum", 1) > 1 else "")
                          for o in dr["obligations"] if o["kind"] == "approval") or "nothing (author's own commit)"
        self.say(f"\n▶ {title}")
        self.say(f"  {principal}{' under ' + change if change else ''}: risk {dr['risk_tier']} · needs {needs}")
        if dr["state"] != "Proposed":
            for f in dr["findings"]:
                self.say(f"  ✗ {f['rule']}: {f['message']}")
            k.abandon(cs, principal)
            return cs, dr
        k.submit(cs, principal)
        for a in approvers:
            k.approve(cs, a)
        for a in dissent:
            k.approve(cs, a, meaning="dissent")
        if erp:
            k.confirm_external(cs, "ERP")
        out = k.commit(cs, principal)
        signed = [f"{a} ✓" for a in approvers] + [f"{a} dissent" for a in dissent]
        self.say(f"  ✓ {out['status']} at csn {out.get('csn')}" + (f" · signed {', '.join(signed)}" if signed else "")
                 + (f" · releases {out['releases']}" if out.get("releases") else ""))
        return cs, out

    def drive(self, label="driver"):
        """One reconcile pass of the driver over every change; prints what it did."""
        results = self.driver.resync()
        for r in results.values():
            for wid in r["created"]:
                w = self.k.db.execute("SELECT team, task FROM work_items WHERE id=?", (wid,)).fetchone()
                self.say(f"  {label}: opened {wid} for {w[0]}: {w[1]}")
            for c in r["closed"]:
                self.say(f"  {label}: {c['state']} {c['id']} ({c['note']})")
            p = r["proposal"]
            if p:
                self.say(f"  {label}: {p['transition']} → {p['status']}" + (f" ({p['change_set']})" if p.get("change_set") else ""))
        return results

    def status(self, principal=DA):
        return CH.change_status(self.k, principal, ECN)


def run(k, wait, out=print):
    """Run ECN-201 on a seeded kernel (k.external['ERP'] must be set). `wait(seconds)` moves the clock that the
    kernel and the ERP adapter read. Returns a result summary."""
    k.update_directory(organisation)
    f = Flow(k, out)
    f.say("=" * 100)
    f.say("CONFIGURATION: stage model cm-basic@1.0 and change control for program X (one admin proposes, one approves)")
    f.step("Admin: register the stage model and switch on change control", "human:admin1", [("schema_change", {"ops": [
        {"op": "add_process", "process": CH.CM_BASIC}, {"op": "set_change_control", "config": CONTROL}]})],
        ["human:admin2"])
    f.step("Design: new bracket P-200 (new items are free until their first release)", ENG, [
        ("create_part", {"type": "MechanicalPart", "part_number": "P-200", "program": "program:X",
                         "assertions": {"name": "Bracket, reinforced", "material": "Al 7075-T6",
                                        "mass": {"value": 0.42, "unit": "kg"}, "thickness_mm": 6.0,
                                        "hole_pattern": "2xM6@40"}}),
        ("release", {"definition": "P-200"})], [DA])

    f.say("\n" + "=" * 100)
    f.say(f"1. DRAFT  {ECN}: P-200 replaces P-100 in A-10 for builds from 2027-07-01")
    f.step(f"Engineer: create {ECN} with one line (engineering, plant A, plant B)", ENG, [
        ("create_change", {"number": ECN, "title": "P-200 replaces P-100 in A-10", "program": "program:X",
                           "reason": "P-100 cracks in the fatigue test", "process": "cm-basic",
                           "coordinator": "team:change-office"}),
        ("add_change_line", {"change": ECN, "item": "A-10", "action": "supersede", "subject": "P-100",
                             "replacement": "P-200", "views": VIEWS, "eff_date_from": "2027-07-01"})])
    f.step("Engineer: submit", ENG, [("advance_change", {"change": ECN, "transition": "submit"})], change=ECN)

    f.say("\n" + "=" * 100)
    f.say("2. ANALYSIS")
    cid = CH.find_change(k.view(), ECN)
    token = k.caps.mint(ENG, ENG, ANALYST, f"{ECN}: impact analysis", ["record_change_evidence"],
                        [{"kind": "entities", "ids": [cid]}])
    used = k.where_used(ANALYST, "P-100")["used_in"]
    analysis = (f"P-100 is used in {', '.join(u['part_number'] + ' (' + u['view'] + ')' for u in used)}. "
                f"A-10 is built in plants A and B; both MBOMs follow the new EBOM. Interchangeable (two-way).")
    f.step("Agent (capability scoped to the change): record the impact analysis", ANALYST, [
        ("record_change_evidence", {"change": ECN, "kind": "impact_analysis", "text": analysis})], [DA], token=token)
    _, early = f.step("Engineer: try to supersede before the decision", ENG, [
        ("supersede_part", {"old": "P-100", "new": "P-200", "parents": ["A-10"], "eff_date_from": "2027-07-01",
                            "interchangeability": "TWO_WAY"})], [DA], change=ECN)
    f.step("Configuration management: classify major, full track (recorded as the classifier)", CM, [
        ("set_attributes", {"entity": ECN, "assertions": {"classification": "major", "track": "full"}})])
    f.step("Engineer: propose for decision", ENG, [("advance_change", {"change": ECN, "transition": "propose"})],
           change=ECN)

    f.say("\n" + "=" * 100)
    f.say("3. DECISION  (the driver drafts the disposition; the board signs it)")
    proposal = f.drive()[cid]["proposal"]
    k.approve(proposal["change_set"], BOARD[0])
    k.approve(proposal["change_set"], BOARD[1])
    k.approve(proposal["change_set"], BOARD[2], meaning="dissent")
    f.say(f"  board: {BOARD[0]} and {BOARD[1]} approve, {BOARD[2]} dissents (recorded, not counted)")
    f.drive()

    f.say("\n" + "=" * 100)
    f.say("4. ENGINEERING  (under the approved change, within its line)")
    f.drive()
    f.step("Engineer: supersede P-100 → P-200 in A-10 from 2027-07-01", ENG, [
        ("supersede_part", {"old": "P-100", "new": "P-200", "parents": ["A-10"], "eff_date_from": "2027-07-01",
                            "interchangeability": "TWO_WAY"})], [DA], change=ECN)
    f.step("Engineer: release EBOM A-10/B", ENG, [("release", {"definition": "A-10"})], [DA], change=ECN)
    f.drive()

    f.say("\n" + "=" * 100)
    f.say("5. PLANTS")
    planner, authority = PLANTS["A"]
    f.step("Plant A: derive MBOM@A from A-10/B", planner, [("derive_mbom", {
        "root": "A-10", "plant": "A", "ebom_release": EBOM, "rules": RULES["A"]})], [authority], change=ECN)
    f.step("Plant A: release MBOM@A", planner, [("release", {
        "definition": "A-10", "view": "manufacturing@A", "accountable_to": EBOM})], [authority], change=ECN, erp=True)
    f.drive()
    wait(31 * DAY)                                                    # a month later: plant B has not released
    f.say("\n  … 31 days later")
    f.drive()
    overdue = f.status()
    f.say("\n  change_status (as the design authority sees it):")
    for line in CH.render_status(overdue).splitlines():
        f.say("    " + line)
    planner, authority = PLANTS["B"]
    f.step("Plant B: derive MBOM@B from A-10/B", planner, [("derive_mbom", {
        "root": "A-10", "plant": "B", "ebom_release": EBOM, "rules": RULES["B"]})], [authority], change=ECN)
    f.step("Plant B: release MBOM@B", planner, [("release", {
        "definition": "A-10", "view": "manufacturing@B", "accountable_to": EBOM})], [authority], change=ECN, erp=True)
    f.drive()

    f.say("\n" + "=" * 100)
    f.say("6. VERIFICATION AND CLOSURE")
    f.drive()
    line = next(e for e, _ in CH.lines_of(k.view(), cid))
    f.step("Quality: first-article verification", "human:q.nguyen", [("record_change_evidence", {
        "change": ECN, "kind": "verification", "line": line, "result": "pass",
        "text": "first articles from plants A and B inspected"})], [DA])
    proposal = f.drive()[cid]["proposal"]
    k.approve(proposal["change_set"], CM)
    f.say(f"  configuration management: {CM} signs the closure")
    f.drive()

    f.say("\n" + "=" * 100)
    f.say("RESULTS")
    final = f.status()
    for t in final["transitions"]:
        signed = ", ".join(f"{a}{' (dissent)' if m == 'dissent' else ''}" for a, m in t["signatures"]) or "—"
        f.say(f"  csn {t['csn']:>3}  {t['by']:<12} → {t['stage']:<15} by {' → '.join(t['chain'])}; signed: {signed}")
    f.say(f"  sealed change record: csn {final['record']['csn']}, hash {final['record']['hash'][:16]}…")
    work = k.db.execute("SELECT kind, state, COUNT(*) FROM work_items WHERE change_id=? GROUP BY kind, state "
                        "ORDER BY kind, state", (cid,)).fetchall()
    f.say("  work items: " + ", ".join(f"{n} {kind} {state}" for kind, state, n in work))
    verify = k.verify_history()
    f.say(f"  history verifies: {verify['ok']} ({verify['commits']} commits)")
    return {"early": early, "overdue": overdue, "final": final, "verify": verify, "work": work,
            "analysis_chain": k.blame(next(e for e, p in CH.evidence_of(k.view(), cid)
                                           if p["kind"] == "impact_analysis"), "text")["chain"]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.path.join(HERE, "change_process.db"))
    a = ap.parse_args()
    for suffix in ("", "-wal", "-shm"):
        if os.path.exists(a.db + suffix):
            os.remove(a.db + suffix)
    clock = {"t": 1_800_000_000.0}
    k = Kernel(a.db, now=lambda: clock["t"])
    seed(k)
    k.external["ERP"] = SimulatedERP(k.now)
    run(k, lambda seconds: clock.update(t=clock["t"] + seconds))
    k.close()


if __name__ == "__main__":
    main()
