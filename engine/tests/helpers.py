# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
import os
import secrets
import shutil
import sys
import tempfile
import unittest
from urllib.parse import quote

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sor.integration import OutboxRelay, SimulatedERP  # noqa: E402
from sor.kernel import Kernel  # noqa: E402
from sor.seed import seed  # noqa: E402

DESIGN = "agent:design-asst#1"
PLANNER = "agent:mbom-planner#42"
SUBPLANNER = "agent:mbom-subplanner#43"
QUALITY = "agent:quality#5"
SUPPLIER = "agent:supplier-bot#9"
EXT = "agent:ext-design#2"
EBOM_A = "A-10:engineering:A"
PLANT_RULES = {"H-100": "K-1", "P-100": "K-1", "F-8": "K-1", "S-3": "K-2", "S-7": "@station:FA-3"}


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class SoRTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.pg_schema = None
        base = os.environ.get("SOR_TEST_PG")          # e.g. postgresql://sor:pw@localhost:55432/sor_test
        if base:
            import psycopg
            self.pg_schema = "t_" + secrets.token_hex(6)
            with psycopg.connect(base, autocommit=True) as c:
                c.execute(f"CREATE SCHEMA {self.pg_schema}")
            sep = "&" if "?" in base else "?"
            self.db = f"{base}{sep}options={quote('-c search_path=' + self.pg_schema)}"
        else:
            self.db = os.path.join(self.tmp, "sor.db")
        self.clock = Clock()
        self.k = Kernel(self.db, now=self.clock)
        seed(self.k)
        self.erp = SimulatedERP(self.clock)
        self.k.external["ERP"] = self.erp
        self.relay = OutboxRelay(self.k, self.erp)

    def tearDown(self):
        self.k.close()
        if self.pg_schema:
            import psycopg
            with psycopg.connect(os.environ["SOR_TEST_PG"], autocommit=True) as c:
                c.execute(f"DROP SCHEMA {self.pg_schema} CASCADE")
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ------------------------------------------------------------------ helpers
    def eid(self, pn):
        return self.k.view().find_by_pn(pn)

    def design_token(self, intents=None, agent=DESIGN, **kw):
        intents = intents or ["create_part", "set_attributes", "add_usage", "supersede_part",
                              "add_relationship", "release", "ingest_external", "revert", "change_effectivity"]
        return self.k.caps.mint("human:e.mueller", "human:e.mueller", agent, "task:x/design", intents,
                                [{"kind": "program", "program": "program:X"}], **kw)

    def planner_token(self, intents=("derive_mbom", "allocate", "add_usage", "release", "ingest_external"), **kw):
        return self.k.caps.mint("human:k.lee", "human:j.ortiz", PLANNER, "task:plant-A/align-A-10", list(intents),
                                [{"kind": "view", "root": self.eid("A-10"), "view": "manufacturing@A"}], **kw)

    def quality_token(self):
        return self.k.caps.mint("human:q.nguyen", "human:q.nguyen", QUALITY, "task:x/inspection",
                                ["add_characteristic"], [{"kind": "program", "program": "program:X"}])

    def draft(self, principal, intents, token=None, purpose="test"):
        cs = self.k.open_change_set(principal, purpose, capability=token)
        for name, params in intents:
            self.k.apply_intent(cs, principal, name, params)
        return cs

    def propose(self, principal, cs):
        dr = self.k.dry_run(cs, principal)
        self.assertEqual(dr["state"], "Proposed", dr["findings"] or dr["authorization"])
        self.k.submit(cs, principal)
        return dr

    def full(self, principal, intents, approver, token=None):
        """Draft → dry-run → submit → approve → commit; returns the commit outcome."""
        cs = self.draft(principal, intents, token)
        self.propose(principal, cs)
        if approver:
            self.k.approve(cs, approver)
        return cs, self.k.commit(cs, principal)

    def create_p200(self):
        cs, out = self.full("human:e.mueller", [("create_part", {
            "type": "MechanicalPart", "part_number": "P-200", "program": "program:X",
            "assertions": {"name": "Bracket, reinforced", "material": "Al 7075-T6",
                           "mass": {"value": 0.42, "unit": "kg"}, "thickness_mm": 6.0, "hole_pattern": "2xM6@40"}})],
            "human:r.chen")
        self.assertEqual(out["status"], "Committed", out)
        return out

    def do_mbom(self, confirm_erp=True):
        tok = self.planner_token()
        cs, out = self.full(PLANNER, [("derive_mbom", {"root": "A-10", "plant": "A", "ebom_release": EBOM_A,
                                                        "rules": PLANT_RULES})], "human:m.ali", tok)
        self.assertEqual(out["status"], "Committed", out)
        cs = self.draft(PLANNER, [("release", {"definition": "A-10", "view": "manufacturing@A",
                                               "accountable_to": EBOM_A})], tok)
        self.propose(PLANNER, cs)
        self.k.approve(cs, "human:m.ali")
        if confirm_erp:
            self.k.confirm_external(cs, "ERP")
        return cs, self.k.commit(cs, PLANNER)
