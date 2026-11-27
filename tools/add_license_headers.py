# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Add the SPDX license header to source files that lack it.

    python tools/add_license_headers.py [folder ...]          default: this repository (engine/ excluded: it is synced)
    python tools/add_license_headers.py --check [folder ...]  exit 1 if a source file lacks the header
"""
import os
import sys

SPDX = "SPDX-License-Identifier: AGPL-3.0-only"
NOTICE = "Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md."
STYLES = {".py": ("# ", ""), ".js": ("// ", ""), ".mjs": ("// ", ""), ".css": ("/* ", " */"), ".html": ("<!-- ", " -->")}
SKIP_DIRS = {".git", "__pycache__", "data", "cad", "engine", "runs", "node_modules"}
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def header(ext, nl):
    a, b = STYLES[ext]
    return f"{a}{SPDX}{b}{nl}{a}{NOTICE}{b}{nl}"


def with_header(text, ext):
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)
    at = 0
    if ext == ".py":                       # keep a shebang and an encoding line first
        while at < len(lines) and at < 2 and (lines[at].startswith("#!") or "coding" in lines[at] and lines[at].startswith("#")):
            at += 1
    elif ext == ".html" and lines and lines[0].lower().startswith("<!doctype"):
        at = 1
    return "".join(lines[:at]) + header(ext, nl) + "".join(lines[at:])


def sources(roots):
    for root in roots:
        for d, dirs, files in os.walk(root):
            skip = SKIP_DIRS if os.path.abspath(d) == HERE else {".git", "__pycache__", "runs", "node_modules"}
            dirs[:] = [x for x in dirs if x not in skip]
            for f in files:
                ext = os.path.splitext(f)[1]
                if ext in STYLES:
                    yield os.path.join(d, f), ext


def main():
    args = sys.argv[1:]
    check = "--check" in args
    roots = [a for a in args if a != "--check"] or [HERE]
    missing = []
    for path, ext in sources(roots):
        text = open(path, encoding="utf-8", newline="").read()
        if SPDX in text[:400]:
            continue
        missing.append(path)
        if not check:
            open(path, "w", encoding="utf-8", newline="").write(with_header(text, ext))
    for p in missing:
        print(("missing: " if check else "added: ") + os.path.relpath(p, os.getcwd()))
    if check and missing:
        sys.exit(1)


if __name__ == "__main__":
    main()
