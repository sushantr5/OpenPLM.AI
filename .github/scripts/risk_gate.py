# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Risk classifier + approval gate.

  python risk_gate.py classify   # on PR open/push: path rules + Claude -> label risk:<tier>
  python risk_gate.py gate       # on PR events and reviews: enough HUMAN approvals for the tier?

Rules (from the Claude Code team's process):
  * tier is set by the change, not the author; path rules are a floor the AI can only raise
  * low = 0 approvals, but only for trusted authors (everyone else needs 1)
  * medium = 1, high = 2
  * an agent's approval never counts as a human's
  * approvals only count for the current head commit (new push -> re-approve)
  * agent-authored PRs need a "Prompted-by: @human"; that person is accountable and must approve
    any medium/high change
  * solo_mode (one maintainer): the author of a human PR counts as the one human in the loop, but only when
    the author is a trusted maintainer (public repo: a stranger's PR always needs a maintainer's approval)
"""
import json
import os
import re
import subprocess
import sys

from common import (REPO, TIERS, changed_files, claude_structured, gh_lines, labels,
                    load_policy, max_tier, path_tier, pr, set_label, upsert_comment)

RISK_SCHEMA = {
    "type": "object",
    "properties": {
        "tier": {"enum": TIERS},
        "reasons": {"type": "array", "items": {"type": "string"}},
        "rollback": {"type": "string"},
    },
    "required": ["tier", "reasons", "rollback"],
}


def pr_number() -> int:
    event = json.load(open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8"))
    return event["pull_request"]["number"]


def classify(number: int) -> int:
    policy = load_policy()
    p = pr(number)
    files = changed_files(number)
    floor, path_reasons = path_tier(files, policy)
    subprocess.run(["git", "fetch", "origin", p["base"]["ref"]], check=True)

    ai = claude_structured(
        f"Use the risk-assessor subagent instructions in .claude/agents/risk-assessor.md. "
        f"Classify `git diff origin/{p['base']['ref']}...{p['head']['sha']}`. "
        f"The path rules already put this PR at least at '{floor}'.",
        RISK_SCHEMA,
        allowed_tools="Read,Grep,Glob,Bash(git diff:*),Bash(git log:*)",
        max_turns=25,
    )
    tier = max_tier(floor, ai["tier"])
    set_label(number, f"risk:{tier}", remove_prefix="risk:")
    need = policy["approvals_required"][tier]
    upsert_comment(number, "<!-- risk-gate -->",
                   f"### Risk tier: **{tier}** — {need} human approval(s) required\n"
                   f"**Path rules:** {floor}\n" + "".join(f"- {r}\n" for r in path_reasons[:15]) +
                   f"\n**AI assessment:** {ai['tier']}\n" + "".join(f"- {r}\n" for r in ai["reasons"]) +
                   f"\n**Rollback:** {ai['rollback']}")
    return 0


def gate(number: int) -> int:
    policy = load_policy()
    p = pr(number)
    head = p["head"]["sha"]
    author = p["user"]["login"]
    bots = set(policy.get("bot_authors", []))
    trusted = set(policy.get("trusted_authors", []))
    is_bot_pr = p["user"]["type"] == "Bot" or author in bots

    # tier = max(path floor, classifier label, needs-human escalation)
    current = labels(number)
    label_tier = next((l.split(":", 1)[1] for l in current if l.startswith("risk:")), "medium")
    floor, _ = path_tier(changed_files(number), policy)
    tier = max_tier(floor, label_tier, "medium" if "needs-human" in current else "low")

    # latest review per human, counted only if it approves the current head commit.
    # Public repo: anyone can submit a review, so only people with write access (owner, org member, collaborator)
    # or listed maintainers count, for approvals and for change requests alike.
    write_access = {"OWNER", "MEMBER", "COLLABORATOR"}
    latest = {}
    for row in gh_lines(f"repos/{REPO}/pulls/{number}/reviews",
                        '.[] | [.user.login, .user.type, .state, .commit_id, .author_association] | @tsv'):
        login, utype, state, commit, assoc = (row.split("\t") + [""])[:5]
        if utype != "User" or login in bots:
            continue                                   # agent approval never counts
        if assoc not in write_access and login not in trusted:
            continue                                   # a review from someone without write access never counts
        if state in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[login] = (state, commit)
    approvers = {u for u, (s, c) in latest.items() if s == "APPROVED" and c == head}
    blockers = {u for u, (s, _) in latest.items() if s == "CHANGES_REQUESTED"}

    solo = policy.get("solo_mode", False)
    problems = []
    accountable = author
    if is_bot_pr:
        m = re.search(r"Prompted-by:\s*@([\w-]+)", p.get("body") or "")
        if not m:
            problems.append("Agent-authored PR has no `Prompted-by: @human` line — nobody is accountable.")
        else:
            accountable = m.group(1)
            if accountable not in trusted:
                problems.append(f"Prompted-by names @{accountable}, who is not a trusted maintainer.")
            elif tier != "low" and accountable not in approvers:
                problems.append(f"@{accountable} prompted this {tier}-risk change and must approve it.")

    need = policy["approvals_required"][tier]
    if tier == "low" and accountable not in trusted:
        need = max(need, 1)                            # light path is for trusted authors only
    if solo:
        # one-maintainer repo: the one human in the loop is the author of a human PR,
        # or the prompter of an agent PR (whose approval is checked above)
        # Public repo: only a trusted maintainer's own PR counts its author; a stranger's PR needs a maintainer.
        counted = set(approvers) | ({author} if not is_bot_pr and author in trusted else set())
        who = "human"
    else:
        counted = approvers - {author, accountable}    # author/prompter don't count toward the tier
        who = "human other than the author"
    if len(counted) < need:
        problems.append(f"Tier **{tier}** needs {need} {who} approval(s) on {head[:7]}; has {len(counted)}.")
    if blockers:
        problems.append("Changes requested by: " + ", ".join(f"@{b}" for b in sorted(blockers)))

    report = (f"Tier: {tier} (path floor {floor}, label {label_tier}) | "
              f"approvals on head: {sorted(approvers) or 'none'}")
    with open(os.environ.get("GITHUB_STEP_SUMMARY", os.devnull), "a", encoding="utf-8") as s:
        s.write(f"## Risk gate\n{report}\n" + "".join(f"- ❌ {x}\n" for x in problems))
    print(report)
    for x in problems:
        print("BLOCKED:", x)
    return 1 if problems else 0


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "gate"
    sys.exit(classify(pr_number()) if mode == "classify" else gate(pr_number()))
