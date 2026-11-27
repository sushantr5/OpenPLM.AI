# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Requirement traceability: docs/specs/*.md <-> tests.

    python .github/scripts/traceability.py            fail on broken links, report gaps
    python .github/scripts/traceability.py --strict   gaps fail too
    python .github/scripts/traceability.py --matrix   print requirement -> status -> tests

Tests: Python test functions in tests/ and engine/tests/ (IDs in the docstring, e.g. "[WB-SEC-04] ..."), and
node:test cases in tests/js/*.mjs (IDs in the test name, e.g. test("[WB-SEC-08] ...")). A "Verified by" entry is
`path::function_name` for Python and `path::test name` for JavaScript (no commas in the name).

Broken links (always fail): a "Verified by" test that does not exist, a test naming an unknown ID,
an ID defined twice, a block without a valid Status or Priority.
Gaps (reported; fail with --strict): a must requirement that is built (its code merged) without a test, or one
marked verified without a test. "approved" without a test is expected: it is not built yet.
Standard library only; runs from the repository root.
"""
import ast
import glob
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SPEC_GLOB = os.path.join(ROOT, "docs", "specs", "*.md")
TEST_GLOBS = ("tests/test_*.py", "engine/tests/test_*.py")
JS_TEST_GLOB = "tests/js/*.mjs"
JS_TEST_RX = re.compile(r"""\btest\(\s*(["'`])(.+?)\1""")
STATUSES = {"proposed", "approved", "built", "verified", "retired"}
PRIORITIES = {"must", "should", "could"}
HEAD_RX = re.compile(r"^###\s+([A-Z]{2,5}(?:-[A-Z]{2,5})?-\d{2,3})\s+[—-]\s+(.+)$")
ID_RX = re.compile(r"\[([A-Z]{2,5}(?:-[A-Z]{2,5})?-\d{2,3})\]")


def parse_specs():
    reqs, problems = {}, []
    for path in sorted(glob.glob(SPEC_GLOB)):
        if os.path.basename(path).upper() == "README.MD":
            continue
        rel = os.path.relpath(path, ROOT).replace("\\", "/")
        block = None
        in_fence = False
        for no, line in enumerate(open(path, encoding="utf-8").read().splitlines(), 1):
            if line.startswith("```"):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            m = HEAD_RX.match(line)
            if m:
                rid = m.group(1)
                if rid in reqs:
                    problems.append(f"{rel}:{no}: {rid} is defined twice (also {reqs[rid]['where']})")
                block = reqs[rid] = {"id": rid, "title": m.group(2).strip(), "where": f"{rel}:{no}",
                                     "status": None, "priority": None, "tests": [], "_vb": False}
                continue
            if block is None:
                continue
            if line.startswith("#"):
                block = None
                continue
            if line.startswith("Status:"):
                fields = dict(part.strip().split(":", 1) for part in line.split("·") if ":" in part)
                block["status"] = fields.get("Status", "").strip().lower()
                block["priority"] = fields.get("Priority", "").strip().lower()
                block["_vb"] = False
            elif line.startswith("Verified by:"):
                block["_vb"] = True
                block["tests"] += _tests_in(line.split(":", 1)[1])
            elif block["_vb"] and line.strip():
                block["tests"] += _tests_in(line)
            elif not line.strip():
                block["_vb"] = False
    for r in reqs.values():
        if r["status"] not in STATUSES:
            problems.append(f"{r['where']}: {r['id']} has no valid Status ({' / '.join(sorted(STATUSES))})")
        if r["priority"] not in PRIORITIES:
            problems.append(f"{r['where']}: {r['id']} has no valid Priority (must / should / could)")
    return reqs, problems


def _tests_in(text):
    return [t.strip() for t in text.split(",") if t.strip() and t.strip() not in ("—", "-", "none")]


def collect_tests():
    """{"path::name": [requirement IDs named in its docstring]} for every test function."""
    out = {}
    for pattern in TEST_GLOBS:
        for path in sorted(glob.glob(os.path.join(ROOT, pattern))):
            rel = os.path.relpath(path, ROOT).replace("\\", "/")
            tree = ast.parse(open(path, encoding="utf-8-sig").read(), rel)
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                    out[f"{rel}::{node.name}"] = ID_RX.findall(ast.get_docstring(node) or "")
    for path in sorted(glob.glob(os.path.join(ROOT, JS_TEST_GLOB))):
        rel = os.path.relpath(path, ROOT).replace("\\", "/")
        for m in JS_TEST_RX.finditer(open(path, encoding="utf-8-sig").read()):
            out[f"{rel}::{m.group(2)}"] = ID_RX.findall(m.group(2))
    return out


def main(argv):
    strict, matrix = "--strict" in argv, "--matrix" in argv
    reqs, broken = parse_specs()
    tests = collect_tests()
    tagged = {}
    for test, ids in tests.items():
        for rid in ids:
            if rid not in reqs:
                broken.append(f"{test}: names {rid}, which no spec defines")
            tagged.setdefault(rid, []).append(test)
    for r in reqs.values():
        for t in r["tests"]:
            if t not in tests:
                broken.append(f"{r['where']}: {r['id']} is verified by {t}, which does not exist")
    gaps = []
    for r in reqs.values():
        proven = set(r["tests"]) | set(tagged.get(r["id"], []))
        r["all_tests"] = sorted(proven)
        if r["status"] == "verified" and not proven:
            gaps.append(f"{r['id']} is 'verified' but no test proves it ({r['where']})")
        elif r["priority"] == "must" and r["status"] == "built" and not proven:
            gaps.append(f"{r['id']} ({r['status']}, must) has no test yet ({r['where']})")
    if matrix:
        print(f"{'ID':<12} {'Status':<9} {'Prio':<6} Tests")
        for r in sorted(reqs.values(), key=lambda x: x["id"]):
            print(f"{r['id']:<12} {r['status'] or '?':<9} {r['priority'] or '?':<6} "
                  f"{', '.join(t.split('::')[-1] for t in r['all_tests']) or '-'}")
    counts = {}
    for r in reqs.values():
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    print(f"{len(reqs)} requirements ({', '.join(f'{v} {k}' for k, v in sorted(counts.items(), key=str))}); "
          f"{len(tests)} tests; {len(broken)} broken link(s); {len(gaps)} gap(s)")
    for b in broken:
        print("BROKEN:", b)
    for g in gaps:
        print("GAP:", g)
    return 1 if broken or (strict and gaps) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
