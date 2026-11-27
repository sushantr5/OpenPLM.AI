# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Two-plant engineering flow, end to end (walkthrough: demo/TWO_PLANT_WALKTHROUGH.md).

ECN-101  new actuator A-20: parts with part properties, an EBOM with BOM-line properties, a release that a data
         gate blocks until a drawing number is added, and two differently structured MBOMs — plant A by a
         human planner, plant B by an AI agent under a capability — each released after ERP readiness.
ECN-102  replace bracket P-300 with P-310 from unit 1001: supersede, EBOM release B, plants notified by work
         items, both MBOMs re-derived (desired state) and re-released; effectivity resolves per unit.

Usage (from prototype/):  python demo/two_plants.py [--db demo/two_plants.db]
"""
import argparse
import os
import sys
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from sor.integration import OutboxRelay, SimulatedERP  # noqa: E402
from sor.kernel import Kernel  # noqa: E402
from sor.process import WorkQueue  # noqa: E402
from sor.seed import seed  # noqa: E402

ECN1 = "ECN-101: new actuator A-20, built in plants A and B"
ECN2 = "ECN-102: replace bracket P-300 with reinforced P-310 from unit 1001"
AGENT_B = "agent:mbom-planner#B7"
EBOM_A, EBOM_B = "A-20:engineering:A", "A-20:engineering:B"
RULES_A = {"P-300": "KA-20-1", "P-301": "KA-20-1", "F-8": "KA-20-1", "S-30": "KA-20-2"}     # two kits
RULES_B = {"P-300": "KB-20-1", "P-301": "KB-20-1", "F-8": "KB-20-1", "S-30": "@station:B-2"}  # one kit + station

CONFIG = [
    {"op": "add_property", "type": "MechanicalPart", "prop": "finish",
     "spec": {"type": "str", "vocabulary": ["anodized", "powder-coat", "zinc-plated", "none"]}},
    {"op": "add_property", "type": "MechanicalPart", "prop": "drawing_no", "spec": {"type": "str"}},
    {"op": "add_property", "type": "Assembly", "prop": "top_level", "spec": {"type": "bool"}},
    {"op": "add_property", "type": "Usage", "prop": "ref_designators", "spec": {"type": "list"}},
    {"op": "add_property", "type": "Usage", "prop": "torque_nm", "spec": {"type": "number"}},
    {"op": "add_property", "type": "Usage", "prop": "operation", "spec": {"type": "str"}},
    {"op": "add_rule", "kind": "gate", "rule": {"id": "gate.drawing", "version": "1.0", "type": "MechanicalPart",
                                                "view": "engineering", "require": ["drawing_no"]}},
] + [{"op": "add_rule", "kind": "reaction", "rule": {
    "id": f"mbom.sync.{plant}", "version": "1.0", "on": "release", "type": "Assembly", "view": "engineering",
    "when": {"top_level": True}, "team": f"team:plant-{plant}",
    "task": f"derive the plant {plant.upper()} MBOM for the new EBOM release"}} for plant in ("a", "b")]


def part(pn, name, mass, **props):
    return ("create_part", {"type": "MechanicalPart", "part_number": pn, "program": "program:X",
                            "assertions": dict(name=name, mass={"value": mass, "unit": "kg"}, **props)})


class Flow:
    def __init__(self, k, out=print):
        self.k, self.out = k, out
        self.steps = []

    def say(self, text=""):
        self.out(text)

    def step(self, title, principal, intents, approver=None, token=None, purpose=ECN1, erp=False):
        """Draft → dry run → submit → approve → (ERP readiness) → commit, printing what a user would see."""
        k = self.k
        cs = k.open_change_set(principal, purpose, capability=token)
        for name, params in intents:
            k.apply_intent(cs, principal, name, params)
        dr = k.dry_run(cs, principal)
        quals = [" + ".join(o["qualification"]) if o["kind"] == "approval" else f"{o['system']} readiness"
                 for o in dr["obligations"]]
        self.say(f"\n▶ {title}")
        self.say(f"  change set {cs}  by {principal}   purpose: {purpose.split(':')[0]}")
        self.say(f"  dry run: {len(dr['diff'])} ops · risk {dr['risk_tier']} · needs: {', '.join(quals) or 'nothing'}")
        new_ids = {o["id"] for o in dr["diff"] if o["op"] == "create"}
        made = Counter(o["type"] for o in dr["diff"] if o["op"] == "create")
        touched = {o["id"] for o in dr["diff"] if o["op"] == "set" and o["id"] not in new_ids}
        rels = sum(1 for o in dr["diff"] if o["op"] == "release")
        parts = [f"creates {n} {t}" for t, n in sorted(made.items())] +             ([f"updates {len(touched)} existing"] if touched else []) + ([f"{rels} release(s)"] if rels else [])
        self.say(f"  diff: {' · '.join(parts)}")
        diff_summary = parts
        for r in dr["reactions"]:
            self.say(f"  will request work: {r['team']} — {r['task']}")
        rec = {"title": title, "change_set": cs, "purpose": purpose, "principal": principal, "dry_run": dr,
               "approver": approver, "needs": quals, "diff_summary": None}
        rec["diff_summary"] = diff_summary
        self.steps.append(rec)
        if dr["state"] != "Proposed":
            for f in dr["findings"]:
                self.say(f"  ✗ finding {f['rule']}: {f['message']}")
            self.say("  → stays a draft until fixed")
            rec["outcome"] = {"status": "Draft"}
            return rec
        k.submit(cs, principal)
        if approver:
            k.approve(cs, approver)
        if erp:
            k.confirm_external(cs, "ERP")
        out = k.commit(cs, principal)
        rec["outcome"] = out
        extra = f"  releases {out['releases']}" if out.get("releases") else ""
        self.say(f"  ✓ {out['status']} at csn {out.get('csn')}" + (f", approved by {approver}" if approver else "")
                 + extra)
        return rec

    # ------------------------------------------------------------------------------------------- views
    def label(self, view, ref):
        return ref[4:] if ref.startswith("rel:") else view.props(ref, record=False).get("part_number", ref)

    def show_structure(self, root, view_name, title):
        v = self.k.view()
        self.say(f"\n  {title}")

        def walk(eid, depth):
            usages = v.usages_of_parent(eid, view_name)
            for u in sorted(usages, key=lambda x: (str(v.props(x, record=False).get("slot")),
                                                   self.label(v, v.props(x, record=False)["child"]))):
                p = v.props(u, record=False)
                bits = [f"qty {p['qty']}"]
                if p.get("slot"):
                    bits.insert(0, f"find {p['slot']}")
                if p.get("eff_from") or p.get("eff_to"):
                    bits.append(f"units {p.get('eff_from') or 1}–{p.get('eff_to') or '∞'}")
                for key in ("station", "operation", "torque_nm", "ref_designators"):
                    if p.get(key) is not None:
                        bits.append(f"{key} {p[key]}")
                self.say(f"  {'   ' * depth}├─ {self.label(v, p['child']):<24} " + " · ".join(bits))
                if not p["child"].startswith("rel:"):
                    walk(p["child"], depth + 1)
        self.say(f"  {self.label(v, root)}")
        walk(root, 0)

    def show_parts(self, pns):
        v = self.k.view()
        self.say()
        self.say("  Part properties (facts about each definition):")
        for pn in pns:
            p = v.props(v.find_by_pn(pn), record=False)
            mass = p.get("mass")
            self.say(f"  {pn:<7} {p.get('name', ''):<32} material {str(p.get('material', '—')):<12} finish "
                     f"{str(p.get('finish', '—')):<12} drawing {str(p.get('drawing_no', '—')):<8} "
                     f"mass {mass['value'] if mass else '—'} kg")

    def builds(self, principal, view_name, unit):
        tree = self.k.resolve(principal, "A-20", view_name=view_name, selection="RELEASED", unit=unit)["tree"]
        out = []

        def walk(n):
            for c in n["children"]:
                if c["children"] and c.get("part_number", "").startswith("K"):
                    walk(c)
                else:
                    out.append(f"{c.get('part_number')}×{c['qty']}")
        walk(tree)
        return sorted(out)


def configure(k):
    def directory(d):
        d.add_principal("human:b.kumar", "human", org="org:acme", us_person=True)
        d.add_principal("human:b.weber", "human", org="org:acme", us_person=True)
        d.define_role("PlantPlanner@B", [["planner", "plant:B"]])
        d.define_role("PlantMfgAuthority@B", [["manufacturing_authority", "plant:B"]])
        d.assign_role("human:b.kumar", "PlantPlanner@B")
        d.assign_role("human:b.weber", "PlantMfgAuthority@B")
        d.add_group("team:plant-a", ["human:j.ortiz", "human:k.lee"])
        d.add_group("team:plant-b", ["human:b.kumar"])
        d.add_agent_config("agentcfg:mbom-planner-b@1.0", ["derive_mbom", "add_usage", "allocate", "release"])
        d.add_agent(AGENT_B, "agentcfg:mbom-planner-b@1.0", "human:b.kumar", "org:acme")
    k.update_directory(directory)


def run(k, out=print):
    """Run both ECNs on a seeded kernel (k.external['ERP'] must be set). Returns a result summary."""
    f = Flow(k, out)
    configure(k)
    queue = WorkQueue(k)
    relay = OutboxRelay(k, k.external["ERP"])

    f.say("=" * 100)
    f.say("CONFIGURATION — schema, rules and plant B organization (governed: one admin proposes, another approves)")
    f.step("Admin: part/BOM-line properties, drawing gate, plant reactions", "human:admin1",
           [("schema_change", {"ops": CONFIG})], "human:admin2", purpose="CFG-7: two-plant product setup")
    f.step("Plant A planner: kits for A-20", "human:j.ortiz", [
        ("create_part", {"type": "ManufacturingKit", "part_number": pn, "program": "program:X", "plant": "plant:A",
                         "assertions": {"name": name}})
        for pn, name in (("KA-20-1", "A-20 bracket pre-assembly kit"), ("KA-20-2", "A-20 drive build kit"))],
        "human:m.ali", purpose="CFG-7: two-plant product setup")
    f.step("Plant B planner: one complete kit for A-20", "human:b.kumar", [
        ("create_part", {"type": "ManufacturingKit", "part_number": "KB-20-1", "program": "program:X",
                         "plant": "plant:B", "assertions": {"name": "A-20 complete assembly kit"}})],
        "human:b.weber", purpose="CFG-7: two-plant product setup")

    f.say("\n" + "=" * 100)
    f.say(ECN1)
    f.step("Design: parts (part properties) and the EBOM (BOM-line properties)", "human:e.mueller", [
        part("P-300", "Bracket", 0.30, material="Al 6061-T6", finish="anodized", drawing_no="DRW-300",
             thickness_mm=5.0),
        part("P-301", "Cover plate", 0.45, material="Steel S235", finish="powder-coat"),     # no drawing yet
        part("C-243", "Threadlocker, medium strength", 0.001, finish="none", drawing_no="DS-243"),
        ("create_part", {"type": "Assembly", "part_number": "S-30", "program": "program:X",
                         "assertions": {"name": "Drive sub-assembly"}}),
        ("create_part", {"type": "Assembly", "part_number": "A-20", "program": "program:X",
                         "assertions": {"name": "Actuator A-20", "top_level": True}}),
        ("add_usage", {"parent": "S-30", "child": "SH-1", "qty": 1, "slot": "10"}),
        ("add_usage", {"parent": "S-30", "child": "B-2", "qty": 2, "slot": "20"}),
        ("add_usage", {"parent": "A-20", "child": "P-300", "qty": 2, "slot": "10", "eff_from": 1,
                       "properties": {"ref_designators": ["BR1", "BR2"], "torque_nm": 9.5}}),
        ("add_usage", {"parent": "A-20", "child": "P-301", "qty": 1, "slot": "20", "properties": {"torque_nm": 6.0}}),
        ("add_usage", {"parent": "A-20", "child": "S-30", "qty": 1, "slot": "30"}),
        ("add_usage", {"parent": "A-20", "child": "rel:F-8:engineering:A", "qty": 8, "slot": "40",
                       "properties": {"torque_nm": 9.5}}),
    ], "human:r.chen")
    f.show_parts(["P-300", "P-301", "C-243"])
    f.show_structure(k.view().find_by_pn("A-20"), "engineering", "EBOM (working) — BOM-line properties on each line:")
    blocked = f.step("Design: release the parts", "human:e.mueller", [
        ("release", {"definition": pn}) for pn in ("P-300", "P-301", "S-30", "C-243")], "human:r.chen")
    f.step("Design: add the missing drawing number", "human:e.mueller", [
        ("set_attributes", {"entity": "P-301", "assertions": {"drawing_no": "DRW-301"}})], "human:r.chen")
    f.step("Design: release the parts (retry)", "human:e.mueller", [
        ("release", {"definition": pn}) for pn in ("P-300", "P-301", "S-30", "C-243")], "human:r.chen")
    f.step("Design: release EBOM A-20 (pins every child release, sealed by a Merkle root)", "human:e.mueller",
           [("release", {"definition": "A-20"})], "human:r.chen")
    queue.pump()
    items1 = sorted(queue.items(state="open"), key=lambda i: i["team"])
    f.say(f"\n  work queue: {', '.join(i['team'] + ' → ' + i['task'] for i in items1)}")

    f.step("Plant A (human planner): derive MBOM@A from EBOM A-20/A with plant A rules", "human:j.ortiz",
           [("derive_mbom", {"root": "A-20", "plant": "A", "ebom_release": EBOM_A, "rules": RULES_A})], "human:m.ali")
    v = k.view()
    kit_lines = {v.props(u, record=False)["child"]: u for u in v.usages_of_parent(v.find_by_pn("A-20"), "manufacturing@A")}
    f.step("Plant A: MBOM-line properties (operations)", "human:j.ortiz", [
        ("set_attributes", {"entity": kit_lines[v.find_by_pn("KA-20-1")], "assertions": {"operation": "OP10 bracket pre-assembly"}}),
        ("set_attributes", {"entity": kit_lines[v.find_by_pn("KA-20-2")], "assertions": {"operation": "OP20 drive build"}})],
        "human:m.ali")
    tok_b = k.caps.mint("human:b.kumar", "human:b.kumar", AGENT_B, f"{ECN1.split(':')[0]}: plant B MBOM for A-20",
                        ["derive_mbom", "add_usage", "release"],
                        [{"kind": "view", "root": k.view().find_by_pn("A-20"), "view": "manufacturing@B"}])
    f.step("Plant B (AI agent under a capability): derive MBOM@B + a plant-only consumable line", AGENT_B, [
        ("derive_mbom", {"root": "A-20", "plant": "B", "ebom_release": EBOM_A, "rules": RULES_B}),
        ("add_usage", {"parent": "A-20", "child": "rel:C-243:engineering:A", "view": "manufacturing@B", "qty": 1,
                       "station": "B-1", "properties": {"operation": "OP05 apply threadlocker"}})],
        "human:b.weber", token=tok_b)
    rel_a = f.step("Plant A: release MBOM@A (accountable to EBOM A-20/A, ERP readiness)", "human:j.ortiz", [
        ("release", {"definition": "A-20", "view": "manufacturing@A", "accountable_to": EBOM_A})], "human:m.ali", erp=True)
    rel_b = f.step("Plant B: release MBOM@B (agent drafts, plant B authority approves)", AGENT_B, [
        ("release", {"definition": "A-20", "view": "manufacturing@B", "accountable_to": EBOM_A})], "human:b.weber",
        token=tok_b, erp=True)
    for item, rec in zip(sorted(items1, key=lambda i: i["team"]), (rel_a, rel_b)):
        queue.complete(item["id"], rec["principal"], change_set=rec["change_set"])
    f.show_structure(k.view().find_by_pn("A-20"), "manufacturing@A", "MBOM plant A — two kits:")
    f.show_structure(k.view().find_by_pn("A-20"), "manufacturing@B", "MBOM plant B — one kit, S-30 at a station, plant-only consumable:")

    f.say("\n" + "=" * 100)
    f.say(ECN2)
    f.step("Design: new bracket P-310, released", "human:e.mueller", [
        part("P-310", "Bracket, reinforced", 0.34, material="Al 6061-T6", finish="anodized", drawing_no="DRW-310",
             thickness_mm=6.0),
        ("release", {"definition": "P-310"})], "human:r.chen", purpose=ECN2)
    f.step("Design: supersede P-300 → P-310 in A-20 from unit 1001", "human:e.mueller", [
        ("supersede_part", {"old": "P-300", "new": "P-310", "parents": ["A-20"], "eff_from": 1001,
                            "interchangeability": "ONE_WAY"})], "human:r.chen", purpose=ECN2)
    f.step("Design: release EBOM A-20/B", "human:e.mueller", [("release", {"definition": "A-20"})], "human:r.chen",
           purpose=ECN2)
    queue.pump()
    items2 = sorted(queue.items(state="open"), key=lambda i: i["team"])
    f.say(f"\n  work queue: {', '.join(i['team'] + ' → ' + i['task'] for i in items2)}")
    rules_a2, rules_b2 = dict(RULES_A, **{"P-310": "KA-20-1"}), dict(RULES_B, **{"P-310": "KB-20-1"})
    f.step("Plant A: re-derive MBOM@A against A-20/B (desired state: unchanged lines stay, delta applied)", "human:j.ortiz",
           [("derive_mbom", {"root": "A-20", "plant": "A", "ebom_release": EBOM_B, "rules": rules_a2})],
           "human:m.ali", purpose=ECN2)
    tok_b2 = k.caps.mint("human:b.kumar", "human:b.kumar", AGENT_B, f"{ECN2.split(':')[0]}: re-derive plant B MBOM",
                         ["derive_mbom", "release"],
                         [{"kind": "view", "root": k.view().find_by_pn("A-20"), "view": "manufacturing@B"}])
    f.step("Plant B (agent): re-derive MBOM@B against A-20/B", AGENT_B,
           [("derive_mbom", {"root": "A-20", "plant": "B", "ebom_release": EBOM_B, "rules": rules_b2})],
           "human:b.weber", token=tok_b2, purpose=ECN2)
    rel_a2 = f.step("Plant A: release MBOM@A rev B", "human:j.ortiz", [
        ("release", {"definition": "A-20", "view": "manufacturing@A", "accountable_to": EBOM_B})], "human:m.ali",
        purpose=ECN2, erp=True)
    rel_b2 = f.step("Plant B: release MBOM@B rev B", AGENT_B, [
        ("release", {"definition": "A-20", "view": "manufacturing@B", "accountable_to": EBOM_B})], "human:b.weber",
        token=tok_b2, purpose=ECN2, erp=True)
    for item, rec in zip(sorted(items2, key=lambda i: i["team"]), (rel_a2, rel_b2)):
        queue.complete(item["id"], rec["principal"], change_set=rec["change_set"])
    f.show_structure(k.view().find_by_pn("A-20"), "manufacturing@B", "MBOM plant B after ECN-102 (effectivity on the bracket lines):")

    f.say("\n" + "=" * 100)
    f.say("RESULTS")
    builds = {}
    for plant in ("A", "B"):
        for unit in (1000, 1001):
            builds[(plant, unit)] = f.builds("human:r.chen", f"manufacturing@{plant}", unit)
            f.say(f"  plant {plant}, unit {unit}: builds {', '.join(builds[(plant, unit)])}")
    delivered = relay.run_once()
    erp_boms = sorted(t for t in k.external["ERP"].boms if t.startswith("A-20"))
    f.say(f"  ERP received: {', '.join(erp_boms)}")
    f.say(f"  outbox: {delivered['delivered']} events delivered after commit (changes, releases, work requests)")
    blame = k.blame(next(u for u in k.view().usages_of_parent(k.view().find_by_pn("KB-20-1"), "manufacturing@B")
                         if k.view().props(u, record=False)["child"].startswith("rel:P-310")), "qty")
    f.say(f"  blame, plant B line P-310 qty: chain {' → '.join(blame['chain'])}, approved by {', '.join(blame['approvers'])}")
    f.say("\n  Change notices:")
    by_ecn = {}
    for rec in f.steps:
        if rec["outcome"].get("status") == "Committed":
            by_ecn.setdefault(rec["purpose"].split(":")[0], []).append(rec)
    for ecn, recs in by_ecn.items():
        f.say(f"  {ecn}: {len(recs)} committed change sets — " + "; ".join(
            f"csn {r['outcome']['csn']} {r['principal'].split(':')[1]}" for r in recs))
    verify = k.verify_history()
    f.say(f"  history verifies: {verify['ok']} ({verify['commits']} commits)")
    return {"steps": f.steps, "blocked": blocked, "builds": builds, "erp_boms": erp_boms, "verify": verify,
            "tokens": {"plant_b": tok_b, "plant_b_ecn2": tok_b2}, "blame": blame,
            "work_items": queue.items(), "by_ecn": {e: [r["change_set"] for r in rs] for e, rs in by_ecn.items()}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.path.join(HERE, "two_plants.db"))
    a = ap.parse_args()
    for suffix in ("", "-wal", "-shm"):
        if os.path.exists(a.db + suffix):
            os.remove(a.db + suffix)
    k = Kernel(a.db)
    seed(k)
    k.external["ERP"] = SimulatedERP(k.now)
    run(k)
    k.close()


if __name__ == "__main__":
    main()
