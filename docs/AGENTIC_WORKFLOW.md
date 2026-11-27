# Agentic development workflow

How OpenPLM.AI is built with agents: agents plan, write, test and review; deterministic scripts decide whether a change
may merge; the maintainer decides what to build and approves where the risk tier says so. It is the product's own rule
applied to its development: **agents propose, humans decide, the record (git, CI, the specs) proves it.**

Modelled on how the Claude Code team ships ("How the Claude Code team does code review", claude.dev, 15 Oct 2026),
adapted to a one-maintainer, public, dual-licensed repository.

## The flow, from requirement to release

```mermaid
flowchart TD
    A["Issue: the need<br/>(anyone)"] --> B["agent:plan label<br/>(maintainer)"]
    B --> C["Architect agent:<br/>requirements + design"]
    C --> D["Spec PR in docs/specs/<br/>maintainer approves"]
    D --> E["agent:build label<br/>(maintainer)"]
    E --> F["Coding agent: code + tests<br/>hooks keep it green"]
    F --> G["/ship: bug hunters, verifiers,<br/>security, risk"]
    G --> H["PR: Implements REQ IDs,<br/>Prompted-by maintainer"]
    H --> I{"Checks"}
    I -->|"ci, cla, ai-review,<br/>security-review"| J{"Findings?"}
    J -->|yes| K["@claude fix<br/>max 3 rounds"]
    K --> I
    J -->|no| L["risk-gate:<br/>tier from paths + AI"]
    L --> M["Maintainer approves<br/>(medium/high, or others' PRs)"]
    L -->|"low, maintainer"| N
    M --> N["Merge queue:<br/>re-runs CI"]
    N --> O["Requirement status:<br/>verified"]
```

| Step | Who | What comes out | What stops it |
|---|---|---|---|
| Issue | anyone | the need | — |
| Plan | architect agent (Opus), label `agent:plan` | requirement blocks (Status `proposed`), design, risk forecast, test plan | — |
| Spec PR | maintainer approves | requirements `approved` in `docs/specs/` | the maintainer disagrees |
| Build | coding agent, label `agent:build` | code + tests naming the requirement IDs | hooks: a broken file, a missing licence header, red tests |
| `/ship` | coding agent + subagents | 3 bug hunters, 2 verifiers per finding, security audit, risk tier, the PR | 3 rounds still finding bugs: rethink |
| Checks | GitHub Actions | `ci` (engine on 3.9/3.13 and PostgreSQL, workbench, web, repo checks), `cla`, `ai-review`, `security-review` | red, an important finding, an unresolved thread |
| Fix loop | coding agent, `@claude fix …` | new commits | after 3 rounds: label `needs-human` |
| Risk gate | script + risk-assessor | label `risk:low/medium/high` | missing approval for the tier |
| Approve | maintainer | approval on the head commit | — |
| Merge queue | GitHub | merged | red against the latest `main` |
| Verified | maintainer or agent | requirement status `verified`, tests listed | traceability gap |

Every night (`nightly.yml`): the AI reviewer is re-scored on past bugs (`evals/`), and a bug hunt plus the traceability
gaps open `agent:found` issues, which start the flow again.

## Risk tiers (solo mode)

| Tier | Examples | Needs |
|---|---|---|
| low | docs, screenshots, README, eval cases | nothing beyond green checks, if the author is the maintainer |
| medium | workbench routes and pages, web UI, connectors, demos, non-guard tests, engine outside the trust path, **requirement specs** | the maintainer: by writing the PR, or approving the agent's PR |
| high | engine trust path (kernel, admission, validation, policy, capability, identity, changes, intents, schema, hashing, backends, admin, mediated reads, MCP server), agent host bridge/runtime/planners/CAD tools, `workbench/server.py`, invariant tests, licence and CLA files, CI, `.claude/**` | the maintainer, plus the reviewer's hunters and the security gate |

A PR from anyone other than the maintainer always needs the maintainer's approval, whatever its tier. Agent approvals
never count. Approvals count only for the head commit. The gate reads the policy from the base branch.

## Public repository: what is different
- **Forks get no secrets.** `ai-review`, `security-review` and the AI part of `risk-gate` skip PRs from forks; the gate
  falls back to the path rules and the maintainer's approval. Nothing uses `pull_request_target`.
- **Issue and PR text is untrusted.** Agents treat it as data; only the maintainer can add `agent:plan` /
  `agent:build`, and `@claude` is ignored from users without write access.
- **CLA.** The `cla` check passes the maintainer and agent PRs prompted by the maintainer; other contributors need the
  agreement phrase, and while the CLA is a draft (`cla.final: false` in `.github/risk-policy.yml`) their code PRs fail.
- **Licence headers** on every source file (`check_headers.py`); the edit hook asks for them on new files.

## `engine/` is a snapshot
The engine is developed in the research workspace. An agent PR that changes `engine/` must say "Upstream: not yet
applied"; the maintainer copies the change back. Locally, the Stop hook warns when `engine/` stops matching the
workspace.

## One-time setup
1. In an interactive `claude` terminal: `/install-github-app` (Claude GitHub App + `ANTHROPIC_API_KEY` secret).
2. Labels:
   ```bash
   for l in agent:plan agent:build agent:found needs-human risk:low risk:medium risk:high; do gh label create "$l" --force; done
   ```
3. Ruleset on `main`: require a PR, required approvals **0** (the gate enforces tiers), dismiss stale approvals, require
   conversation resolution, block force pushes, require the merge queue. Required checks: `engine (3.9)`,
   `engine (3.13)`, `workbench (3.9)`, `workbench (3.13)`, `web`, `repo-checks`, `cla`, `ai-review`, `security-review`,
   `risk-gate`. Add `engine-postgres` once it has run green.
4. Settings → Actions → "Require approval for all outside collaborators" for fork workflows.

## Rollout
| When | Turn on | Gate |
|---|---|---|
| Now | hooks, agents, `/ship`, specs locally; `ci` and `cla` on GitHub | none required yet |
| +2 weeks | `ai-review`, `security-review`, comment only | tune `REVIEW.md` on noise |
| +4 weeks | `risk-gate` labels | compare tiers with your own judgement |
| +6 weeks | ruleset, all checks required | as above |

`ci` runs `traceability.py --strict`: a `must` requirement marked built (or verified) without a test fails the build,
so code for a requirement reaches `main` only together with the test that proves it.

## Day to day
- Local: `claude -w my-feature` (own worktree), work, then `/ship`.
- From GitHub: issue → `agent:plan` → spec PR → `agent:build` → review the PR.
- Fix findings: `@claude fix the important findings`.
- Weekly: approvals per PR, review rounds, one-round pass rate, reverts, eval score, traceability gaps, token spend.
