# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Every tracked source file starts with the licence header (CONTRIBUTING.md).

    python .github/scripts/check_headers.py            all tracked .py .js .mjs .css .html files
    python .github/scripts/check_headers.py --base REF only files added since REF (pull requests)

The header must be in the first three lines (after a shebang or doctype, if any). Exit 1 lists the files without it.
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HEADER = "SPDX-License-Identifier: AGPL-3.0-only"
EXT = (".py", ".js", ".mjs", ".css", ".html")
SKIP = ("cad/fixtures/", "docs/", "evals/", "engine/demo/", "engine/bench/results/")


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split("\n")


def main(argv):
    if "--base" in argv:
        base = argv[argv.index("--base") + 1]
        files = git("diff", "--name-only", "--diff-filter=A", f"{base}...HEAD")
    else:
        files = git("ls-files")
    missing = []
    for f in files:
        if not f.endswith(EXT) or f.startswith(SKIP) or not os.path.isfile(os.path.join(ROOT, f)):
            continue
        with open(os.path.join(ROOT, f), encoding="utf-8-sig", errors="replace") as fh:
            head = "".join(fh.readline() for _ in range(4))
        if HEADER not in head:
            missing.append(f)
    for f in missing:
        print("MISSING HEADER:", f)
    print(f"{len(missing)} file(s) without the licence header")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
