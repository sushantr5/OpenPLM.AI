# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Copy the engine into this repository's `engine/` folder, or check that the copy is current.

The engine is developed in the research workspace (`../System of Record/prototype`). `engine/` is a snapshot of it,
so a clone of this repository runs without that workspace. Databases, benchmark runs, logs and caches are left out.

    python tools/sync_engine.py [--source <prototype folder>]          copy
    python tools/sync_engine.py --check [--source <prototype folder>]  exit 1 if engine/ differs from the source
"""
import argparse
import filecmp
import os
import shutil
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGET = os.path.join(HERE, "engine")
DEFAULT_SOURCE = os.path.join(os.path.dirname(HERE), "System of Record", "prototype")
SKIP_DIRS = {"__pycache__", "runs"}
SKIP_EXT = (".db", ".db-wal", ".db-shm", ".db.erp.json", ".pyc", ".log")


def wanted(source):
    """Relative paths of the source files that belong in the snapshot."""
    out = set()
    for root, dirs, files in os.walk(source):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for f in files:
            if not f.endswith(SKIP_EXT):
                out.add(os.path.relpath(os.path.join(root, f), source))
    return out


def present():
    out = set()
    for root, dirs, files in os.walk(TARGET):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        out.update(os.path.relpath(os.path.join(root, f), TARGET) for f in files if not f.endswith(".pyc"))
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--source", default=os.environ.get("SOR_ENGINE_SOURCE") or DEFAULT_SOURCE)
    p.add_argument("--check", action="store_true")
    a = p.parse_args()
    if not os.path.isfile(os.path.join(a.source, "sor", "kernel.py")):
        sys.exit(f"no engine at {a.source}")
    src, dst = wanted(a.source), present()
    changed = sorted(f for f in src & dst if not filecmp.cmp(os.path.join(a.source, f), os.path.join(TARGET, f), False))
    added, removed = sorted(src - dst), sorted(dst - src)
    if a.check:
        for label, files in (("changed", changed), ("missing", added), ("extra", removed)):
            for f in files:
                print(f"{label}: {f}")
        sys.exit(1 if changed or added or removed else 0)
    for f in changed + added:
        os.makedirs(os.path.dirname(os.path.join(TARGET, f)), exist_ok=True)
        shutil.copy2(os.path.join(a.source, f), os.path.join(TARGET, f))
    for f in removed:
        os.remove(os.path.join(TARGET, f))
    print(f"engine/: {len(added)} added, {len(changed)} updated, {len(removed)} removed ({len(src)} files)")


if __name__ == "__main__":
    main()
