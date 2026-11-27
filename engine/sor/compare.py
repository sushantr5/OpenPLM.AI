# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Compare one structure under two configuration contexts, e.g. "as built last year" vs "today" (doc 14).

Each side is a full configuration context: view, selection (WORKING / RELEASED), unit and/or date effectivity,
and a point on the record's timeline (`csn` or `as_of`). Both sides are resolved by `Kernel.resolve` under the
caller's own read permissions, so a line the caller may not see is absent from both sides and can never show up
as an addition, a removal or a count. The result is deterministic: same inputs and same record → same hash.
"""
from .errors import InvalidRequest
from .hashing import h

CONTEXT_KEYS = ("view", "selection", "unit", "date", "as_of", "csn")
LINE_PROPS = ("name", "material", "mass", "cost", "thickness_mm", "plant", "labels")
MODES = ("lines", "totals")


def _resolve(k, principal, ref, ctx):
    if not isinstance(ctx, dict):
        raise InvalidRequest("each side of a compare is a context object")
    unknown = sorted(set(ctx) - set(CONTEXT_KEYS))
    if unknown:
        raise InvalidRequest(f"unknown context keys {unknown}; allowed: {list(CONTEXT_KEYS)}")
    return k.resolve(principal, ref, ctx.get("view", "engineering"), ctx.get("selection", "WORKING"),
                     ctx.get("unit"), csn=ctx.get("csn"), date=ctx.get("date"), as_of=ctx.get("as_of"))


def _key(node):
    pn = node.get("part_number")
    return node["id"] if pn in (None, "[redacted]") else str(pn)


def flatten(tree):
    """Multi-level lines keyed by the part-number path from the root; repeated lines on one path are summed."""
    lines = {}

    def walk(node, path):
        for c in node["children"]:
            p = path + (_key(c),)
            line = lines.setdefault("/".join(p), {"part_number": c.get("part_number"), "qty": 0, "stations": set(),
                                                  "pinned": c.get("pinned"),
                                                  "props": {k: c.get(k) for k in LINE_PROPS if k in c}})
            line["qty"] += c["qty"]
            if c.get("station") is not None:
                line["stations"].add(c["station"])
            walk(c, p)

    walk(tree, (_key(tree),))
    for line in lines.values():
        line["stations"] = sorted(line["stations"])
    return lines


def totals(tree):
    """Rolled-up quantity per part (quantities multiplied down the tree), the 'how many in one product' view."""
    out = {}

    def walk(node, factor):
        for c in node["children"]:
            q = factor * c["qty"]
            row = out.setdefault(_key(c), {"part_number": c.get("part_number"), "qty": 0})
            row["qty"] += q
            walk(c, q)

    walk(tree, 1)
    return out


def _diff(left, right, fields):
    added = [{"key": key, **right[key]} for key in sorted(set(right) - set(left))]
    removed = [{"key": key, **left[key]} for key in sorted(set(left) - set(right))]
    changed, unchanged = [], 0
    for key in sorted(set(left) & set(right)):
        delta = {f: [left[key].get(f), right[key].get(f)] for f in fields if left[key].get(f) != right[key].get(f)}
        lp, rp = left[key].get("props", {}), right[key].get("props", {})
        if lp != rp:
            delta["props"] = {p: [lp.get(p), rp.get(p)] for p in sorted(set(lp) | set(rp)) if lp.get(p) != rp.get(p)}
        if delta:
            changed.append({"key": key, "part_number": right[key].get("part_number"), "changes": delta})
        else:
            unchanged += 1
    return added, removed, changed, unchanged


def compare_structures(k, principal, ref, left, right, mode="lines"):
    """Diff `ref` between two configuration contexts. mode 'lines': multi-level, by part-number path, with
    quantity, stations, pinned release and line properties; mode 'totals': rolled-up quantity per part."""
    if mode not in MODES:
        raise InvalidRequest(f"mode must be one of {list(MODES)}")
    a, b = _resolve(k, principal, ref, left), _resolve(k, principal, ref, right)
    if mode == "lines":
        added, removed, changed, unchanged = _diff(flatten(a["tree"]), flatten(b["tree"]),
                                                   ("qty", "stations", "pinned"))
    else:
        added, removed, changed, unchanged = _diff(totals(a["tree"]), totals(b["tree"]), ("qty",))

    def ctx(side, res):
        return {**{key: side.get(key) for key in CONTEXT_KEYS if side.get(key) is not None}, "resolved_csn": res["csn"]}

    out = {"root": a["root"], "mode": mode, "left": ctx(left, a), "right": ctx(right, b),
           "added": added, "removed": removed, "changed": changed, "unchanged": unchanged,
           "summary": {"added": len(added), "removed": len(removed), "changed": len(changed), "unchanged": unchanged}}
    out["compare_hash"] = h("compare", {key: out[key] for key in ("root", "mode", "left", "right", "added", "removed",
                                                                   "changed", "unchanged")})
    return out
