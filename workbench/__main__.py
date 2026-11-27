# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Command line: build a demonstration record, or serve the workbench.

  python -m workbench demo  [--db data/workbench.db] [--engine PATH]
  python -m workbench serve [--db data/workbench.db] [--engine PATH] [--port 8765] [--host 127.0.0.1]
                            [--agent-pace 0.8]

Agent runs are kept as JSON lines in agent_runs/ next to the record.
"""
import argparse
import os
import sys

from . import engine

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DB = os.path.join(HERE, "data", "workbench.db")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m workbench")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("demo", "serve"):
        p = sub.add_parser(name)
        p.add_argument("--db", default=DEFAULT_DB, help="SQLite file or postgresql:// URL")
        p.add_argument("--engine", default=None, help="the engine's prototype/ folder (or set SOR_ENGINE)")
        p.add_argument("--scenario", default="full", choices=["full", "onboarding"],
                       help="onboarding: plant B's agent and signer are left for an admin to configure")
        if name == "serve":
            p.add_argument("--host", default="127.0.0.1")
            p.add_argument("--port", type=int, default=8765)
            p.add_argument("--driver-interval", type=float, default=20.0,
                           help="seconds between runs of the change driver and work queue")
            p.add_argument("--agent-pace", type=float, default=0.8,
                           help="seconds an agent waits before each tool call, so people can watch it work")
            p.add_argument("--verbose", action="store_true")
    a = ap.parse_args(argv)
    root = engine.load(a.engine)
    runs = os.path.join(HERE, "data", "agent_runs") if a.db.startswith("postgres") else \
        os.path.join(os.path.dirname(os.path.abspath(a.db)), "agent_runs")
    if a.cmd == "demo" or (a.cmd == "serve" and not a.db.startswith("postgres") and not os.path.exists(a.db)):
        os.makedirs(os.path.dirname(os.path.abspath(a.db)), exist_ok=True)
        from .demo import build
        print(f"building the demonstration record in {a.db} (engine: {root}) ...")
        build(a.db, root, a.scenario)
        if os.path.isdir(runs):                       # runs of an earlier record would point at nothing
            import shutil
            shutil.rmtree(runs)
        if a.cmd == "demo":
            return 0
    from sor.kernel import Kernel
    from .api import App
    from .server import serve
    kernel = Kernel(a.db)
    app = App(kernel, driver_interval=a.driver_interval, verbose=a.verbose, agent_store=runs,
              agent_pace=a.agent_pace)
    httpd = serve(app, a.host, a.port)
    app.start_timer()
    print(f"OpenPLM.AI on http://{a.host}:{a.port}  (engine: {root}; record: {a.db})")
    print("Development sign-in only: anyone who can reach this port can act as any person. Keep it on localhost.")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        app.stop()
        httpd.server_close()
        kernel.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
