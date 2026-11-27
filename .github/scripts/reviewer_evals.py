# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Score the AI reviewer against past incidents (and known-clean PRs), every night.

Each case is evals/reviewer-cases/<name>.json:
  {
    "base": "<sha before the change>",
    "head": "<sha of the change that caused the incident>",
    "expected": [{"file": "src/cache/key.ts", "lines": [40, 55], "what": "tenantId missing from key"}]
  }
Use "expected": [] for a known-clean PR: any important finding there counts as a false alarm.

Score = caught incidents - 0.5 * false alarms. Compared with evals/baseline.json:
if a prompt / model / tool change lowers the score, the job fails and the change is rejected.
"""
import glob
import json
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(__file__))
from ai_review import FINDINGS_SCHEMA, PROMPT  # noqa: E402
from common import claude_structured  # noqa: E402

CASES = sorted(glob.glob("evals/reviewer-cases/*.json"))
BASELINE = "evals/baseline.json"


def run_case(path: str) -> dict:
    case = json.load(open(path, encoding="utf-8"))
    wt = tempfile.mkdtemp(prefix="eval-")
    subprocess.run(["git", "worktree", "add", "--detach", wt, case["head"]], check=True, capture_output=True)
    try:
        result = claude_structured(
            PROMPT.format(number="(eval)", repo="(eval)", base=case["base"], head=case["head"], existing="(none)"),
            FINDINGS_SCHEMA,
            allowed_tools="Read,Grep,Glob,Agent,Task,Bash(git diff:*),Bash(git log:*),Bash(git blame:*),Bash(git show:*)",
            cwd=wt,
        )
    finally:
        subprocess.run(["git", "worktree", "remove", "--force", wt], capture_output=True)
    important = [f for f in result["findings"] if f["severity"] == "important"]
    caught = sum(
        any(f["file"] == e["file"] and e["lines"][0] <= f["line"] <= e["lines"][1] for f in important)
        for e in case["expected"])
    false_alarms = len(important) if not case["expected"] else 0
    return {"case": os.path.basename(path), "expected": len(case["expected"]),
            "caught": caught, "false_alarms": false_alarms}


def main() -> int:
    if not CASES:
        print("No eval cases yet — add one per incident in evals/reviewer-cases/.")
        return 0
    rows = [run_case(c) for c in CASES]
    caught = sum(r["caught"] for r in rows)
    expected = sum(r["expected"] for r in rows)
    alarms = sum(r["false_alarms"] for r in rows)
    score = caught - 0.5 * alarms
    baseline = json.load(open(BASELINE)).get("score", 0) if os.path.exists(BASELINE) else 0

    lines = [f"## Reviewer evals: caught {caught}/{expected}, false alarms {alarms}, "
             f"score {score} (baseline {baseline})", "", "| case | caught | false alarms |", "|---|---|---|"]
    lines += [f"| {r['case']} | {r['caught']}/{r['expected']} | {r['false_alarms']} |" for r in rows]
    report = "\n".join(lines)
    print(report)
    with open(os.environ.get("GITHUB_STEP_SUMMARY", os.devnull), "a", encoding="utf-8") as s:
        s.write(report + "\n")
    json.dump({"score": score, "caught": caught, "expected": expected, "false_alarms": alarms},
              open("evals/latest.json", "w"), indent=2)
    return 1 if score < baseline else 0


if __name__ == "__main__":
    sys.exit(main())
