# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Integration edge (05 §10): outbox relay, simulated ERP adapter, reconciliation.

SoR truth is never gated on ERP availability: readiness is a pre-commit obligation with a validity window,
delivery is post-commit and at-least-once, and the ERP consumer de-duplicates by release Merkle root.
"""
import json

from .hashing import canon


class SimulatedERP:
    def __init__(self, now):
        self.now = now
        self.available = True
        self.received = {}
        self.boms = {}
        self.effects = 0

    def check_ready(self, cs_id):
        if not self.available:
            raise ConnectionError("ERP unavailable")
        return {"ok": True, "erp_version": "erp-2026.10", "valid_until": self.now() + 4 * 3600}

    def deliver(self, event):
        if not self.available:
            raise ConnectionError("ERP unavailable")
        key = event["merkle_root"]
        if key in self.received:
            return "duplicate"          # idempotent consumer: no second effect
        self.received[key] = event
        self.boms[event["tag"]] = event["merkle_root"]
        self.effects += 1
        return "applied"


class OutboxRelay:
    def __init__(self, kernel, erp):
        self.k = kernel
        self.erp = erp

    def run_once(self):
        self.k.anchor_pending()
        stats = {"delivered": 0, "failed": 0, "waiting_anchor": 0}
        rows = self.k.db.execute(
            "SELECT id, csn, event, payload FROM outbox WHERE delivered=0 ORDER BY id").fetchall()
        for oid, csn, event, payload in rows:
            if event == "ReleasePublished":
                if not self.k.is_anchored(csn):          # anchor-before-publish (I-51)
                    stats["waiting_anchor"] += 1
                    continue
                try:
                    self.erp.deliver(json.loads(payload))
                except ConnectionError:
                    self.k.db.execute("UPDATE outbox SET attempts=attempts+1 WHERE id=?", (oid,))
                    stats["failed"] += 1
                    continue
            self.k.db.execute("UPDATE outbox SET delivered=1 WHERE id=?", (oid,))
            stats["delivered"] += 1
        return stats

    def redeliver_all(self):
        """Simulate an ambiguous acknowledgement: deliver every release event again."""
        out = []
        for (payload,) in self.k.db.execute("SELECT payload FROM outbox WHERE event='ReleasePublished'").fetchall():
            out.append(self.erp.deliver(json.loads(payload)))
        return out

    def reconcile(self):
        findings = []
        for tag, root in sorted(self.erp.boms.items()):
            rel = self.k.release_row(tag)
            if rel is None or rel["merkle_root"] != root:
                findings.append({"finding": "erp_drift", "tag": tag, "erp": root,
                                 "sor": rel["merkle_root"] if rel else None})
        return findings


def state_dump(erp):
    return canon({"received": sorted(erp.received), "boms": erp.boms, "effects": erp.effects})
