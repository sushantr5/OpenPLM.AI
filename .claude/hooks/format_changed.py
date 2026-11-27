# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""PostToolUse hook: fast checks on the file Claude just edited (OpenPLM.AI).

Exit 0 -> fine. Exit 2 -> problems; stderr goes back to Claude so it fixes them right away.
  .py             -> compiles (no bytecode written)
  .js .mjs        -> node --check as an ES module (web/ is ES modules with no build step)
  .json           -> parses
  .yml .yaml      -> parses, if PyYAML is installed
  new source file -> starts with the licence header (CLAUDE.md, CONTRIBUTING.md)
Tests run in the Stop hook (verify_before_stop.py).
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.abspath(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
HEADER = "SPDX-License-Identifier: AGPL-3.0-only"
HEADER_EXT = (".py", ".js", ".mjs", ".css", ".html")
NO_HEADER_DIRS = ("cad/fixtures/", "docs/", "evals/", "engine/demo/", "engine/bench/results/")


def rel(path: str) -> str | None:
    try:
        r = os.path.relpath(path, ROOT).replace("\\", "/")
    except ValueError:            # another drive
        return None
    return None if r.startswith("../") else r


def is_tracked(r: str) -> bool:
    res = subprocess.run(["git", "ls-files", "--error-unmatch", r], cwd=ROOT, capture_output=True)
    return res.returncode == 0


def check_syntax(path: str, ext: str) -> str | None:
    if ext == ".py":
        try:
            with open(path, encoding="utf-8-sig") as f:
                compile(f.read(), path, "exec", dont_inherit=True)
        except (SyntaxError, ValueError) as exc:
            return f"Python does not compile: {exc}"
        return None
    if ext == ".json":
        try:
            with open(path, encoding="utf-8-sig") as f:
                json.load(f)
        except (ValueError, UnicodeDecodeError) as exc:
            return f"JSON does not parse: {exc}"
        return None
    if ext in (".yml", ".yaml"):
        try:
            import yaml
        except ImportError:
            return None
        try:
            with open(path, encoding="utf-8") as f:
                yaml.safe_load(f)
        except yaml.YAMLError as exc:
            return f"YAML does not parse: {exc}"
        return None
    if ext in (".js", ".mjs"):
        node = shutil.which("node")
        if not node:
            return None
        # check as an ES module whatever the extension: copy to a temporary .mjs
        with tempfile.TemporaryDirectory() as tmp:
            probe = os.path.join(tmp, "probe.mjs")
            shutil.copyfile(path, probe)
            try:
                res = subprocess.run([node, "--check", probe], capture_output=True, text=True, timeout=30)
            except subprocess.TimeoutExpired:
                return None
        if res.returncode != 0:
            return "JavaScript does not parse:\n" + (res.stderr or res.stdout).replace(probe, path)
    return None


def check_header(path: str, ext: str) -> str | None:
    r = rel(path)
    if r is None or ext not in HEADER_EXT or r.startswith(NO_HEADER_DIRS) or is_tracked(r):
        return None               # only new source files; the existing ones are handled by tools/
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        head = "".join(f.readline() for _ in range(3))
    if HEADER not in head:
        return ("New source file without the licence header. Start it with (comment style of the language):\n"
                "  SPDX-License-Identifier: AGPL-3.0-only\n"
                "  Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.")
    return None


def main() -> int:
    data = json.load(sys.stdin)
    path = (data.get("tool_input") or {}).get("file_path")
    if not path or not os.path.isfile(path):
        return 0
    path = os.path.abspath(path)
    ext = os.path.splitext(path)[1].lower()
    problems = [p for p in (check_syntax(path, ext), check_header(path, ext)) if p]
    if problems:
        print(f"Problem in the file you just edited ({path}):\n" + "\n".join(problems)[-4000:], file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
