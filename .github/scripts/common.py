# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Shared helpers for the pipeline scripts: GitHub API via `gh`, Claude headless, risk policy."""
import json
import os
import re
import subprocess
import tempfile

import yaml  # pip install pyyaml

REPO = os.environ["GITHUB_REPOSITORY"]
TIERS = ["low", "medium", "high"]


# ---------- GitHub ----------
def gh(*args: str, input_obj=None) -> str:
    cmd = ["gh", "api", *args]
    if input_obj is not None:
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(input_obj, f)
        cmd += ["--input", f.name]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"gh {' '.join(args)} failed: {res.stderr}")
    return res.stdout


def gh_json(*args: str):
    return json.loads(gh(*args))


def gh_lines(path: str, jq: str) -> list[str]:
    out = gh("--paginate", path, "--jq", jq)
    return [line for line in out.splitlines() if line.strip()]


def pr(number: int) -> dict:
    return gh_json(f"repos/{REPO}/pulls/{number}")


def changed_files(number: int) -> list[str]:
    return gh_lines(f"repos/{REPO}/pulls/{number}/files", ".[].filename")


def labels(number: int) -> list[str]:
    return gh_lines(f"repos/{REPO}/issues/{number}/labels", ".[].name")


def set_label(number: int, add: str, remove_prefix: str | None = None) -> None:
    if remove_prefix:
        for name in labels(number):
            if name.startswith(remove_prefix) and name != add:
                subprocess.run(["gh", "api", "-X", "DELETE",
                                f"repos/{REPO}/issues/{number}/labels/{name}"], capture_output=True)
    gh("-X", "POST", f"repos/{REPO}/issues/{number}/labels", input_obj={"labels": [add]})


def upsert_comment(number: int, marker: str, body: str) -> None:
    """One sticky bot comment per marker, updated in place."""
    rows = gh_lines(f"repos/{REPO}/issues/{number}/comments",
                    f'.[] | select(.body | contains("{marker}")) | .id')
    full = f"{marker}\n{body}"
    if rows:
        gh("-X", "PATCH", f"repos/{REPO}/issues/comments/{rows[-1]}", input_obj={"body": full})
    else:
        gh("-X", "POST", f"repos/{REPO}/issues/{number}/comments", input_obj={"body": full})


# ---------- Claude headless ----------
def claude_structured(prompt: str, schema: dict, allowed_tools: str, max_turns: int = 60,
                      cwd: str | None = None) -> dict:
    """Run `claude -p` and return the schema-validated `structured_output`."""
    cmd = [
        "claude", "-p", prompt,
        "--output-format", "json",
        "--json-schema", json.dumps(schema),
        "--allowedTools", allowed_tools,
        "--permission-mode", "dontAsk",
        "--max-turns", str(max_turns),
    ]
    model = os.environ.get("CLAUDE_MODEL")
    if model:
        cmd += ["--model", model]
    res = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd)
    if res.returncode != 0:
        raise RuntimeError(f"claude failed: {res.stderr[-2000:]}")
    out = json.loads(res.stdout)
    structured = out.get("structured_output")
    if structured is None:
        raise RuntimeError(f"claude returned no structured_output: {res.stdout[-2000:]}")
    return structured


# ---------- risk policy ----------
def load_policy(path: str = ".github/risk-policy.yml") -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def _glob_to_regex(pattern: str) -> re.Pattern:
    if "/" not in pattern:            # gitignore style: bare pattern matches a basename anywhere
        pattern = "**/" + pattern
    rx, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            rx, i = rx + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            rx, i = rx + ".*", i + 2
        elif pattern[i] == "*":
            rx, i = rx + "[^/]*", i + 1
        elif pattern[i] == "?":
            rx, i = rx + "[^/]", i + 1
        else:
            rx, i = rx + re.escape(pattern[i]), i + 1
    return re.compile(rx + "$")


def path_tier(files: list[str], policy: dict) -> tuple[str, list[str]]:
    """Highest tier any changed file hits. Returns (tier, reasons)."""
    rules = policy.get("paths", {})
    default = policy.get("default_tier", "medium")
    best, reasons = "low", []
    for f in files:
        tier = None
        for t in ("high", "medium", "low"):            # first (highest) match wins per file
            if any(_glob_to_regex(p).match(f) for p in rules.get(t, [])):
                tier = t
                break
        tier = tier or default
        if TIERS.index(tier) > TIERS.index(best):
            best = tier
        if tier != "low":
            reasons.append(f"`{f}` → {tier}")
    return best, reasons


def max_tier(*tiers: str) -> str:
    return max((t for t in tiers if t in TIERS), key=TIERS.index, default="medium")
