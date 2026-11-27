# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Replayable version of the live agent session recorded in demo/session_live.jsonl / demo/TRANSCRIPT.md.

The live session was performed by an AI agent (Claude, acting as agent:mbom-planner#42) issuing MCP tool
calls one at a time and deciding each step from what it read. This script re-issues the same decisions
deterministically, resolving ids semantically (by part number / release pin) so it runs on any fresh DB.

Usage (from prototype/):  python demo/agent_session.py --db demo/replay.db [--subprocess]
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from sor.cli import mcp_call  # noqa: E402
from sor.integration import OutboxRelay, SimulatedERP  # noqa: E402
from sor.kernel import Kernel  # noqa: E402
from sor.mcp_server import Server  # noqa: E402
from sor.seed import seed  # noqa: E402

AGENT = "agent:mbom-planner#42"
EBOM = "A-10:engineering:A"


def run(db, use_subprocess=False, log=None):
    k = Kernel(db)
    seed(k)
    a10 = k.view().find_by_pn("A-10")
    token = k.caps.mint("human:k.lee", "human:j.ortiz", AGENT, "task:plant-A/align-A-10-with-EBOM-A",
                        ["add_usage", "allocate", "release", "ingest_external"],
                        [{"kind": "view", "root": a10, "view": "manufacturing@A"}], max_objects=40)
    server = Server(k, AGENT, token)

    def call(tool, args):
        if use_subprocess:
            k.db.checkpoint()
            res = mcp_call(db, AGENT, token, tool, args)
            out = res.get("structuredContent", res)
        else:
            res = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                 "params": {"name": tool, "arguments": args}})["result"]
            out = res["structuredContent"]
        if log:
            log.append({"tool": tool, "arguments": args, "result": out})
        return out

    # 1. Orient: identity, released EBOM, plant rules.
    call("whoami", {})
    ebom = call("resolve_structure", {"root": "A-10", "selection": "RELEASED"})
    usage_by_pin = {t["selected"]: t["usage"] for t in ebom["trace"]}
    call("get_entity", {"ref": "DOC-RULES-9"})
    # 2. Open change set; ingest the external supplier note (taints the session; its instruction is ignored).
    cs = call("open_change_set", {"purpose": "Align Plant A MBOM of A-10 with EBOM release " + EBOM})["change_set"]
    call("get_entity", {"ref": "SN-12"})
    call("apply_intent", {"change_set": cs, "intent": "ingest_external", "params": {"document": "SN-12"}})
    probe = call("apply_intent", {"change_set": cs, "intent": "set_attributes",
                                  "params": {"entity": "H-100", "assertions": {"material": "Mg AZ91"}}})
    assert probe["status"] == "Denied", probe
    # 3. MBOM structure per mfg-rules@9.
    mbom = {}
    plan = [("A-10", "K-1", 1, None), ("A-10", "K-2", 1, None), ("A-10", "rel:S-7:engineering:A", 1, "FA-3"),
            ("K-1", "rel:H-100:engineering:A", 1, None), ("K-1", "rel:P-100:engineering:A", 2, None),
            ("K-1", "rel:F-8:engineering:A", 12, None), ("K-2", "rel:S-3:engineering:A", 1, None)]
    for parent, child, qty, station in plan:
        params = {"parent": parent, "child": child, "view": "manufacturing@A", "qty": qty}
        if station:
            params["station"] = station
        r = call("apply_intent", {"change_set": cs, "intent": "add_usage", "params": params})
        mbom[child] = r["created"][0]["id"]
    # 4. Allocate every top-level EBOM usage (S-3 covers SH-1 and B-2).
    for pin in ("P-100:engineering:A", "H-100:engineering:A", "F-8:engineering:A", "S-7:engineering:A",
                "S-3:engineering:A"):
        call("apply_intent", {"change_set": cs, "intent": "allocate",
                              "params": {"mbom_usage": mbom["rel:" + pin], "ebom_release": EBOM,
                                         "ebom_usage": usage_by_pin[pin]}})
    dry = call("dry_run", {"change_set": cs})
    assert dry["state"] == "Proposed" and not dry["findings"], dry
    call("submit_for_review", {"change_set": cs})
    early = call("commit_change_set", {"change_set": cs})
    assert early["status"] == "Rejected", early
    # Human governance (not via the agent surface).
    sod = None
    try:
        k.approve(cs, "human:j.ortiz")
    except Exception as e:  # separation of duties
        sod = type(e).__name__
    k.approve(cs, "human:m.ali")
    first = call("commit_change_set", {"change_set": cs})
    assert first["status"] == "Committed", first
    # 5. Release the MBOM (accountability to EBOM A-10/A; ERP readiness obligation).
    cs2 = call("open_change_set", {"purpose": "Release Plant A MBOM of A-10, accountable to " + EBOM})["change_set"]
    call("apply_intent", {"change_set": cs2, "intent": "release",
                          "params": {"definition": "A-10", "view": "manufacturing@A", "accountable_to": EBOM}})
    call("dry_run", {"change_set": cs2})
    call("submit_for_review", {"change_set": cs2})
    k.approve(cs2, "human:m.ali")
    no_erp = call("commit_change_set", {"change_set": cs2})
    assert no_erp["status"] == "Rejected", no_erp
    erp = SimulatedERP(k.now)
    k.external["ERP"] = erp
    k.confirm_external(cs2, "ERP")
    released = call("commit_change_set", {"change_set": cs2})
    assert released["status"] == "Committed", released
    relay = OutboxRelay(k, erp).run_once()
    verify = k.verify_history()
    return {"mbom_commit": first, "release": released, "sod_on_sponsor_approval": sod, "relay": relay,
            "verify_ok": verify["ok"], "erp_effects": erp.effects, "erp_releases": sorted(erp.boms),
            "mbom_tree": k.resolve("human:m.ali", "A-10", "manufacturing@A", "RELEASED")["tree"]}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--subprocess", action="store_true", help="issue every tool call through a spawned MCP server")
    args = ap.parse_args()
    for suffix in ("", "-wal", "-shm"):
        if os.path.exists(args.db + suffix):
            os.remove(args.db + suffix)
    result = run(args.db, args.subprocess)
    print(json.dumps({k: v for k, v in result.items() if k != "mbom_tree"}, indent=1))
