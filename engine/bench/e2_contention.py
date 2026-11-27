# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Experiment E2: commit-path contention under concurrent agents (hypothesis H1, 02c §2).

Strategies
  S0  sqlite          SQLite, one writer at a time (prototype baseline)
  S1  pg-serial       PostgreSQL, per-domain lock around the whole SERIALIZABLE commit
  S2  pg-parallel     PostgreSQL SERIALIZABLE (SSI); only sequencing + writes under an xact lock
  S3  pg-admission    S2 + ordered admission (conflict-aware scheduler, ADR-038)

Workloads (each agent commits its own change sets, closed loop, one OS process per agent)
  W1 disjoint           each change set edits an attribute of its own part
  W2 hub_ref            each change set adds a usage of the released hub fastener (rel:F-8) to its own
                        assembly — the release-only reference design (ADR-020): the hub is never written
  W3 hub_write          as W2 but also maintains a where-used counter on an (unreleased) hub part — the
                        conventional transactional reverse-index anti-pattern
  W4 shared_parent      every change set adds a usage to the same parent assembly (distinct slots)
  W5 shared_capability  W1 edits, but every agent process commits under ONE agent + ONE capability
  W6 mixed_large        90 % single-attribute edits, 10 % 40-part change sets

Usage (from prototype/, with the venv python for PostgreSQL):
  python bench/e2_contention.py --strategies S0,S1,S2,S3 --workloads W1,W2,W3,W4,W5 --clients 1,8,32
"""
import argparse
import json
import multiprocessing as mp
import os
import time

import common
from sor.admission import AdmissionScheduler
from sor.kernel import Kernel

STRATEGIES = {"S0": ("sqlite", None), "S1": ("postgres", "pg-serial"),
              "S2": ("postgres", "pg-parallel"), "S3": ("postgres", "pg-parallel")}


# ------------------------------------------------------------------------------------------- workloads
def workload_specs(workload, clients, per_client):
    """Return (part_numbers, assemblies, per-agent list of change-set intent lists, shared_agent?)."""
    parts, asms, specs = [], [], []
    shared = workload == "W5"
    for c in range(clients):
        mine = []
        for j in range(per_client):
            tag = f"{c}-{j}"
            if workload in ("W1", "W5"):
                parts.append(f"BP-{tag}")
                mine.append([("set_attributes", {"entity": f"BP-{tag}", "assertions": {"thickness_mm": 2.0 + j}})])
            elif workload == "W2":
                asms.append(f"BA-{tag}")
                mine.append([("add_usage", {"parent": f"BA-{tag}", "child": "rel:F-8:engineering:A",
                                            "qty": 4, "slot": "10"})])
            elif workload == "W3":
                asms.append(f"BA-{tag}")
                mine.append([("add_usage", {"parent": f"BA-{tag}", "child": "HUB-1", "qty": 4, "slot": "10"}),
                             ("set_attributes", {"entity": "HUB-1", "assertions": {"where_used_count": c * 1000 + j}})])
            elif workload == "W4":
                parts.append(f"BP-{tag}")
                mine.append([("add_usage", {"parent": "SHARED-ASM", "child": f"BP-{tag}", "qty": 1,
                                            "slot": f"s{tag}"})])
            elif workload == "W6":
                if j % 10 == 9:
                    big = [f"BL-{tag}-{m}" for m in range(40)]
                    parts.extend(big)
                    mine.append([("set_attributes", {"entity": pn, "assertions": {"thickness_mm": 3.0}}) for pn in big])
                else:
                    parts.append(f"BP-{tag}")
                    mine.append([("set_attributes", {"entity": f"BP-{tag}", "assertions": {"thickness_mm": 2.0 + j}})])
        specs.append(mine)
    if workload == "W3":
        parts.append("HUB-1")
    if workload == "W4":
        asms.append("SHARED-ASM")
    return parts, asms, specs, shared


def _prep_worker(args):
    target, mode, agent_index, specs, token = args
    return common.prepare_change_sets(target, mode, agent_index, specs, token)


def setup_run(strategy, workload, clients, per_client, ballast=0):
    backend, mode = STRATEGIES[strategy]
    target = common.new_target(backend, f"e2_{strategy}_{workload}_{clients}")
    parts, asms, specs, shared = workload_specs(workload, clients, per_client)
    k = Kernel(target, pg_mode=mode)
    common.bootstrap_base(k, max(1, clients), parts, asms, ballast=ballast)
    token = None
    if shared:
        token = k.caps.mint("human:e.mueller", "human:e.mueller", "agent:bench#0", "bench shared purpose",
                            ["set_attributes", "add_usage", "create_part"],
                            [{"kind": "program", "program": "program:X"}], max_objects=10 ** 6, ttl_s=10 ** 7)
    k.close()
    jobs = [(target, mode, 0 if shared else c, specs[c], token) for c in range(clients)]
    procs = min(len(jobs), 16 if backend == "postgres" else 4)
    with mp.Pool(procs) as pool:
        per_agent = pool.map(_prep_worker, jobs)
    return target, mode, per_agent


# ------------------------------------------------------------------------------------------- execution
def _client(target, mode, items, ready, start, results):
    k = Kernel(target, pg_mode=mode)
    if mode == "pg-parallel":
        k.db.side()                      # open the side connection before the clock starts
    ready.put(1)
    start.wait()
    recs = []
    for cs, agent in items:
        r0 = k.stats["serialization_retries"]
        t0, w0 = time.perf_counter(), time.time()
        out = k.commit(cs, agent)
        recs.append({"cs": cs, "status": out["status"], "ms": (time.perf_counter() - t0) * 1000,
                     "t_start": w0, "t_end": time.time(), "retries": k.stats["serialization_retries"] - r0,
                     "size": None})
    k.close()
    results.put(recs)


def run_closed_loop(target, mode, per_agent):
    ctx = mp.get_context("spawn")
    start, results, ready = ctx.Event(), ctx.Queue(), ctx.Queue()
    procs = [ctx.Process(target=_client, args=(target, mode, items, ready, start, results)) for items in per_agent]
    for p in procs:
        p.start()
    for _ in procs:                               # readiness barrier: every client connected
        ready.get()
    start.set()
    recs = []
    for _ in procs:
        recs.extend(results.get())
    for p in procs:
        p.join()
    return recs


def _worker(target, mode, tasks, results, ready):
    k = Kernel(target, pg_mode=mode)
    if mode == "pg-parallel":
        k.db.side()
    ready.put(1)
    while True:
        item = tasks.get()
        if item is None:
            break
        cs, agent = item
        r0 = k.stats["serialization_retries"]
        t0, w0 = time.perf_counter(), time.time()
        out = k.commit(cs, agent)
        results.put({"cs": cs, "status": out["status"], "exec_ms": (time.perf_counter() - t0) * 1000,
                     "t_start": w0, "t_end": time.time(), "retries": k.stats["serialization_retries"] - r0})
    k.close()


def run_admission(target, mode, per_agent, aging_s=2.0):
    """Closed loop per agent; a central AdmissionScheduler dispatches to process workers."""
    ctx = mp.get_context("spawn")
    n = len(per_agent)
    tasks, results, ready = ctx.Queue(), ctx.Queue(), ctx.Queue()
    procs = [ctx.Process(target=_worker, args=(target, mode, tasks, results, ready)) for _ in range(n)]
    for p in procs:
        p.start()
    reader = Kernel(target, pg_mode=mode)
    keys = {cs: (reader._load_cs(cs).get("keyset") or ["*"]) for items in per_agent for cs, _ in items}
    reader.close()
    for _ in procs:
        ready.get()
    sched = AdmissionScheduler(max_parallel=n, aging_s=aging_s)
    owner, cursor, submitted_at, recs = {}, [0] * n, {}, []
    agent_of = {cs: a for items in per_agent for cs, a in items}

    def submit_next(c):
        if cursor[c] < len(per_agent[c]):
            cs, _ = per_agent[c][cursor[c]]
            cursor[c] += 1
            owner[cs] = c
            submitted_at[cs] = time.perf_counter()
            sched.submit(cs, keys[cs])

    for c in range(n):
        submit_next(c)
    outstanding = sum(len(x) for x in per_agent)
    in_flight = 0
    while outstanding:
        while in_flight < n:
            item = sched.next_runnable()
            if item is None:
                break
            tasks.put((item, agent_of[item]))
            in_flight += 1
        r = results.get()
        in_flight -= 1
        outstanding -= 1
        sched.done(r["cs"])
        r["ms"] = (time.perf_counter() - submitted_at[r["cs"]]) * 1000
        recs.append(r)
        submit_next(owner[r["cs"]])
    for _ in procs:
        tasks.put(None)
    for p in procs:
        p.join()
    return recs, sched.stats


def summarize(strategy, workload, clients, recs, extra=None):
    committed = [r for r in recs if r["status"] == "Committed"]
    t0 = min(r["t_start"] for r in recs)
    t1 = max(r["t_end"] for r in recs)
    makespan = max(t1 - t0, 1e-9)
    outcomes = {}
    for r in recs:
        outcomes[r["status"]] = outcomes.get(r["status"], 0) + 1
    out = {"strategy": strategy, "workload": workload, "clients": clients, "change_sets": len(recs),
           "outcomes": outcomes, "makespan_s": round(makespan, 3),
           "commits_per_s": round(len(committed) / makespan, 2),
           "attempts_per_s": round(len(recs) / makespan, 2),
           "latency_committed": common.summarize_latencies([r["ms"] for r in committed]),
           "exec_ms_mean": round(sum(r.get("exec_ms", r["ms"]) for r in recs) / len(recs), 2),
           "serialization_retries": sum(r["retries"] for r in recs),
           "retries_per_commit": round(sum(r["retries"] for r in recs) / max(1, len(recs)), 3)}
    if extra:
        out.update(extra)
    return out


def run_one(strategy, workload, clients, per_client, ballast=0):
    t_setup = time.time()
    target, mode, per_agent = setup_run(strategy, workload, clients, per_client, ballast)
    setup_s = time.time() - t_setup
    if workload == "W6":
        sizes = {cs: (40 if j % 10 == 9 else 1) for items in per_agent for j, (cs, _) in enumerate(items)}
    if strategy == "S3":
        recs, sstats = run_admission(target, mode, per_agent)
        extra = {"scheduler": sstats}
    else:
        recs, extra = run_closed_loop(target, mode, per_agent), {}
    if workload == "W6":
        big = [r["ms"] for r in recs if sizes[r["cs"]] == 40 and r["status"] == "Committed"]
        small = [r["ms"] for r in recs if sizes[r["cs"]] == 1 and r["status"] == "Committed"]
        extra.update({"latency_large": common.summarize_latencies(big),
                      "latency_small": common.summarize_latencies(small)})
    # Integrity check after the run: the history must verify.
    k = Kernel(target, pg_mode=mode)
    verify = k.verify_history()
    k.close()
    res = summarize(strategy, workload, clients, recs, extra)
    res.update({"setup_s": round(setup_s, 1), "verify_ok": verify["ok"], "commits_in_history": verify["commits"],
                "ballast_entities": ballast})
    common.drop_target(target)
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--strategies", default="S0,S1,S2,S3")
    ap.add_argument("--workloads", default="W1,W2,W3,W4,W5")
    ap.add_argument("--clients", default="1,8,32")
    ap.add_argument("--total", type=int, default=240, help="approximate change sets per run")
    ap.add_argument("--ballast", type=int, default=0, help="filler entities for realistic table sizes")
    ap.add_argument("--out", default=os.path.join(common.RESULTS_DIR, "e2.jsonl"))
    a = ap.parse_args()
    os.makedirs(common.RESULTS_DIR, exist_ok=True)
    for workload in a.workloads.split(","):
        for clients in map(int, a.clients.split(",")):
            per_client = max(8, a.total // clients)
            if workload == "W6":
                per_client = max(10, per_client - per_client % 10)
            for strategy in a.strategies.split(","):
                if STRATEGIES[strategy][0] == "postgres" and not common.PG_BASE:
                    continue
                res = run_one(strategy, workload, clients, per_client, a.ballast)
                with open(a.out, "a", encoding="utf-8") as f:
                    f.write(json.dumps(res) + "\n")
                print(f"{workload} c={clients:<3} {strategy}: {res['commits_per_s']:>7} commits/s  "
                      f"p95={res['latency_committed'].get('p95_ms')}ms  outcomes={res['outcomes']}  "
                      f"retries={res['serialization_retries']}  verify={res['verify_ok']}  setup={res['setup_s']}s",
                      flush=True)


if __name__ == "__main__":
    main()
