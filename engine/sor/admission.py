# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Ordered admission with conflict-aware parallel execution (05 §6.3, ADR-038).

The scheduler admits change sets in FIFO order. A change set may start only if its key set (computed at
dry-run, `Kernel.keyset`) is disjoint from every running change set *and* from every earlier waiting
one, so conflicting work is never overtaken. If the oldest waiting change set has waited longer than
`aging_s`, nothing may overtake it (anti-starvation for large change sets). Key "*" is exclusive.
Correctness never depends on the scheduler: every commit still runs fully serializable.
"""
import collections
import queue
import threading
import time
from concurrent.futures import Future


class AdmissionScheduler:
    def __init__(self, max_parallel, aging_s=2.0, clock=time.monotonic):
        self.max_parallel = max_parallel
        self.aging_s = aging_s
        self.clock = clock
        self.waiting = collections.OrderedDict()   # item -> (keys, enqueued_at)
        self.running = {}                           # item -> keys
        self.stats = {"admitted": 0, "deferred_by_conflict": 0, "aging_barriers": 0}

    @staticmethod
    def _conflict(a, b):
        if not a or not b:
            return False
        return "*" in a or "*" in b or not a.isdisjoint(b)

    def submit(self, item, keys):
        self.waiting[item] = (frozenset(keys), self.clock())

    def next_runnable(self):
        if len(self.running) >= self.max_parallel or not self.waiting:
            return None
        busy = set().union(*self.running.values()) if self.running else set()
        oldest_item, (oldest_keys, t0) = next(iter(self.waiting.items()))
        if self.clock() - t0 > self.aging_s:
            # Anti-starvation barrier: only the oldest may start, and only when it no longer conflicts.
            if self._conflict(oldest_keys, busy) or ("*" in oldest_keys and self.running):
                self.stats["aging_barriers"] += 1
                return None
            return self._start(oldest_item)
        ahead = set()
        for item, (keys, _) in self.waiting.items():
            if not self._conflict(keys, busy) and not self._conflict(keys, ahead) \
                    and not ("*" in keys and self.running):
                return self._start(item)
            self.stats["deferred_by_conflict"] += 1
            ahead |= keys
        return None

    def _start(self, item):
        keys, _ = self.waiting.pop(item)
        self.running[item] = keys
        self.stats["admitted"] += 1
        return item

    def done(self, item):
        self.running.pop(item, None)


class CommitAuthority:
    """Thread-based executor pool: one kernel (connection) per worker, admission via the scheduler.

    For CPU-heavy benchmarks use process workers instead (see bench/e2_contention.py); the scheduling
    logic is the same AdmissionScheduler.
    """

    def __init__(self, kernel_factory, workers=4, aging_s=2.0):
        self.scheduler = AdmissionScheduler(workers, aging_s)
        self.kernels = [kernel_factory() for _ in range(workers)]
        self.reader = kernel_factory()            # dispatcher reads key sets on its own connection
        self.free = queue.Queue()
        for k in self.kernels:
            self.free.put(k)
        self.lock = threading.Condition()
        self.pending = {}
        self.closed = False
        self.dispatcher = threading.Thread(target=self._dispatch, daemon=True)
        self.dispatcher.start()

    def submit(self, cs_id, principal, idempotency_key=None):
        fut = Future()
        with self.lock:
            keys = self.reader._load_cs(cs_id).get("keyset") or ["*"]
        with self.lock:
            self.pending[cs_id] = (principal, idempotency_key, fut)
            self.scheduler.submit(cs_id, keys)
            self.lock.notify_all()
        return fut

    def _dispatch(self):
        while True:
            with self.lock:
                item = None
                while not self.closed:
                    item = self.scheduler.next_runnable() if not self.free.empty() else None
                    if item:
                        break
                    self.lock.wait(timeout=0.05)
                if self.closed:
                    return
                principal, key, fut = self.pending.pop(item)
            kernel = self.free.get()
            threading.Thread(target=self._run, args=(kernel, item, principal, key, fut), daemon=True).start()

    def _run(self, kernel, cs_id, principal, key, fut):
        try:
            fut.set_result(kernel.commit(cs_id, principal, key))
        except Exception as e:  # surfaced to the caller
            fut.set_exception(e)
        finally:
            self.free.put(kernel)
            with self.lock:
                self.scheduler.done(cs_id)
                self.lock.notify_all()

    def close(self):
        with self.lock:
            self.closed = True
            self.lock.notify_all()
        self.dispatcher.join(timeout=5)
        for k in self.kernels + [self.reader]:
            k.close()
