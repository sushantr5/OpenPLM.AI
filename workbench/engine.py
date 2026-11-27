# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Locate and load the system-of-record engine.

The engine is developed in the research workspace; `engine/` in this repository is a snapshot of it
(`tools/sync_engine.py` refreshes it). The workbench imports the engine's `sor` package from, in order:
`SOR_ENGINE` (an engine `prototype/` folder), the sibling research workspace when it exists, or `engine/`.
"""
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKSPACE = os.path.join(os.path.dirname(REPO), "System of Record", "prototype")
BUNDLED = os.path.join(REPO, "engine")


def _is_engine(root):
    return os.path.isfile(os.path.join(root, "sor", "kernel.py"))


def load(path=None):
    """Put the engine on the import path and return its root folder."""
    chosen = path or os.environ.get("SOR_ENGINE")
    root = os.path.abspath(chosen or next((r for r in (WORKSPACE, BUNDLED) if _is_engine(r)), BUNDLED))
    if not _is_engine(root):
        raise SystemExit(f"engine not found at {root}: set SOR_ENGINE to the engine's prototype/ folder")
    if root not in sys.path:
        sys.path.insert(0, root)
    return root
