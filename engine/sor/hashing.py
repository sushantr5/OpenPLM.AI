# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Canonical serialization and hashing used for diffs, approvals, receipts, commits and releases."""
import hashlib
import json


def canon(obj):
    """Deterministic JSON: sorted keys, no whitespace, UTF-8 preserved."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def h(*parts):
    """SHA-256 over the canonical form of each part, separated by a unit separator."""
    m = hashlib.sha256()
    for p in parts:
        m.update(canon(p).encode("utf-8"))
        m.update(b"\x1f")
    return m.hexdigest()


def merkle_root(leaves):
    """Binary Merkle root over sorted leaf hashes (empty tree hashes to h('empty'))."""
    level = sorted(leaves)
    if not level:
        return h("empty")
    while len(level) > 1:
        nxt = []
        for i in range(0, len(level), 2):
            pair = level[i:i + 2]
            nxt.append(h("node", *pair))
        level = nxt
    return level[0]
