# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Command-line harness for the prototype: seed, mint capabilities, call MCP tools, approve, relay, verify.

Examples (from the prototype/ directory):
  python -m sor.cli init --db demo/demo.db
  python -m sor.cli mint --db demo/demo.db --requester human:k.lee --sponsor human:j.ortiz \
      --agent agent:mbom-planner#42 --purpose "task:plant-A/align-A-10" \
      --intents add_usage,allocate,release,ingest_external \
      --scope '[{"kind":"view","root":"<A-10 id>","view":"manufacturing@A"}]' --out demo/cap.token
  python -m sor.cli call --db demo/demo.db --agent agent:mbom-planner#42 --token-file demo/cap.token \
      resolve_structure '{"root":"A-10","selection":"RELEASED"}'
  python -m sor.cli approve --db demo/demo.db --as human:m.ali --cs cs:...
"""
import argparse
import json
import os
import subprocess
import sys

from .errors import SoRError
from .integration import OutboxRelay, SimulatedERP
from .kernel import Kernel
from .seed import seed


def _erp(db, k):
    erp = SimulatedERP(k.now)
    path = db + ".erp.json"
    if os.path.exists(path):
        state = json.load(open(path, encoding="utf-8"))
        erp.available, erp.received, erp.boms, erp.effects = (state["available"], state["received"],
                                                               state["boms"], state["effects"])
    return erp, path


def _save_erp(erp, path):
    json.dump({"available": erp.available, "received": erp.received, "boms": erp.boms, "effects": erp.effects},
              open(path, "w", encoding="utf-8"), indent=1)


def _log(path, entry):
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, default=str) + "\n")


def mcp_call(db, agent, token, tool, arguments):
    """Spawn the MCP server, perform initialize + tools/call over JSON-RPC stdio, return the result."""
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "sor-cli", "version": "0.1"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": tool, "arguments": arguments}},
    ]
    cmd = [sys.executable, "-m", "sor.mcp_server", "--db", db, "--agent", agent]
    if token:
        cmd += ["--token", token]
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    proc = subprocess.run(cmd, input="\n".join(json.dumps(m) for m in msgs) + "\n", capture_output=True,
                          text=True, cwd=here, encoding="utf-8")
    lines = [json.loads(x) for x in proc.stdout.splitlines() if x.strip()]
    resp = next(x for x in lines if x.get("id") == 2)
    return resp.get("result") or resp


def main(argv=None):
    ap = argparse.ArgumentParser(prog="sor")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init"); p.add_argument("--db", required=True)
    p = sub.add_parser("mint")
    for a in ("--db", "--requester", "--sponsor", "--agent", "--purpose", "--intents", "--scope"):
        p.add_argument(a, required=True)
    p.add_argument("--max-objects", type=int, default=1000)
    p.add_argument("--depth", type=int, default=0)
    p.add_argument("--out")
    p = sub.add_parser("call")
    p.add_argument("--db", required=True); p.add_argument("--agent", required=True)
    p.add_argument("--token-file"); p.add_argument("--log")
    p.add_argument("tool"); p.add_argument("arguments", nargs="?", default="{}")
    p = sub.add_parser("approve")
    p.add_argument("--db", required=True); p.add_argument("--as", dest="who", required=True)
    p.add_argument("--cs", required=True); p.add_argument("--meaning", default="approval"); p.add_argument("--log")
    p = sub.add_parser("confirm-erp"); p.add_argument("--db", required=True); p.add_argument("--cs", required=True)
    p.add_argument("--log")
    p = sub.add_parser("relay"); p.add_argument("--db", required=True); p.add_argument("--log")
    p = sub.add_parser("verify"); p.add_argument("--db", required=True); p.add_argument("--log")
    p = sub.add_parser("show")
    p.add_argument("--db", required=True); p.add_argument("--as", dest="who", required=True)
    p.add_argument("--root", required=True); p.add_argument("--view", default="engineering")
    p.add_argument("--selection", default="WORKING")
    p = sub.add_parser("id"); p.add_argument("--db", required=True); p.add_argument("pn")
    a = ap.parse_args(argv)

    k = Kernel(a.db)
    if a.cmd == "init":
        print(json.dumps(seed(k)))
    elif a.cmd == "mint":
        token = k.caps.mint(a.requester, a.sponsor, a.agent, a.purpose, a.intents.split(","),
                            json.loads(a.scope), max_objects=a.max_objects, delegation_depth=a.depth)
        if a.out:
            open(a.out, "w").write(token)
        print(token)
    elif a.cmd == "call":
        token = open(a.token_file).read().strip() if a.token_file else None
        args = json.loads(a.arguments)
        result = mcp_call(a.db, a.agent, token, a.tool, args)
        if a.log:
            with open(a.log, "a", encoding="utf-8") as f:
                f.write(json.dumps({"tool": a.tool, "arguments": args, "result": result.get("structuredContent", result),
                                    "isError": result.get("isError")}, default=str) + "\n")
        print(json.dumps(result.get("structuredContent", result), indent=1, default=str))
    elif a.cmd == "approve":
        try:
            out = k.approve(a.cs, a.who, a.meaning)
        except SoRError as e:
            out = e.to_dict()
        _log(a.log, {"human": a.who, "action": "approve", "change_set": a.cs, "result": out})
        print(json.dumps(out, indent=1))
    elif a.cmd == "confirm-erp":
        erp, path = _erp(a.db, k)
        k.external["ERP"] = erp
        out = k.confirm_external(a.cs, "ERP")
        _log(a.log, {"system": "ERP adapter", "action": "confirm_external", "change_set": a.cs, "result": out})
        print(json.dumps(out, indent=1))
        _save_erp(erp, path)
    elif a.cmd == "relay":
        erp, path = _erp(a.db, k)
        out = OutboxRelay(k, erp).run_once()
        _log(a.log, {"system": "outbox relay", "action": "run_once", "result": out, "erp_effects": erp.effects})
        print(json.dumps(out))
        _save_erp(erp, path)
    elif a.cmd == "verify":
        out = k.verify_history()
        _log(a.log, {"system": "auditor", "action": "verify_history", "result": out})
        print(json.dumps(out, indent=1))
    elif a.cmd == "show":
        print(json.dumps(k.resolve(a.who, a.root, a.view, a.selection)["tree"], indent=1))
    elif a.cmd == "id":
        print(k.view().find_by_pn(a.pn))


if __name__ == "__main__":
    main()
