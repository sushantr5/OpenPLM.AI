# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Run an agent on a work item without the workbench, printing its activity stream.

  python -m agenthost work  --as human:b.kumar                       # open work items for a person's teams
  python -m agenthost run   --as human:b.kumar --work work:… --agent agent:mbom-planner#44 [--planner claude]
                            [--sign-as human:b.weber]                # stand in for the signer (demonstration only)

The record defaults to the workbench's demonstration record (data/workbench.db); build it with
`python -m workbench demo`. --sign-as signs as that person from this console: it shows the whole loop end to end, but
it is the operator standing in for a person, and it says so.
"""
import argparse
import os
import sys
import threading

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INTENTS = ["derive_mbom", "release", "add_usage", "allocate"]


def show(e):
    kind = e["kind"]
    if kind == "brief":
        return f"BRIEF    {e['brief']['task']} (capability {e['brief']['capability']['id']})"
    if kind == "thought":
        return f"AGENT    {e['text']}"
    if kind == "action":
        return f"  {'ok ' if e['ok'] else 'NO '} {e['tool']}: {e['summary']}"
    if kind == "boundary":
        return f"BOUNDARY {e['tool']} refused: {e['text']}"
    if kind == "handback":
        return f"HANDBACK [{e['outcome']}] {e['summary']}"
    if kind == "verified":
        return "\n".join(f"CHECK    {'✓' if c['ok'] else '✗'} {c['claim']} ({c['actual']})" for c in e["checks"])
    if kind in ("system", "human", "error"):
        return f"{kind.upper():8} {e.get('text', '')}"
    return f"{kind}: {e}"


def main(argv=None):
    sys.path.insert(0, HERE)
    if hasattr(sys.stdout, "reconfigure"):          # ✓/✗ on a legacy Windows console
        sys.stdout.reconfigure(errors="replace")
    from workbench import engine
    ap = argparse.ArgumentParser(prog="python -m agenthost")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("work", "run"):
        p = sub.add_parser(name)
        p.add_argument("--db", default=os.path.join(HERE, "data", "workbench.db"))
        p.add_argument("--engine", default=None)
        p.add_argument("--as", dest="person", required=True)
        if name == "run":
            p.add_argument("--work", required=True)
            p.add_argument("--agent", required=True)
            p.add_argument("--planner", default="builtin", choices=["builtin", "claude-code", "claude"])
            p.add_argument("--intents", default=",".join(INTENTS))
            p.add_argument("--sign-as", default=None)
    a = ap.parse_args(argv)
    engine.load(a.engine)
    from sor.changes import ChangeDriver
    from sor.integration import SimulatedERP
    from sor.kernel import Kernel
    from sor import workspace as W
    from .runtime import Host, TERMINAL
    k = Kernel(a.db)
    k.external.setdefault("ERP", SimulatedERP(k.now))
    if a.cmd == "work":
        for w in W.my_work(k, a.person):
            print(f"{w['id']}  {w['state']:8} {w['team']:22} {w['task']}")
        return 0
    lock, driver = threading.RLock(), ChangeDriver(k)
    seen = [0]
    host = Host(k, lock, on_write=lambda: driver.on_events())
    run = host.delegate(a.person, a.work, a.agent, a.intents.split(","), planner=a.planner)

    def drain():
        for e in run.events[seen[0]:]:
            print(show(e))
        seen[0] = len(run.events)

    while True:
        if run.thread:
            run.thread.join()
        drain()
        if run.state == "waiting_review" and a.sign_as:
            print(f"OPERATOR signing as {a.sign_as} (standing in for that person; demonstration only)")
            with lock:
                k.approve(run.waiting_on, a.sign_as)
            host.tick()
            continue
        if run.state in TERMINAL or run.state == "waiting_review":
            break
    if run.state == "waiting_review":
        print(f"\nThe run is parked until someone with the right qualification signs {run.waiting_on} in the workbench.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
