# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Experiment E1: BOM resolution, where-used and cycle-check cost (hypothesis H2, 02c §2).

Strategies
  A  kernel      the prototype resolver (Kernel.resolve, WORKING): per-node queries over the assertion store
  B  recursive   set-based WITH RECURSIVE over a typed usage index (usage_idx), csn + unit-effectivity filters
  C  closure     precomputed released closure (rclosure): explosion = one index range scan
  D  where_used  reverse WITH RECURSIVE from a shared standard part
  E  cycle       add_usage(P, C) cycle check: recursive descendant search vs released-closure probe (05 §5.3)

Synthetic structure: a tree of assemblies (depth, fan-out); leaves are 70 % unique parts and 30 % drawn
from a shared pool of standard parts; 10 % of positions carry split unit effectivity (two alternatives,
units [1, 499] and [500, ∞)). Exploded lines = stored usages (no assembly reuse).

Usage (from prototype/):  python bench/e1_bom.py --sizes tiny,small,medium,large --backends postgres,sqlite
"""
import argparse
import json
import os
import random
import statistics
import time

import common

SIZES = {"tiny": (4, 6), "small": (5, 7), "medium": (6, 8), "large": (8, 6)}   # (depth, fan-out)
UNIT = 750           # configuration context: unit effectivity for explosions
CSN = 10             # snapshot csn (all synthetic rows are visible from csn 1)


# ------------------------------------------------------------------------------------------- data
def generate(depth, fanout, seed=7, std_pool=5000):
    rng = random.Random(seed)
    usages = []          # (id, parent, child, qty, eff_from, eff_to)
    n_def = [1]          # definition counter; definition 0 is the root
    std = [f"S{i}" for i in range(std_pool)]
    uid = [0]

    def new_def():
        n_def[0] += 1
        return f"D{n_def[0]}"

    def add(parent, child, qty, ef=None, et=None):
        uid[0] += 1
        usages.append((f"U{uid[0]}", parent, child, qty, ef, et))

    frontier = ["D1"]
    for level in range(1, depth + 1):
        nxt = []
        for parent in frontier:
            for _ in range(fanout):
                if level == depth:
                    child = rng.choice(std) if rng.random() < 0.3 else new_def()
                else:
                    child = new_def()
                    nxt.append(child)
                qty = rng.choice((1, 1, 1, 2, 4))
                if rng.random() < 0.1 and level == depth:
                    alt = rng.choice(std)
                    add(parent, child, qty, 1, 499)
                    add(parent, alt, qty, 500, None)
                else:
                    add(parent, child, qty)
        frontier = nxt
    # a mid-level subassembly (first child of root) is the cycle-check worst case; a std part for where-used
    big_sub = usages[0][2]
    return {"root": "D1", "usages": usages, "big_sub": big_sub, "std_part": std[0],
            "definitions": n_def[0], "depth": depth, "fanout": fanout}


# ------------------------------------------------------------------------------------------- db helpers
class DB:
    def __init__(self, backend, target):
        self.backend = backend
        if backend == "sqlite":
            import sqlite3
            self.conn = sqlite3.connect(target, isolation_level=None)
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.ph = "?"
        else:
            import psycopg
            self.conn = psycopg.connect(target, autocommit=True)
            self.ph = "%s"

    def q(self, sql, params=()):
        sql = sql.replace("?", self.ph)
        cur = self.conn.execute(sql, params) if params else self.conn.execute(sql)
        return cur

    def bulk(self, table, cols, rows):
        if self.backend == "sqlite":
            self.conn.execute("BEGIN")
            self.conn.executemany(f"INSERT INTO {table}({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", rows)
            self.conn.execute("COMMIT")
        else:
            with self.conn.cursor() as cur:
                with cur.copy(f"COPY {table} ({','.join(cols)}) FROM STDIN") as cp:
                    for r in rows:
                        cp.write_row(r)

    def analyze(self):
        self.q("ANALYZE")

    def size_mb(self, table):
        if self.backend == "sqlite":
            return None
        return round(self.q(f"SELECT pg_total_relation_size('{table}')").fetchone()[0] / 2 ** 20, 1)


FILTER = ("u.view = 'engineering' AND u.from_csn <= ? AND (u.to_csn IS NULL OR u.to_csn > ?) "
          "AND (u.eff_from IS NULL OR u.eff_from <= ?) AND (u.eff_to IS NULL OR u.eff_to >= ?)")

EXPLODE = f"""
WITH RECURSIVE x(child, qty, depth) AS (
  SELECT u.child, u.qty, 1 FROM usage_idx u WHERE u.parent = ? AND {FILTER}
  UNION ALL
  SELECT u.child, x.qty * u.qty, x.depth + 1 FROM x JOIN usage_idx u ON u.parent = x.child WHERE {FILTER}
) SELECT count(*), sum(qty), max(depth) FROM x"""

WHERE_USED = """
WITH RECURSIVE w(parent) AS (
  SELECT u.parent FROM usage_idx u WHERE u.child = ?
  UNION
  SELECT u.parent FROM w JOIN usage_idx u ON u.child = w.parent
) SELECT count(*) FROM w"""

DESCENDANT_CHECK = """
WITH RECURSIVE d(n) AS (
  SELECT u.child FROM usage_idx u WHERE u.parent = ?
  UNION
  SELECT u.child FROM d JOIN usage_idx u ON u.parent = d.n
) SELECT EXISTS (SELECT 1 FROM d WHERE n = ?)"""


def load_usage_idx(db, data):
    db.q("CREATE TABLE usage_idx(id TEXT PRIMARY KEY, parent TEXT, child TEXT, view TEXT, qty INTEGER, "
         "eff_from INTEGER, eff_to INTEGER, from_csn INTEGER, to_csn INTEGER)")
    t0 = time.perf_counter()
    db.bulk("usage_idx", ["id", "parent", "child", "view", "qty", "eff_from", "eff_to", "from_csn", "to_csn"],
            [(u[0], u[1], u[2], "engineering", u[3], u[4], u[5], 1, None) for u in data["usages"]])
    db.q("CREATE INDEX ix_u_parent ON usage_idx(parent, view)")
    db.q("CREATE INDEX ix_u_child ON usage_idx(child)")
    db.analyze()
    return time.perf_counter() - t0


def build_closure(db, root):
    """Materialize the released closure of `root` (what a release would store, 03 Q5)."""
    db.q("CREATE TABLE rclosure(release TEXT, member TEXT, qty INTEGER, depth INTEGER)")
    t0 = time.perf_counter()
    db.q(f"""INSERT INTO rclosure(release, member, qty, depth)
      WITH RECURSIVE x(child, qty, depth) AS (
        SELECT u.child, u.qty, 1 FROM usage_idx u WHERE u.parent = ? AND {FILTER}
        UNION ALL
        SELECT u.child, x.qty * u.qty, x.depth + 1 FROM x JOIN usage_idx u ON u.parent = x.child WHERE {FILTER}
      ) SELECT 'REL-1', child, qty, depth FROM x""", (root, CSN, CSN, UNIT, UNIT, CSN, CSN, UNIT, UNIT))
    db.q("CREATE INDEX ix_rc ON rclosure(release, member)")
    db.analyze()
    return time.perf_counter() - t0


def timed(fn, reps):
    out, res = [], None
    fn()                                   # warm-up
    for _ in range(reps):
        t0 = time.perf_counter()
        res = fn()
        out.append((time.perf_counter() - t0) * 1000)
    return {"p50_ms": round(statistics.median(out), 2), "min_ms": round(min(out), 2),
            "max_ms": round(max(out), 2), "reps": reps}, res


def run_sql_strategies(backend, size, data, reps):
    target = common.new_target(backend, f"e1_{size}")
    db = DB(backend, target)
    load_s = load_usage_idx(db, data)
    res = {"backend": backend, "size": size, "usages": len(data["usages"]), "definitions": data["definitions"],
           "depth": data["depth"], "fanout": data["fanout"], "load_s": round(load_s, 2),
           "usage_idx_mb": db.size_mb("usage_idx")}
    p = (data["root"], CSN, CSN, UNIT, UNIT) + (CSN, CSN, UNIT, UNIT)
    res["B_recursive_explosion"], r = timed(lambda: db.q(EXPLODE, p).fetchone(), reps)
    res["exploded_lines_at_unit"], res["qty_rollup"], res["max_depth"] = r[0], r[1], r[2]
    res["C_closure_build_s"] = round(build_closure(db, data["root"]), 2)
    res["rclosure_mb"] = db.size_mb("rclosure")
    res["C_closure_explosion"], r2 = timed(
        lambda: db.q("SELECT count(*), sum(qty) FROM rclosure WHERE release = ?", ("REL-1",)).fetchone(), reps)
    res["closure_consistent"] = (r2[0] == r[0] and r2[1] == r[1])
    res["D_where_used_std_part"], r3 = timed(lambda: db.q(WHERE_USED, (data["std_part"],)).fetchone(), reps)
    res["where_used_ancestors"] = r3[0]
    # E: add_usage(P = root, C = big_sub): would it create a cycle? (No; worst-case full subtree search.)
    res["E_cycle_recursive"], r4 = timed(lambda: db.q(DESCENDANT_CHECK, (data["big_sub"], data["root"])).fetchone(), reps)
    res["E_cycle_closure_probe"], r5 = timed(lambda: db.q(
        "SELECT EXISTS (SELECT 1 FROM rclosure WHERE release = ? AND member = ?)", ("REL-1", data["root"])).fetchone(), reps)
    res["cycle_answers_agree"] = bool(r4[0]) == bool(r5[0])
    db.conn.close()
    common.drop_target(target)
    return res


def run_kernel_strategy(backend, size, data, reps):
    """Strategy A: load the synthetic tree as kernel entities/assertions and time Kernel.resolve."""
    import json as _json
    from sor.kernel import Kernel
    from sor.seed import seed
    target = common.new_target(backend, f"e1k_{size}")
    k = Kernel(target, pg_mode="pg-serial")
    seed(k)
    head = k.head()
    defs = {data["root"]} | {u[1] for u in data["usages"]} | {u[2] for u in data["usages"]}
    ents, asserts = [], []
    for d in defs:
        e = "e:" + d
        ents.append((e, "acme-core", "MechanicalPart", head, 1))
        for prop, val in (("name", d), ("part_number", "X" + d), ("program", "program:X")):
            asserts.append((e, prop, _json.dumps(val), None, "human-authored", 1, "cs:e1", head, None))
    for (uid, parent, child, qty, ef, et) in data["usages"]:
        e = "e:" + uid
        ents.append((e, "acme-core", "Usage", head, 1))
        for prop, val in (("parent", "e:" + parent), ("child", "e:" + child), ("view", "engineering"),
                          ("qty", qty), ("eff_from", ef), ("eff_to", et)):
            if val is not None:
                asserts.append((e, prop, _json.dumps(val), None, "human-authored", 1, "cs:e1", head, None))
    t0 = time.perf_counter()
    k.db.bulk_insert("entities", ["id", "domain", "type", "created_csn", "schema_ver"], ents)
    k.db.bulk_insert("assertions", ["entity_id", "prop", "value", "cited", "integrity", "schema_ver", "change_set",
                                    "from_csn", "to_csn"], asserts)
    load_s = time.perf_counter() - t0

    def count(n):
        return 1 + sum(count(c) for c in n["children"])
    stat, tree = timed(lambda: k.resolve("human:r.chen", "e:" + data["root"], unit=UNIT), reps)
    res = {"backend": backend, "size": size, "usages": len(data["usages"]), "load_s": round(load_s, 2),
           "A_kernel_resolve": stat, "resolved_nodes": count(tree["tree"]) - 1, "assertion_rows": len(asserts)}
    k.close()
    common.drop_target(target)
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sizes", default="tiny,small,medium,large")
    ap.add_argument("--backends", default="postgres,sqlite")
    ap.add_argument("--kernel-sizes", default="tiny,small")
    ap.add_argument("--out", default=os.path.join(common.RESULTS_DIR, "e1.jsonl"))
    a = ap.parse_args()
    os.makedirs(common.RESULTS_DIR, exist_ok=True)
    for size in a.sizes.split(","):
        data = generate(*SIZES[size])
        reps = 7 if size in ("tiny", "small") else (5 if size == "medium" else 3)
        for backend in a.backends.split(","):
            if backend == "postgres" and not common.PG_BASE:
                continue
            res = run_sql_strategies(backend, size, data, reps)
            with open(a.out, "a", encoding="utf-8") as f:
                f.write(json.dumps(res) + "\n")
            print(f"{size:<6} {backend:<8} usages={res['usages']:>8} lines@unit={res['exploded_lines_at_unit']:>8} "
                  f"B={res['B_recursive_explosion']['p50_ms']}ms C={res['C_closure_explosion']['p50_ms']}ms "
                  f"(build {res['C_closure_build_s']}s) D={res['D_where_used_std_part']['p50_ms']}ms "
                  f"E_rec={res['E_cycle_recursive']['p50_ms']}ms E_probe={res['E_cycle_closure_probe']['p50_ms']}ms",
                  flush=True)
            if size in a.kernel_sizes.split(","):
                kres = run_kernel_strategy(backend, size, data, max(3, reps // 2))
                with open(a.out, "a", encoding="utf-8") as f:
                    f.write(json.dumps(kres) + "\n")
                print(f"{size:<6} {backend:<8} A kernel resolve p50={kres['A_kernel_resolve']['p50_ms']}ms "
                      f"nodes={kres['resolved_nodes']}", flush=True)


if __name__ == "__main__":
    main()
