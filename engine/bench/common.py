# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Shared benchmark utilities: targets (SQLite file / PostgreSQL schema), workload setup, statistics."""
import math
import os
import secrets
import statistics
import sys
from urllib.parse import quote

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from sor.kernel import Kernel  # noqa: E402
from sor.seed import _boot, seed  # noqa: E402

RUNS_DIR = os.path.join(HERE, "runs")
RESULTS_DIR = os.path.join(HERE, "results")
PG_BASE = os.environ.get("SOR_BENCH_PG")  # e.g. postgresql://sor:pw@localhost:55432/sor_bench


def new_target(backend, name):
    """Create an empty database target and return its connection string."""
    os.makedirs(RUNS_DIR, exist_ok=True)
    if backend == "sqlite":
        path = os.path.join(RUNS_DIR, f"{name}.db")
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(path + suffix):
                os.remove(path + suffix)
        return path
    import psycopg
    schema = "b_" + secrets.token_hex(5)
    with psycopg.connect(PG_BASE, autocommit=True) as c:
        c.execute(f"CREATE SCHEMA {schema}")
    sep = "&" if "?" in PG_BASE else "?"
    return f"{PG_BASE}{sep}options={quote('-c search_path=' + schema)}"


def drop_target(target):
    if target.startswith("postgresql://"):
        import psycopg
        from urllib.parse import unquote
        schema = unquote(target.split("search_path%3D", 1)[1]) if "search_path%3D" in target else \
            unquote(target).split("search_path=", 1)[1]
        with psycopg.connect(PG_BASE, autocommit=True) as c:
            c.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")


def add_ballast(k, n_entities):
    """Bulk filler rows (csn 0, outside the verified history) so tables and indexes have realistic size.

    Without ballast every index fits in one or two pages and SSI page-level predicate locks make
    unrelated transactions look conflicting, an artifact that disappears at production table sizes.
    """
    import hashlib
    import json

    def hid(prefix, i):
        return prefix + hashlib.sha256(f"ballast{prefix}{i}".encode()).hexdigest()[:16]
    ents, asserts, pns, css, apps, caps = [], [], [], [], [], []
    for i in range(n_entities):
        e = hid("e:", i)
        ents.append((e, "acme-core", "MechanicalPart", 0, 1))
        for prop, val in (("name", f"Ballast {i}"), ("part_number", f"Z-{i}"), ("program", "program:X"),
                          ("thickness_mm", float(i % 97)), ("mass", {"value": 0.1, "unit": "kg"})):
            asserts.append((e, prop, json.dumps(val), None, "human-authored", 1, "cs:ballast", 0, None))
        pns.append(("acme-core", f"Z-{i}", e, 0))
        if i % 4 == 0:
            cs = hid("cs:", i)
            css.append((cs, "{}", "Committed"))
            apps.append((cs, "human:r.chen", "approval", "{}", 0.0))
        if i % 2 == 0:
            caps.append((hid("cap:", i % 5000), e))
        # A populated product database has many usages: every ballast entity is used once in a
        # ballast assembly (10 children each); 5 % of usages reference the released hub fastener.
        u = hid("e:u", i)
        ents.append((u, "acme-core", "Usage", 0, 1))
        child = '"rel:F-8:engineering:A"' if i % 20 == 0 else json.dumps(hid("e:", (i * 7919) % n_entities))
        for prop, val in (("parent", json.dumps(hid("e:", i // 10))), ("child", child), ("view", '"engineering"'),
                          ("qty", "1"), ("slot", json.dumps(str(i % 10)))):
            asserts.append((u, prop, val, None, "human-authored", 1, "cs:ballast", 0, None))
    db = k.db
    db.bulk_insert("entities", ["id", "domain", "type", "created_csn", "schema_ver"], ents)
    db.bulk_insert("assertions", ["entity_id", "prop", "value", "cited", "integrity", "schema_ver", "change_set",
                                  "from_csn", "to_csn"], asserts)
    db.bulk_insert("part_numbers", ["domain", "pn", "entity_id", "csn"], pns)
    db.bulk_insert("change_sets", ["id", "data", "state"], css)
    db.bulk_insert("approvals", ["change_set", "approver", "meaning", "bound", "at"], apps)
    db.bulk_insert("cap_usage", ["root", "entity_id"], caps)


def chunks(seq, n):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def bootstrap_base(k, n_agents, part_numbers, assemblies, extra_schema=True, ballast=0):
    """Seed + base data through the bootstrap window (no approvals), then close it."""
    seed(k, close=False)
    if ballast:
        add_ballast(k, ballast)

    def add_agents(d):
        for a in range(n_agents):
            d.add_agent(f"agent:bench#{a}", "agentcfg:design-asst@2.0", "human:e.mueller", "org:acme")
    k.update_directory(add_agents)
    if extra_schema:
        _boot(k, "bench: schema", [("schema_change", {"ops": [
            {"op": "add_property", "type": "MechanicalPart", "prop": "where_used_count", "spec": {"type": "number"}}]})])
    parts = [("create_part", {"type": "MechanicalPart", "part_number": pn, "program": "program:X",
                              "assertions": {"name": pn, "mass": {"value": 0.1, "unit": "kg"}, "thickness_mm": 1.0}})
             for pn in part_numbers]
    asms = [("create_part", {"type": "Assembly", "part_number": pn, "program": "program:X",
                             "assertions": {"name": pn}}) for pn in assemblies]
    for batch in chunks(parts + asms, 40):
        _boot(k, "bench: base data", batch)
    k.meta_set("bootstrap_open", "0")


def prepare_change_sets(target, pg_mode, agent_index, specs, token=None):
    """Create, dry-run, submit and approve change sets for one agent. Returns [(cs_id, agent)]."""
    k = Kernel(target, pg_mode=pg_mode)
    agent = f"agent:bench#{agent_index}"
    if token is None:
        token = k.caps.mint("human:e.mueller", "human:e.mueller", agent, f"bench purpose {agent_index}",
                            ["set_attributes", "add_usage", "create_part"],
                            [{"kind": "program", "program": "program:X"}], max_objects=10 ** 6, ttl_s=10 ** 7)
    out = []
    for intents in specs:
        cs = k.open_change_set(agent, "bench", capability=token)
        for name, params in intents:
            k.apply_intent(cs, agent, name, params)
        dr = k.dry_run(cs, agent)
        if dr["state"] != "Proposed":
            raise RuntimeError(f"setup dry-run failed: {dr['findings'] or dr['authorization']}")
        k.submit(cs, agent)
        k.approve(cs, "human:r.chen")
        out.append((cs, agent))
    k.close()
    return out


def percentile(values, p):
    if not values:
        return None
    s = sorted(values)
    idx = min(len(s) - 1, max(0, math.ceil(p / 100 * len(s)) - 1))
    return s[idx]


def summarize_latencies(ms):
    if not ms:
        return {}
    return {"n": len(ms), "mean_ms": round(statistics.fmean(ms), 2), "p50_ms": round(percentile(ms, 50), 2),
            "p95_ms": round(percentile(ms, 95), 2), "p99_ms": round(percentile(ms, 99), 2),
            "max_ms": round(max(ms), 2)}
