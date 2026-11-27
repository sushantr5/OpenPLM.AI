# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Configurations over time on the seed actuator A-10 (doc: docs/14_CONFIGURATIONS_OVER_TIME.md).

2027-01-15  seed: A-10 released (H-100, S-3, P-100 x2, F-8 x12, ITAR sensor S-7)
2027-04-01  ECN-201: new bracket P-200; supersede P-100 → P-200 for builds from 2027-07-01 (date effectivity)
2027-09-10  ECN-202: S-3 quantity 1 → 2; sensor S-7 removed
2028-01-15  "today": look back at last year, by record time (as_of) and by build date (date), and compare.

Usage (from prototype/):  python demo/time_travel.py [--db demo/time_travel.db]
"""
import argparse
import datetime
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from sor import compare as CMP  # noqa: E402
from sor.kernel import Kernel  # noqa: E402
from sor.seed import seed  # noqa: E402

DA2 = "human:d.lang"
US, NON_US = "human:r.chen", "human:e.mueller"


class Clock:
    def __init__(self, day):
        self.set(day)

    def set(self, day):
        d = datetime.date.fromisoformat(day)
        self.t = datetime.datetime(d.year, d.month, d.day, 9, 0, tzinfo=datetime.timezone.utc).timestamp()

    def __call__(self):
        return self.t


def commit(k, author, approver, purpose, intents):
    cs = k.open_change_set(author, purpose)
    for name, params in intents:
        k.apply_intent(cs, author, name, params)
    dr = k.dry_run(cs, author)
    assert dr["state"] == "Proposed", dr["findings"]
    k.submit(cs, author)
    k.approve(cs, approver)
    out = k.commit(cs, author)
    assert out["status"] == "Committed", out
    return out["csn"]


def line(k, parent, child):
    v = k.view()
    return next(u for u in v.usages_of_parent(v.find_by_pn(parent), "engineering")
                if v.props(u, record=False)["child"] == v.find_by_pn(child))


def show(res, out):
    def walk(n, depth):
        for c in n["children"]:
            pin = f"  (pinned {c['pinned']})" if c.get("pinned") else ""
            out(f"{'    ' * depth}  {c['qty']:>3} x {c['part_number']:<6} {c.get('name', '')}{pin}")
            walk(c, depth + 1)
    out(f"  A-10 {res['tree'].get('name')}   [record as of commit {res['csn']}]")
    walk(res["tree"], 0)


def show_diff(d, out):
    out(f"  left  {json.dumps(d['left'])}")
    out(f"  right {json.dumps(d['right'])}")
    for a in d["added"]:
        out(f"  + {a['key']:<14} qty {a['qty']}")
    for r in d["removed"]:
        out(f"  - {r['key']:<14} qty {r['qty']}")
    for c in d["changed"]:
        out(f"  ~ {c['key']:<14} {json.dumps(c['changes'])}")
    out(f"  = {d['unchanged']} unchanged    compare_hash {d['compare_hash'][:16]}...")


def run(db, out=print):
    clock = Clock("2027-01-15")
    k = Kernel(db, now=clock)
    seed(k)

    def extra(d):
        d.add_principal(DA2, "human", org="org:acme", us_person=True)
        d.assign_role(DA2, "DesignAuthority@X")
    k.update_directory(extra)

    clock.set("2027-04-01")
    commit(k, NON_US, US, "ECN-201: new bracket P-200", [("create_part", {
        "type": "MechanicalPart", "part_number": "P-200", "program": "program:X",
        "assertions": {"name": "Bracket, reinforced", "material": "Al 7075-T6", "mass": {"value": 0.42, "unit": "kg"},
                       "thickness_mm": 6.0, "hole_pattern": "2xM6@40"}})])
    commit(k, US, DA2, "ECN-201: P-200 replaces P-100 for builds from 2027-07-01", [("supersede_part", {
        "old": "P-100", "new": "P-200", "interchangeability": "ONE_WAY", "parents": ["A-10"],
        "eff_date_from": "2027-07-01"})])
    clock.set("2027-09-10")
    commit(k, US, DA2, "ECN-202: double S-3, drop sensor S-7", [
        ("set_attributes", {"entity": line(k, "A-10", "S-3"), "assertions": {"qty": 2}}),
        ("remove_usage", {"usage": line(k, "A-10", "S-7")})])
    clock.set("2028-01-15")

    out("1. The structure as recorded on 2027-03-31 (as_of = record time)")
    show(k.resolve(US, "A-10", as_of="2027-03-31"), out)
    out("")
    out("2. Today's record, filtered by build date (date = date effectivity)")
    for day in ("2027-06-30", "2027-07-01"):
        out(f"   builds on {day}:")
        show(k.resolve(US, "A-10", date=day), out)
    out("")
    out("3. Both axes: as known on 2027-05-01, what applied to builds on 2027-08-01?")
    show(k.resolve(US, "A-10", as_of="2027-05-01", date="2027-08-01"), out)
    out("")
    last_year = {"as_of": "2027-01-31", "date": "2027-01-31"}
    today = {"date": "2028-01-15"}
    out("4. Compare: the build configuration a year ago vs today (US engineer)")
    show_diff(CMP.compare_structures(k, US, "A-10", last_year, today), out)
    out("")
    out("5. The same compare for a non-US engineer (ITAR sensor S-7 never appears)")
    show_diff(CMP.compare_structures(k, NON_US, "A-10", last_year, today), out)
    out("")
    out("6. Rolled-up quantities per part (mode = totals)")
    show_diff(CMP.compare_structures(k, US, "A-10", last_year, today, mode="totals"), out)
    k.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.path.join(HERE, "time_travel.db"))
    a = ap.parse_args()
    if os.path.exists(a.db):
        os.remove(a.db)
    run(a.db)
