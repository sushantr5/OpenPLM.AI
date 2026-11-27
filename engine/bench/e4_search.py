# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Experiment E4-lite: search at scale on PostgreSQL (docs/13).

Loads N synthetic parts into the same search_index table the kernel's projector maintains, builds the search
indexes, and measures quick search (substring, ranked, part-number prefix), property filters (typed columns and
tenant properties in JSONB), facets, saved queries, and the permission variants (US engineer, non-US engineer,
supplier). Every permission variant is also checked for leaks. A separate record_acl table stands in for the
record's permission inputs, so the final per-hit check costs what it would in the kernel (one key lookup per hit).

Usage (from prototype/, venv python):  SOR_BENCH_PG=postgresql://... python bench/e4_search.py --sizes 300000,3000000
"""
import argparse
import json
import os
import random
import secrets
import time

import common
import psycopg

from sor import schema as S
from sor import search as SR

CTX = {"us_engineer": {"classes": ["general", "itar"], "tokens": ["org:acme"]},
       "non_us_engineer": {"classes": ["general"], "tokens": ["org:acme"]},
       "supplier": {"classes": ["general"], "tokens": ["org:supplier-x"]}}
NOUNS = ["Bracket", "Housing", "Shaft", "Bearing", "Cover plate", "Gasket", "Spacer", "Bushing", "Flange", "Pin",
         "Washer", "Clip", "Spring", "Lever", "Hinge", "Rail", "Plate", "Sleeve", "Seal", "Gear"]
MODS = ["reinforced", "small", "large", "left", "right", "machined", "cast", "stamped", "welded", "molded"]
ASM = ["Actuator", "Gearbox", "Pump assembly", "Valve assembly", "Drive unit", "Sensor module"]
DOCS = ["Specification", "Drawing", "Test report", "Work instruction"]
MATERIALS = ["Al 6061-T6", "Al 7075-T6", "Steel S235", "Steel 42CrMo4", "Stainless 304", "Stainless 316",
             "Brass CW614N", "PA66-GF30", "POM", "Ti-6Al-4V", "Cast iron GJS-400", "Copper", "PEEK", "EPDM", "NBR"]
FINISHES = ["anodized", "powder-coat", "zinc-plated", "none"]
RARE = ["Titanium coupling", "Inconel nozzle", "Ceramic insulator"]
DOC_SCHEMA = {"version": 1, "facets": {}, "relationship_types": {}, "types": {
    t: {"props": {"material": {"type": "str"}, "surface_treatment": {"type": "str"}, "drawing_no": {"type": "str"},
                  "supplier": {"type": "str"}, "mass": {"type": "quantity", "unit": "kg"}}}
    for t in ("MechanicalPart", "Assembly", "Document", "ManufacturingKit")}}


def generate(n, seed=7):
    rnd = random.Random(seed)
    for i in range(n):
        r = rnd.random()
        typ = "MechanicalPart" if r < 0.70 else "Assembly" if r < 0.85 else "Document" if r < 0.95 else "ManufacturingKit"
        props = {}
        if typ == "MechanicalPart":
            pn = f"P-{i:07d}"
            name = f"{rnd.choice(NOUNS)}, {rnd.choice(MODS)} {rnd.randrange(4, 400)} mm"
            props = {"material": rnd.choice(MATERIALS), "surface_treatment": rnd.choice(FINISHES)}
            if rnd.random() < 0.2:
                props["supplier"] = f"Supplier {rnd.randrange(400)}"
        elif typ == "Assembly":
            pn, name = f"A-{i:07d}", f"{rnd.choice(ASM)} {rnd.choice('ABCDEFGH')}{rnd.randrange(100, 999)}"
        elif typ == "Document":
            pn, name = f"DOC-{i:07d}", f"{rnd.choice(DOCS)} {rnd.choice(NOUNS).lower()} {rnd.randrange(1000)}"
        else:
            pn, name = f"K-{i:07d}", f"Kit {rnd.choice(NOUNS).lower()} line {rnd.randrange(50)}"
        if rnd.random() < 0.0001:
            name = f"{rnd.choice(RARE)} {rnd.randrange(100)}"
        if rnd.random() < 0.7:
            props["drawing_no"] = f"DRW-{i:07d}"
        mass = round(rnd.lognormvariate(-1.2, 1.0), 4) if typ in ("MechanicalPart", "Assembly") else None
        if mass is not None:
            props["mass"] = {"value": mass, "unit": "kg"}
        labels_class = "itar" if rnd.random() < 0.03 else "general"
        readers = ["org:acme"] + (["org:supplier-x"] if rnd.random() < 0.01 else [])
        props.update(part_number=pn, name=name)
        program = f"program:{rnd.randrange(60)}"
        status = "released" if rnd.random() < 0.6 else "working"
        eid = f"e:{i:012x}"
        yield ((eid, typ, pn, name, program, status, labels_class, readers, json.dumps(props), mass, 1),
               (eid, pn, labels_class, readers))


def connect(schema):
    url = f"{common.PG_BASE}{'&' if '?' in common.PG_BASE else '?'}options=-c%20search_path%3D{schema},public"
    conn = psycopg.connect(url, autocommit=True)
    conn.execute("SET jit = off")
    conn.execute("SET work_mem = '64MB'")
    # same setting the kernel's search path uses (search.custom_plans); E4_PLAN_MODE overrides it for comparisons
    conn.execute(f"SET plan_cache_mode = {os.environ.get('E4_PLAN_MODE', 'force_custom_plan')}")
    return conn


def setup(n):
    schema = "e4_" + secrets.token_hex(4)
    with psycopg.connect(common.PG_BASE, autocommit=True) as c:
        c.execute(f"CREATE SCHEMA {schema}")
    conn = connect(schema)
    conn.execute("CREATE TABLE search_index(entity_id TEXT PRIMARY KEY, type TEXT, part_number TEXT, name TEXT, "
                 "program TEXT, status TEXT, label_class TEXT, readers TEXT[], props JSONB, mass_kg DOUBLE PRECISION, "
                 "updated_csn BIGINT)")
    conn.execute("CREATE TABLE record_acl(entity_id TEXT PRIMARY KEY, part_number TEXT, label_class TEXT, readers TEXT[])")
    t0 = time.perf_counter()
    with conn.cursor() as cur:
        with cur.copy("COPY search_index (entity_id, type, part_number, name, program, status, label_class, readers, "
                      "props, mass_kg, updated_csn) FROM STDIN") as cp1:
            acl = []
            for row, a in generate(n):
                cp1.write_row(row)
                acl.append(a)
        with cur.copy("COPY record_acl (entity_id, part_number, label_class, readers) FROM STDIN") as cp2:
            for a in acl:
                cp2.write_row(a)
    load_s = time.perf_counter() - t0
    conn.execute("SET maintenance_work_mem = '1GB'")
    conn.execute("SET max_parallel_maintenance_workers = 4")
    builds = {}
    for name, sql in SR.PG_INDEXES:
        t1 = time.perf_counter()
        conn.execute(sql)
        builds[name] = round(time.perf_counter() - t1, 1)
    t2 = time.perf_counter()
    conn.execute("VACUUM (ANALYZE) search_index")          # steady state: a live index is vacuumed
    conn.execute("VACUUM (ANALYZE) record_acl")
    vacuum_s = time.perf_counter() - t2
    size_mb = conn.execute("SELECT pg_total_relation_size('search_index') / 1048576").fetchone()[0]
    return schema, conn, {"load_s": round(load_s, 1), "index_build_s": builds, "vacuum_s": round(vacuum_s, 1),
                          "index_and_table_mb": int(size_mb)}


def timed(conn, sql, params, reps):
    ms, out = [], None
    for _ in range(reps + 1):
        t = time.perf_counter()
        out = conn.execute(sql, params).fetchall()
        ms.append((time.perf_counter() - t) * 1000)
    return common.summarize_latencies(ms[1:]), out          # first run warms the cache


def indexes_used(conn, sql, params):
    plan = conn.execute("EXPLAIN (FORMAT JSON) " + sql, params).fetchone()[0][0]["Plan"]
    found = set()

    def walk(n):
        if n.get("Index Name"):
            found.add(n["Index Name"])
        for ch in n.get("Plans", []):
            walk(ch)
    walk(plan)
    return sorted(found) or ["(sequential scan)"]


def pg(sql_params):
    sql, params = sql_params
    return sql.replace("?", "%s"), params


def final_check(conn, ctx, ids):
    rows = conn.execute("SELECT entity_id, label_class, readers FROM record_acl WHERE entity_id = ANY(%s)",
                        (list(ids),)).fetchall()
    return [r[0] for r in rows if r[1] in ctx["classes"] and set(ctx["tokens"]) <= set(r[2])]


def run_size(n, reps, keep=False, reuse=None):
    if reuse:
        schema, conn = reuse, connect(reuse)
        info = {"load_s": None, "index_build_s": {}, "vacuum_s": None, "index_and_table_mb": int(conn.execute(
            "SELECT pg_total_relation_size('search_index') / 1048576").fetchone()[0]), "reused": reuse}
    else:
        schema, conn, info = setup(n)
    res = {"rows": n, **info, "queries": {}, "leak_checks": {}}
    shared = {"name": "released-by-program", "type": "MechanicalPart",
              "params": {"program": {"type": "str"}, "lo": {"type": "number"}, "hi": {"type": "number"}},
              "where": [{"prop": "status", "op": "=", "value": "released"},
                        {"prop": "program", "op": "=", "param": "program"},
                        {"prop": "mass", "op": ">=", "param": "lo"}, {"prop": "mass", "op": "<=", "param": "hi"}]}
    jsonq = {"name": "anodized-6061", "type": "MechanicalPart",
             "where": [{"prop": "surface_treatment", "op": "=", "value": "anodized"},
                       {"prop": "material", "op": "=", "value": "Al 6061-T6"}]}
    combo = {"name": "bracket-6061-released", "type": "MechanicalPart",
             "where": [{"prop": "name", "op": "contains", "value": "bracket"},
                       {"prop": "material", "op": "=", "value": "Al 6061-T6"},
                       {"prop": "status", "op": "=", "value": "released"}]}
    for qd in (shared, jsonq, combo):
        SR.validate_query(DOC_SCHEMA, qd)
    us = CTX["us_engineer"]
    cases = {
        "quick 'bracket' (common), page of 50": SR.compile_quick("postgres", us, "bracket")["page"],
        "quick 'bracket' capped count": SR.compile_quick("postgres", us, "bracket")["count"],
        "quick 'bracket' ranked by similarity": SR.compile_quick("postgres", us, "bracket", ranked=True)["page"],
        "quick 'bracket reinforced' (two words)": SR.compile_quick("postgres", us, "bracket reinforced")["page"],
        "quick rare 'inconel'": SR.compile_quick("postgres", us, "inconel")["page"],
        "part-number prefix 'P-01234'": SR.compile_quick("postgres", us, "P-01234")["page"],
        "saved query: released, program, mass range": SR.compile_saved(
            "postgres", DOC_SCHEMA, us, shared, SR.bind(shared, {"program": "program:7", "lo": 0.2, "hi": 0.5}))["page"],
        "saved query count": SR.compile_saved(
            "postgres", DOC_SCHEMA, us, shared, SR.bind(shared, {"program": "program:7", "lo": 0.2, "hi": 0.5}))["count"],
        "tenant properties (JSONB): anodized + Al 6061-T6": SR.compile_saved("postgres", DOC_SCHEMA, us, jsonq, {})["page"],
        "tenant properties count": SR.compile_saved("postgres", DOC_SCHEMA, us, jsonq, {})["count"],
        "text + filters: bracket, 6061, released": SR.compile_saved("postgres", DOC_SCHEMA, us, combo, {})["page"],
        "supplier quick 'bracket'": SR.compile_quick("postgres", CTX["supplier"], "bracket")["page"],
        "non-US quick 'bracket'": SR.compile_quick("postgres", CTX["non_us_engineer"], "bracket")["page"],
    }
    where_common = SR.compile_quick("postgres", us, "bracket")["where"]
    for f, sp in SR.compile_facets("postgres", *where_common).items():
        cases[f"facet '{f}' over quick 'bracket'"] = sp
    where_saved = SR.compile_saved("postgres", DOC_SCHEMA, us, shared,
                                   SR.bind(shared, {"program": "program:7", "lo": 0.2, "hi": 0.5}))["where"]
    for f, sp in SR.compile_facets("postgres", *where_saved, fields=("material",)).items():
        cases[f"facet '{f}' over saved query"] = sp
    for label, sp in cases.items():
        sql, params = pg(sp)
        lat, out = timed(conn, sql, params, reps)
        res["queries"][label] = {**lat, "rows_returned": len(out),
                                 "value": out[0][0] if "count" in label and out else None,
                                 "indexes": indexes_used(conn, sql, params)}
        print(f"  {n:>9,}  {label:<48} p50 {lat['p50_ms']:>8.2f} ms  p95 {lat['p95_ms']:>8.2f} ms  "
              f"{res['queries'][label]['indexes']}", flush=True)
    # final per-hit check cost (one key lookup per returned hit), and leak checks per principal
    page_sql, page_params = pg(SR.compile_quick("postgres", us, "bracket")["page"])
    ids = [r[0] for r in conn.execute(page_sql, page_params).fetchall()]
    ms = []
    for _ in range(reps):
        t = time.perf_counter()
        final_check(conn, us, ids)
        ms.append((time.perf_counter() - t) * 1000)
    res["queries"]["final check of 50 hits against the record"] = common.summarize_latencies(ms)
    for who, ctx in CTX.items():
        sql, params = pg(SR.compile_quick("postgres", ctx, "bracket", limit=2000)["page"])
        got = [r[0] for r in conn.execute(sql, params).fetchall()]
        allowed = set(final_check(conn, ctx, got))
        n_count = conn.execute(*pg(SR.compile_quick("postgres", ctx, "bracket")["count"])).fetchone()[0]
        truth = conn.execute("SELECT count(*) FROM (SELECT 1 FROM search_index s JOIN record_acl a USING (entity_id) "
                             "WHERE (s.name ILIKE %s OR s.part_number LIKE %s) AND a.label_class = ANY(%s) "
                             "AND a.readers @> %s LIMIT %s) x",
                             ("%bracket%", "BRACKET%", ctx["classes"], ctx["tokens"], SR.COUNT_CAP + 1)).fetchone()[0]
        res["leak_checks"][who] = {"hits_checked": len(got), "leaked": len(got) - len(allowed),
                                   "count": min(n_count, SR.COUNT_CAP), "count_matches_truth": n_count == truth}
        print(f"  leak check {who:<16} hits {len(got):>5}  leaked {len(got) - len(allowed)}  "
              f"count {min(n_count, SR.COUNT_CAP)} (matches truth: {n_count == truth})", flush=True)
    conn.close()
    if keep or reuse:
        print(f"  kept schema {schema}", flush=True)
    else:
        with psycopg.connect(common.PG_BASE, autocommit=True) as c:
            c.execute(f"DROP SCHEMA {schema} CASCADE")
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sizes", default="300000,3000000")
    ap.add_argument("--reps", type=int, default=15)
    ap.add_argument("--out", default=os.path.join(common.RESULTS_DIR, "e4.jsonl"))
    ap.add_argument("--keep", action="store_true", help="keep the generated schema for further runs")
    ap.add_argument("--reuse", help="measure an existing schema instead of generating one (one size only)")
    a = ap.parse_args()
    os.makedirs(common.RESULTS_DIR, exist_ok=True)
    for n in [int(x) for x in a.sizes.split(",")]:
        print(f"== {n:,} parts", flush=True)
        r = run_size(n, a.reps, a.keep, a.reuse)
        print(f"  load {r['load_s']} s · index builds {r['index_build_s']} · vacuum {r['vacuum_s']} s · "
              f"{r['index_and_table_mb']} MB", flush=True)
        with open(a.out, "a", encoding="utf-8") as f:
            f.write(json.dumps(r) + "\n")


if __name__ == "__main__":
    main()
