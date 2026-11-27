# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Agent-facing MCP-style surface over JSON-RPC stdio, exercised as a separate process."""
import json
import os
import subprocess
import sys
import unittest

from helpers import EBOM_A, PLANNER, PLANT_RULES, SoRTestCase

PROTO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestMcpSurface(SoRTestCase):
    def rpc(self, token, messages):
        self.k.db.checkpoint()
        cmd = [sys.executable, "-m", "sor.mcp_server", "--db", self.db, "--agent", PLANNER, "--token", token]
        proc = subprocess.run(cmd, input="\n".join(json.dumps(m) for m in messages) + "\n", capture_output=True,
                              text=True, cwd=PROTO, encoding="utf-8", timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return {r["id"]: r for r in (json.loads(x) for x in proc.stdout.splitlines() if x.strip())}

    def call(self, i, name, args):
        return {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": args}}

    def test_protocol_and_agent_flow(self):
        tok = self.planner_token()
        out = self.rpc(tok, [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            self.call(3, "whoami", {}),
            self.call(4, "open_change_set", {"purpose": "align Plant A MBOM", "idempotency_key": "k1"}),
            {"jsonrpc": "2.0", "id": 5, "method": "no/such"},
        ])
        self.assertEqual(out[1]["result"]["serverInfo"]["name"], "agent-native-plm-sor")
        names = {t["name"] for t in out[2]["result"]["tools"]}
        self.assertTrue({"apply_intent", "dry_run", "commit_change_set", "evaluate_action"} <= names)
        self.assertEqual(out[3]["result"]["structuredContent"]["sponsor"], "human:j.ortiz")
        cs = out[4]["result"]["structuredContent"]["change_set"]
        self.assertEqual(out[5]["error"]["code"], -32601)
        out = self.rpc(tok, [
            self.call(6, "apply_intent", {"change_set": cs, "intent": "derive_mbom",
                                          "params": {"root": "A-10", "plant": "A", "ebom_release": EBOM_A,
                                                     "rules": PLANT_RULES}}),
            self.call(7, "dry_run", {"change_set": cs}),
            self.call(8, "submit_for_review", {"change_set": cs}),
            self.call(9, "commit_change_set", {"change_set": cs}),
            self.call(10, "apply_intent", {"change_set": cs, "intent": "set_attributes",
                                           "params": {"entity": "H-100", "assertions": {"thickness_mm": 1.0}}}),
        ])
        self.assertFalse(out[6]["result"]["isError"])
        dry = out[7]["result"]["structuredContent"]
        self.assertEqual(dry["risk_tier"], "T1")            # working-state MBOM change: plant authority approval
        self.assertEqual(dry["obligations"][0]["qualification"], ["manufacturing_authority", "plant:A"])
        self.assertEqual(out[9]["result"]["structuredContent"]["status"], "Rejected")   # approval missing
        self.assertTrue(out[9]["result"]["isError"])
        self.assertTrue(out[10]["result"]["isError"])                                   # outside capability
        self.k.approve(cs, "human:m.ali")
        out = self.rpc(tok, [self.call(11, "commit_change_set", {"change_set": cs})])
        self.assertEqual(out[11]["result"]["structuredContent"]["status"], "Committed")


if __name__ == "__main__":
    unittest.main()
