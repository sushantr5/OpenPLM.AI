---
name: ship
description: Take the current change from "code written" to "PR opened" the way the pipeline expects - verify, self-review with parallel bug hunters and verifiers, security audit, risk forecast, then open the PR with evidence. Use when the user says ship it, open a PR, or the work is done.
---
# /ship — the pre-PR gate (layer 1 of the pipeline)

Run every step. Show real command output; never summarise a result you did not see.

## 1. Verify
Run all three test suites, `python .github/scripts/traceability.py` and `python .github/scripts/check_headers.py` (commands in CLAUDE.md). If anything fails, fix it and re-run. UI change? Delegate to the `ui-designer` subagent for screenshots. New behaviour without tests? Delegate to `test-engineer`.

## 2. Self-review in fresh context (parallel)
Launch 3 `bug-hunter` subagents **in one message** so they run in parallel, each with a different focus:
- "trust path: writes outside change sets, non-deterministic decisions, capability widening, agent signing, kill switch and revocation"
- "mediation and history: hidden items leaking or reading as forbidden, release immutability, hashes and signatures bound to the wrong content"
- "error handling, concurrency, web workbench safety, API contracts and callers of changed functions"

For each finding they return, launch 2 `finding-verifier` subagents in parallel. Keep a finding only if **both** vote REAL.
Fix every surviving `important` finding. For a `nit` or `pre-existing` finding, either fix it or write one line on why not.

## 3. Security
Launch the `security-auditor` subagent on the diff (or run `/security-review`). Fix HIGH and MEDIUM findings.

## 4. Risk forecast
Launch the `risk-assessor` subagent. Put its tier and reasons in the PR.

## 5. Stop and rethink rule
If steps 2–3 have gone around 3 times and are still producing new important findings, stop. Tell the user the approach may be wrong and propose an alternative instead of patching again.

## 6. Open the PR
Push the branch (never `main`) and open a PR with `gh pr create` using `.github/PULL_REQUEST_TEMPLATE.md`. Fill in:
- **Testing** — the commands you ran and their pasted output
- **Risk** — tier + reasons from step 4
- **Requirements** — `Implements: WB-SEC-04, ...` (IDs from `docs/specs/`), or "none" for a pure refactor
- **How to revert** — one command or flag
- **Upstream** — for an `engine/` change: applied in the research workspace, or "not yet applied"
- **Prompted-by: @<github-login of the human who asked for this>** — this person is accountable for the change
