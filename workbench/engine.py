"""Locate and load the system-of-record engine.

The workbench is a separate project: it never copies engine code. It imports the engine's `sor` package from
`SOR_ENGINE` (the engine's `prototype/` folder) or, by default, from the sibling research workspace.
"""
import os
import sys

DEFAULT = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                       "System of Record", "prototype")


def load(path=None):
    """Put the engine on the import path and return its root folder."""
    root = os.path.abspath(path or os.environ.get("SOR_ENGINE") or DEFAULT)
    if not os.path.isfile(os.path.join(root, "sor", "kernel.py")):
        raise SystemExit(f"engine not found at {root}: set SOR_ENGINE to the engine's prototype/ folder")
    if root not in sys.path:
        sys.path.insert(0, root)
    return root
