# OpenPLM.AI

[![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-blue.svg)](LICENSE)
[![Commercial license available](https://img.shields.io/badge/commercial%20license-available-green.svg)](COMMERCIAL.md)

An agent-native **PLM system of record**. AI agents do real engineering work in it: they analyse changes, derive plant
bills of materials and change CAD models. Every change an agent drafts is signed by a person with authority, and the
record can prove who did what, under which authority, from which evidence.

> **Agents propose. Humans decide. The record proves it.**

This is a **research prototype**, not a product: standard-library Python, SQLite or PostgreSQL, a web workbench, and
real Claude Code agents. See [Limits](#limits).

![The structure of ASM-500 as a tree, with the selected part's preview and properties](docs/screenshots/item-structure-tree.jpg)

## What is in it
| Part | Folder | What it does |
|---|---|---|
| **Engine** | [`engine/`](engine) | The system of record: a governed commit graph, change sets of typed intents, a deterministic commit authority, purpose-bound agent capabilities, Merkle-sealed releases, mediated reads, complete audit. [Engine README](engine/README.md) |
| **Workbench** | [`workbench/`](workbench), [`web/`](web) | A browser UI for PLM work: structures (engineering and plant views, effectivity, "as of" any date), compare, change sets, ECNs, approvals, work queues, agents and administration. |
| **Agent host** | [`agenthost/`](agenthost) | Runs delegated work items with agents (built-in, Claude Code or the Claude API), each through the engine's MCP tools under one capability, with an activity stream, checks against the record, stop and kill switch. |
| **CAD** | [`connectors/`](connectors), [`cad/`](cad) | A CAD-neutral check-out/check-in workflow with a FreeCAD panel for designers, typed CAD tools for agents, and a FreeCAD demo assembly. |

The full guide to the workbench, agent host and CAD connector is [docs/WORKBENCH.md](docs/WORKBENCH.md).

## Ideas it demonstrates
- **Every write is a change set.** People and agents draft typed intents (`add_usage`, `release`, `update_file`, ...),
  dry-run them against the invariants, collect signatures, and commit them in one transaction. Nothing edits the record
  directly.
- **Agents hold capabilities, not accounts.** A delegation mints a capability scoped to one work item: which intents,
  where, how many objects and tool calls, until when. It is checked on every call, revoked when the run ends, and an
  administrator's kill switch stops it at the next decision. An agent can never sign, hold a role or change the schema.
- **Two layers of agent configuration.** Administrators define configurations (the ceiling of what an agent may ever
  draft) under four eyes; the person who delegates gives a slice of that ceiling to one task.
- **Reads are mediated.** What each person or agent sees depends on program, plant, supplier contract and export labels
  (ITAR): a hidden item reads as "not found", not as "forbidden".
- **Releases are sealed.** A release is a Merkle-rooted manifest of the structure and its files' hashes; history is
  append-only and verifiable.
- **CAD-neutral.** Agents get typed CAD tools, never arbitrary code; FreeCAD is the reference adapter. Designers check
  models in from inside FreeCAD through the same engine operations.

## Quick start
Requirements: **Python 3.9+**, standard library only. No packages, no build step.

```bash
git clone git@github.com:sushantr5/OpenPLM.AI.git
cd OpenPLM.AI
python -m workbench serve        # builds a demonstration record on first run
```

Open <http://127.0.0.1:8765> and choose a person to sign in as. The sign-in is a **development sign-in with no
authentication**, so the server binds to localhost only.

A few things to try on the demonstration record:
- **e.mueller** (design engineer): open **ASM-500** → Structure, a tree with previews; the ITAR sensor S-7 is missing
  from structures for this non-US engineer.
- **c.meyer** (configuration management): **Changes** → ECN-201, with its stages, guards, plant work and a recorded
  dissent.
- **b.kumar** (plant B planner): **Work** → *Delegate to an agent…*, then watch the run; sign its MBOM as **b.weber**.
- **admin1** and **admin2**: **Administration**, request a grant as one and approve it as the other.

More personas and walkthroughs: [docs/WORKBENCH.md](docs/WORKBENCH.md).

### Optional
- **Real agents.** The Claude Code planner appears in the delegation dialog when the `claude` CLI is on `PATH` and
  signed in. The Claude API planner needs `pip install anthropic` and a credential. Either one sends the agent's reads of
  the demonstration record to Anthropic. The built-in planner needs neither.
- **CAD.** The FreeCAD adapter needs FreeCAD (`freecadcmd`); the designer's panel installs as a FreeCAD add-on from
  `connectors/freecad/`.
- **PostgreSQL.** `python -m workbench serve --db postgresql://...` (needs `psycopg` 3); see the
  [engine README](engine/README.md#run-on-postgresql).

## Tests
```bash
cd engine && python -m unittest discover -s tests -p "test_*.py"    # engine: 159 tests
python -m unittest discover -s tests -p "test_*.py"                  # workbench API and agent host (from the root)
node --test tests/js/*.mjs                                           # web formatting and routing helpers
```

## How it fits together
```
browser (ES modules, no build) --JSON--> workbench/ (HTTP server, one route per engine call)
                                              |  in-process
                                              v
                                         engine/sor (kernel, policy, changes, releases, search, admin)
                                              ^
                                              |  MCP tools (JSON-RPC), one capability per run
agenthost/ (runs: built-in, Claude Code, Claude API planners; CAD tools via adapters such as FreeCAD)
connectors/ (designer's CAD workflow) --HTTP--> workbench/
```

## Repository layout
```
engine/      the system-of-record engine: sor/ (package), tests/, bench/ (benchmarks and results), demo/
workbench/   HTTP server, API routes, demonstration records
web/         the browser UI (HTML, CSS, JavaScript modules)
agenthost/   agent runs, planners, MCP bridge, CAD tools and adapters
connectors/  CAD-neutral workspace, workbench client, FreeCAD panel
cad/         the FreeCAD demo assembly (models, STEP files, previews)
tests/       workbench and agent-host tests
tools/       sync_engine.py, add_license_headers.py
docs/        WORKBENCH.md, screenshots/
LICENSE      AGPL-3.0 · COMMERCIAL.md, CONTRIBUTING.md, CLA.md: commercial license and contributions
```

The engine is developed in a separate research workspace; `engine/` is a snapshot of it. `python tools/sync_engine.py`
refreshes the snapshot and `--check` reports any difference. The workbench uses `SOR_ENGINE` if set, else that
workspace if it sits beside this repository, else `engine/`.

## Limits
- Development sign-in only; signing re-authentication is simulated.
- One engine connection with calls serialized: a research tool, not a multi-user server.
- Agent runs do not survive a server restart, and run in-process (the stdio MCP server is the isolated option).
- The MCP surface does not claim conformance to the MCP specification, and the agent identity is asserted by whoever
  launches the server.
- Not built: 3D viewing, markup, saved searches, mobile layout, access-review campaigns.

## License
OpenPLM.AI is **dual-licensed**:
- **Open source:** the [GNU Affero General Public License v3.0](LICENSE) (AGPL-3.0-only). Use it, change it and share
  it freely. If you run a modified version for users over a network or distribute it, you must offer those users your
  version's complete source code under the same license.
- **Commercial:** for building OpenPLM.AI into proprietary products or services without the AGPL's obligations, a
  commercial license is available from the copyright holder. See [COMMERCIAL.md](COMMERCIAL.md).

Contributions need the [contributor license agreement](CLA.md); see [CONTRIBUTING.md](CONTRIBUTING.md) and the
[code of conduct](CODE_OF_CONDUCT.md). Report security problems privately as described in [SECURITY.md](SECURITY.md).
Every source file carries an `SPDX-License-Identifier: AGPL-3.0-only` header (`tools/add_license_headers.py --check`).

Copyright © 2026 Sushant Raut. "OpenPLM.AI" is the project's name and is not licensed for use as a trademark.
FreeCAD, the Claude Code CLI and the Anthropic SDK are optional external tools with their own licenses; none of them
is included in this repository.
