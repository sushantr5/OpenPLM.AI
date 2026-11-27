# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Diagnostic: which relations does one commit transaction predicate-lock (SIRead) under SSI?

Usage: python bench/diag_siread.py [W1|W2|W4] [ballast_rows]
"""
import sys

import common
import e2_contention as E
from sor.kernel import Kernel


def main():
    workload = sys.argv[1] if len(sys.argv) > 1 else "W1"
    ballast = int(sys.argv[2]) if len(sys.argv) > 2 else 0
    target, mode, per_agent = E.setup_run("S2", workload, 2, 4, ballast=ballast)
    k = Kernel(target, pg_mode="pg-parallel")
    cs, agent = per_agent[0][0]
    pid = k.db.conn.info.backend_pid
    k.db.begin_write(k)
    out = k._commit_tx(cs, agent)
    rows = k.db.side().execute(
        "select l.locktype, coalesce(c.relname, l.relation::text) rel, count(*) "
        "from pg_locks l left join pg_class c on c.oid = l.relation "
        "where l.pid = %s and l.mode = 'SIReadLock' group by 1,2 order by 2,1", (pid,)).fetchall()
    print(f"workload={workload} ballast={ballast} outcome={out['status']}")
    for r in rows:
        print("  ", r)
    k.db.rollback()
    k.close()
    common.drop_target(target)


if __name__ == "__main__":
    main()
