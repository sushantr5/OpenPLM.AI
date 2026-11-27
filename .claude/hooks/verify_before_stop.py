# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Stop hook: Claude may not finish while the code it touched is red (OpenPLM.AI).

  --baseline (SessionStart): remember HEAD, the dirty files' contents and whether engine/ matched the research
                             workspace, so work that was already there is not blamed on this session.
  (Stop):                    files changed since the baseline pick the checks:
    engine/                               -> engine tests (~20 s); engine/ still matches the research workspace
    workbench/ agenthost/ connectors/ web/ tests/*.py -> workbench + agent host tests (~12 s)
    web/ tests/js/                        -> node --test tests/js/*.mjs
    docs/specs/ or any test               -> requirement traceability (broken links fail; gaps are reported)
Exit 2 blocks the stop and feeds the failure back to Claude. If it already blocked once
(stop_hook_active), let it stop: Claude must then report the failure instead of claiming success.
"""
import glob
import hashlib
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.abspath(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
PY = sys.executable or "python"
UPSTREAM = os.path.join(os.path.dirname(ROOT), "System of Record", "prototype")

ENGINE = ("engine tests", "engine", [PY, "-m", "unittest", "discover", "-s", "tests", "-p", "test_*.py"])
APP = ("workbench and agent host tests", ".", [PY, "-m", "unittest", "discover", "-s", "tests", "-p", "test_*.py"])
WEB = ("web helper tests", ".", None)          # argv built at run time (glob)
TRACE = ("requirement traceability", ".", [PY, ".github/scripts/traceability.py"])


def suites_for(p: str) -> list:
    p = p.replace("\\", "/")
    out = []
    if p.startswith("engine/") and p.endswith(".py"):
        out.append(ENGINE)
    if p.startswith(("workbench/", "agenthost/", "connectors/")) or (p.startswith("tests/") and p.endswith(".py")):
        out.append(APP)
    if p.startswith("web/"):
        out += [APP, WEB]           # the API tests serve web/ (CSP, static confinement)
    if p.startswith("tests/js/"):
        out.append(WEB)
    if p.startswith("docs/specs/") or "/tests/" in "/" + p:
        out.append(TRACE)
    return out


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                          errors="replace").stdout


def dirty() -> dict:
    out = {}
    for line in git("status", "--porcelain", "-uall").splitlines():
        if len(line) <= 3:
            continue
        p = line[3:].split(" -> ")[-1].strip().strip('"')
        full = os.path.join(ROOT, p)
        if os.path.isfile(full):
            with open(full, "rb") as f:
                out[p] = hashlib.sha1(f.read()).hexdigest()
        else:
            out[p] = "-"
    return out


def engine_in_sync() -> bool | None:
    """None when the research workspace is not beside this repository (GitHub Actions, other machines)."""
    if not os.path.isdir(UPSTREAM):
        return None
    res = subprocess.run([PY, "tools/sync_engine.py", "--check", "--source", UPSTREAM], cwd=ROOT,
                         capture_output=True, text=True)
    return res.returncode == 0


def state_file(session_id: str) -> str:
    key = hashlib.sha1(f"{os.path.normcase(ROOT)}|{session_id}".encode()).hexdigest()[:16]
    return os.path.join(tempfile.gettempdir(), "claude-openplm-hooks", key + ".json")


def save_baseline(session_id: str) -> None:
    path = state_file(session_id)
    if os.path.exists(path):        # resumed or compacted session: keep the first baseline
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"head": git("rev-parse", "HEAD").strip(), "dirty": dirty(), "engine_sync": engine_in_sync()}, f)


def load_baseline(session_id: str) -> dict | None:
    try:
        with open(state_file(session_id), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def changed_since(base: dict | None) -> list:
    now = dirty()
    if base is None:
        return sorted(now)          # no baseline: everything uncommitted counts
    changed = {p for p, h in now.items() if base["dirty"].get(p) != h}
    changed |= {p for p in base["dirty"] if p not in now}
    if base.get("head"):
        changed |= set(git("diff", "--name-only", base["head"], "HEAD").split())
    return sorted(changed)


def fail(what: str, out: str) -> int:
    print(f"Verification failed: {what}\n{out[-4000:]}\n"
          "Fix this before finishing, or tell the user exactly what is still failing.", file=sys.stderr)
    return 2


def main() -> int:
    data = json.load(sys.stdin)
    session_id = str(data.get("session_id") or "none")
    if "--baseline" in sys.argv:
        save_baseline(session_id)
        return 0
    if data.get("stop_hook_active"):
        return 0
    base = load_baseline(session_id)
    changed = changed_since(base)
    suites = []
    for p in changed:
        for s in suites_for(p):
            if s not in suites:
                suites.append(s)
    for name, cwd, argv in suites:
        if argv is None:
            files = sorted(glob.glob(os.path.join(ROOT, "tests", "js", "*.mjs")))
            if not files:
                continue
            argv = ["node", "--test", *files]
        res = subprocess.run(argv, cwd=os.path.join(ROOT, cwd), capture_output=True, text=True, encoding="utf-8",
                             errors="replace", shell=(os.name == "nt" and argv[0] == "node"))
        if res.returncode != 0:
            return fail(f"{name}: `{' '.join(os.path.basename(a) if a == PY else a for a in argv)}`",
                        res.stdout + res.stderr)
    if any(p.startswith("engine/") for p in changed) and (base or {}).get("engine_sync") is True \
            and engine_in_sync() is False:
        return fail("engine/ no longer matches the research workspace (`python tools/sync_engine.py --check`)",
                    "engine/ is a snapshot. Tell the user which engine files changed so they are applied in "
                    "'../System of Record/prototype', or make the change there and run `python tools/sync_engine.py`. "
                    "Do not copy files into the research workspace yourself unless the user asks.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
