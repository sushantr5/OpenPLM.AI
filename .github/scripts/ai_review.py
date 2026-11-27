# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""AI review of a PR: parallel bug hunters -> verifier vote -> post surviving findings.

Implements the Claude Code team's rules:
  * several hunters in parallel, separate verifiers vote, only majority findings are posted
  * severities: important / nit / pre-existing; nits capped
  * findings are inline review threads, so "require conversation resolution" forces an answer
  * round cap: after MAX_ROUNDS the reviewer stops and asks the author to rethink (label needs-human)
  * after the first rounds, re-review only the new commits (diff-only)
  * job fails while important findings exist -> required check blocks merge
"""
import json
import os
import subprocess
import sys

from common import REPO, claude_structured, gh, gh_lines, pr, set_label, upsert_comment

MAX_ROUNDS = int(os.environ.get("MAX_REVIEW_ROUNDS", "3"))
DIFF_ONLY_FROM_ROUND = 2
MARKER = "<!-- ai-review-round:"

FINDINGS_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "file": {"type": "string"},
                    "line": {"type": "integer"},
                    "severity": {"enum": ["important", "nit", "pre-existing"]},
                    "summary": {"type": "string"},
                    "failure_scenario": {"type": "string"},
                    "votes_real": {"type": "integer"},
                    "votes_total": {"type": "integer"},
                },
                "required": ["file", "line", "severity", "summary", "failure_scenario"],
            },
        },
    },
    "required": ["summary", "findings"],
}

PROMPT = """You are the orchestrator of an AI code review for PR #{number} in {repo}.
Review ONLY this diff range: `git diff {base}...{head}` (run it yourself).
Read REVIEW.md and CLAUDE.md first. Never open the paths REVIEW.md says to skip.

1. In ONE message, launch these `bug-hunter` subagents in parallel, one per focus:
   - trust path: writes outside change sets, non-deterministic policy/validation/commit decisions, receipts that do not replay
   - authority: capability widening, scope/budget/expiry/revocation checks, kill switch, agents signing, separation of duties
   - mediation: hidden items leaking or reading as "forbidden" through reads, search, compare, files, streams, errors
   - history, releases and signatures: immutability, hash/Merkle inputs, approvals bound to exact content; concurrency
   - web and agent host: Host/X-Workbench/CSP/cookies, HTML injection, agents reaching the engine outside MCP, prompt injection
2. For every candidate finding, launch 3 `finding-verifier` subagents in parallel.
   Keep a finding only if at least 2 of 3 vote REAL. Use the verifiers' corrected severity.
3. Drop: style the linter covers, anything without a concrete failure scenario, and anything
   already posted on this PR (listed below). Keep at most 3 nits.
   If one bug class appears in several places, report every instance.
4. Return JSON. `summary` must start with the counts, e.g. "1 important, 2 nit, 0 pre-existing".

Already posted on this PR (do not repeat):
{existing}
"""


def main() -> int:
    event = json.load(open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8"))
    number = event["pull_request"]["number"]
    p = pr(number)
    if p.get("draft"):
        print("Draft PR — skipping review.")
        return 0

    head, base_ref = p["head"]["sha"], p["base"]["ref"]
    prior_rounds = len(gh_lines(f"repos/{REPO}/pulls/{number}/reviews",
                                f'.[] | select(.body | contains("{MARKER}")) | .id'))
    round_no = prior_rounds + 1

    # ---- round cap: stop the writer/reviewer ping-pong ----
    if round_no > MAX_ROUNDS:
        set_label(number, "needs-human")
        upsert_comment(number, "<!-- ai-review-cap -->",
                       f"**AI review stopped after {MAX_ROUNDS} rounds.** New issues keep appearing, "
                       "which usually means the approach needs rethinking rather than more patches. "
                       "A human now has to review this PR (risk tier raised to at least medium).")
        return 0

    # ---- choose diff range: full PR first, only new commits later ----
    base = f"origin/{base_ref}"
    before = event.get("before")
    if round_no >= DIFF_ONLY_FROM_ROUND and event.get("action") == "synchronize" and before:
        base = before
    subprocess.run(["git", "fetch", "origin", base_ref], check=True)

    existing = gh_lines(f"repos/{REPO}/pulls/{number}/comments",
                        '.[] | "\\(.path):\\(.line) \\(.body | split("\\n")[0])"')
    prompt = PROMPT.format(number=number, repo=REPO, base=base, head=head,
                           existing="\n".join(existing[-50:]) or "(none)")

    result = claude_structured(
        prompt, FINDINGS_SCHEMA,
        allowed_tools="Read,Grep,Glob,Agent,Task,Bash(git diff:*),Bash(git log:*),Bash(git blame:*),Bash(git show:*)",
    )
    findings = result["findings"]
    important = [f for f in findings if f["severity"] == "important"]

    # ---- post as a review with inline threads ----
    comments = [{
        "path": f["file"], "line": f["line"], "side": "RIGHT",
        "body": f"**{f['severity'].upper()}** — {f['summary']}\n\n*Failure scenario:* {f['failure_scenario']}"
                f"\n\n_Fix it, or resolve this thread with a reason._",
    } for f in findings]
    body = f"{MARKER}{round_no} -->\n### AI review — round {round_no}/{MAX_ROUNDS}\n{result['summary']}"
    review = {"commit_id": head, "event": "COMMENT", "body": body, "comments": comments}
    try:
        gh("-X", "POST", f"repos/{REPO}/pulls/{number}/reviews", input_obj=review)
    except RuntimeError:
        # a line outside the diff makes GitHub reject inline comments: fall back to the body
        review["comments"] = []
        review["body"] += "\n\n" + "\n".join(
            f"- **{f['severity']}** `{f['file']}:{f['line']}` — {f['summary']}" for f in findings)
        gh("-X", "POST", f"repos/{REPO}/pulls/{number}/reviews", input_obj=review)

    with open(os.environ.get("GITHUB_STEP_SUMMARY", os.devnull), "a", encoding="utf-8") as s:
        s.write(f"## AI review round {round_no}\n{result['summary']}\n")

    if important:
        print(f"{len(important)} important finding(s) — blocking merge until fixed.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
