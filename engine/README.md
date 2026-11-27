# Reference prototype: agent-native PLM system of record (Option A)

A focused, executable demonstration of the kernel semantics designed in `docs/03`–`docs/06`:
- governed commit graph;
- change sets of typed intents;
- a deterministic commit authority;
- purpose-bound agent capabilities;
- immutable, content-addressed releases;
- complete audit.

It is a **semantics prototype, not a product**. See `docs/08_PROTOTYPE_DESIGN.md` for scope, design and the full list of simplifications.

## Requirements
- Python 3.9+ (developed and tested on 3.12.10, SQLite 3.49).
- **No third-party packages** for the default SQLite backend. Standard library only: `sqlite3`, `hashlib`, `hmac`, `json`, `unittest`.
- **Optional PostgreSQL backend** (used by experiments E1/E2): PostgreSQL 18 and `psycopg` 3. See "Run on PostgreSQL" below.

## Run the tests
```bash
cd prototype
python -m unittest discover -s tests -p "test_*.py" -v
```
Expected: 158 tests, all passing. They exercise the eight reference use cases (`docs/07`), the brief's concurrency scenarios S1–S8 (`docs/05 §12`), and the security properties (`docs/04 §11`). No AI component is involved in any test: the system of record works without an LLM (INV-20).

## Two-plant engineering walkthrough
```bash
cd prototype
python demo/two_plants.py
```
EBOM with part and BOM-line properties, a data gate, two differently structured plant MBOMs (plant B drafted by an agent), ERP readiness, and a later supersede propagated to both plants. Explained in `demo/TWO_PLANT_WALKTHROUGH.md`.

## Configurations over time
```bash
cd prototype
python demo/time_travel.py
```
A year of changes to the seed actuator, then: the structure as recorded on a past date (`as_of`), the structure for a build date (`date` effectivity), both together, and a compare of last year's build configuration with today's, for a US and a non-US engineer. Output: `demo/time_travel_output.txt`; design: `docs/14_CONFIGURATIONS_OVER_TIME.md`.

## Multi-step change process (ECN-201 across two plants)
```bash
cd prototype
python demo/change_process.py
```
A change object with a declared stage model (`cm-basic@1.0`): an agent drafts the impact analysis under a capability
scoped to the change, a supersede is refused before the decision (`change.authorized`), the board signs with one
recorded dissent, the driver opens work per plant and escalates plant B when it is overdue, commits `implemented` when
the join holds, and closure seals a change record that `verify_history` checks. Output: `demo/change_process_output.txt`;
design: `docs/15_CHANGE_PROCESSES.md`.

## Workbench UI
A web UI for this engine lives in a separate repository, `E:\Personal\sor-workbench` (`python -m workbench serve`). Design: `docs/16_UI_WORKBENCH.md`.
The same repository holds the agent host (`agenthost/`): delegated work items run by agents through `mcp_server.py`'s tools, with an activity stream, hand-backs checked against the record, and stop / kill switch. Design: `docs/17_AGENT_WORKFLOW.md`.

## Run on PostgreSQL
The same kernel runs on PostgreSQL in two modes (`sor/backends.py`, ADR-054):
- `pg-parallel`, the default: SERIALIZABLE/SSI with bounded retry;
- `pg-serial`: a lock around the whole commit.

Each test gets its own schema, dropped afterwards:
```bash
cd prototype
SOR_TEST_PG="postgresql://<user>:<password>@localhost:5432/<db>" SOR_PG_MODE=pg-parallel python -m unittest discover -s tests -p "test_*.py"
```
`Kernel(target)` accepts a SQLite path or a `postgresql://` URL.

## Run the experiments (E1, E2)
```bash
cd prototype
export SOR_BENCH_PG="postgresql://<user>:<password>@localhost:5432/<bench db>"
python bench/e2_contention.py --workloads W1 --clients 1,4,8,16,32 --ballast 50000 --total 240
python bench/e1_bom.py --sizes tiny,small,medium,large --backends postgres,sqlite
python bench/e4_search.py --sizes 300000,3000000   # search at scale (docs/13)
python bench/report.py        # tables -> bench/results/RESULTS.md, charts -> ../docs/assets/
```
Results and interpretation: `../docs/10_EXPERIMENTS_E1_E2.md`.

## Replay the end-to-end agent session
```bash
cd prototype
python demo/agent_session.py --db demo/replay.db              # in-process MCP server
python demo/agent_session.py --db demo/replay.db --subprocess # every call via a spawned MCP server (JSON-RPC stdio)
```
The original live session, performed by an AI agent through the MCP surface, is documented in `demo/TRANSCRIPT.md` (raw log: `demo/session_live.jsonl`).

## Drive it yourself (CLI)
```bash
cd prototype
python -m sor.cli init --db demo/my.db
python -m sor.cli id --db demo/my.db A-10            # prints the A-10 entity id
python -m sor.cli mint --db demo/my.db --requester human:k.lee --sponsor human:j.ortiz \
  --agent "agent:mbom-planner#42" --purpose "task:plant-A/demo" --intents add_usage,allocate,release \
  --scope '[{"kind":"view","root":"<A-10 id>","view":"manufacturing@A"}]' --out demo/my.token
python -m sor.cli call --db demo/my.db --agent "agent:mbom-planner#42" --token-file demo/my.token \
  resolve_structure '{"root":"A-10","selection":"RELEASED"}'
python -m sor.cli approve --db demo/my.db --as human:m.ali --cs <change set id>
python -m sor.cli verify --db demo/my.db
```

## Connect an MCP client
`python -m sor.mcp_server --db <db> --agent <agent id> --token <capability token>` speaks newline-delimited JSON-RPC 2.0 on stdio:
- `initialize` / `server/discover`;
- `tools/list`;
- `tools/call` with 18 tools (including the read-only `report` and `change_status`).

Conformance to the MCP 2026-07-28 revision is **not** claimed. **The agent identity is asserted by whoever launches the server.** Authentication (SPIFFE/OAuth) is out of scope for this prototype.

## Layout
```
sor/
  kernel.py        commit authority, views (snapshot + overlay), releases, reads with mediation, history, verification,
                   admission key sets, reactions
  backends.py      SQLite and PostgreSQL (pg-parallel SSI / pg-serial) storage backends and DDL
  admission.py     ordered admission scheduler and commit authority (ADR-038/056)
  intents.py       intent catalog (create_part, set_attributes, add_usage, supersede_part, derive_mbom, allocate,
                   release, schema_change, revert, ingest_external, link_external, attach_file, update_file,
                   add_review_comment, disposition_comment, sync_cad_structure, accept_extracted_properties, ...)
                   plus the derivation-rule pass (docs/12 §3)
  validation.py    invariant registry (shape, citation, ownership, unique PN, references, acyclic, effectivity,
                   interchangeability, release closure, accountability, representation blobs, review
                   dispositions, declared gates)
  enterprise.py    blobs, file reads, CAD leases, reproducible reports, export packages, disclosure ledger (docs/11)
  process.py       work queue for declared reactions: durable, idempotent work items (docs/12 §4); delegating an
                   item to an agent mints a capability shaped by the item (docs/17)
  search.py        permission-aware search index projection, quick search, facets, saved queries (docs/13)
  compare.py       compare one structure under two configuration contexts, e.g. last year vs today (docs/14)
  changes.py       change objects, stage models, change.authorized, guards, the change driver, change_status and the
                   sealed change record (docs/15)
  workspace.py     mediated reads for a user interface: inbox, drafts, a reviewer's view of what they sign, item
                   overview with discovered actions, changes, releases, activity, team work, capabilities (docs/16)
  admin.py         governed directory administration: four eyes for grants, immediate removals, disable not delete,
                   time-bound grants, hash-chained directory log (docs/16 §5)
  policy.py        deterministic PDP: relationships, capability scope, labels, approvals, recipient checks
  capability.py    purpose-bound capabilities: mint, attenuate, verify, revoke
  identity.py      principals, groups, roles, agents, agent configurations, contracts
  schema.py        schema as data + operator algebra with compatibility classes
  integration.py   outbox relay, simulated ERP, reconciliation
  seed.py          shared seed dataset (docs/07 §0)
  mcp_server.py    MCP-style JSON-RPC stdio tool server (agent surface)
  cli.py           command-line harness
tests/             158 unittest tests
bench/             E1 (BOM resolution) and E2 (commit contention) benchmarks, report generator, results
demo/              live agent session transcript, raw log, replay script, demo database
```

## What the prototype demonstrates (brief Phase 8 checklist)
| # | Capability | Where | Tests |
|---|---|---|---|
| 1 | Extensible engineering object types | `schema.py` operator algebra; `schema_change` intent | `test_uc7_*`, `test_vocabulary_enforced` |
| 2 | Typed object relationships | Usage, Allocation, Relationship, Lineage, ExternalLink types; relationship-type rules | `test_uc1_object_creation`, `test_uc3_*` |
| 3 | Object revisioning | Commits + release tags; revision labels as projections | `test_uc2_revise_released_component` |
| 4 | Immutable released configurations | Merkle-rooted releases; storage triggers; tamper verification | `test_uc6_*`, `test_storage_rejects_mutation_of_history`, `test_tamper_detection` |
| 5 | Human and agent identities | `identity.py` principals, agent configurations, sponsors | all |
| 6 | Group and role assignments | Roles as relationship bundles; group-level role assignment | `test_roles_via_group_membership` |
| 7 | Contextual authorization | Program, plant view, labels (ITAR), supplier contracts, property redaction | `test_uc5_*`, `test_uc3_planner_cannot_edit_ebom` |
| 8 | Task-scoped agent delegation | Purpose-bound capabilities, attenuation, semantic scope at commit | `test_delegation_attenuates_and_cannot_widen`, `test_budget_and_expiry` |
| 9 | Controlled engineering transactions | Change sets → dry-run → approval → single commit transaction | all `full(...)` flows |
| 10 | Deterministic validation | Invariant registry; receipts replay | `test_uc1_*`, `test_receipt_replay_is_deterministic` |
| 11 | Multi-agent concurrency handling | Replay, write-write conflicts, write-skew rejection, threads | `test_s1_*`, `test_s2_*`, `test_uc4_*` |
| 12 | Complete audit history | Assertion history with actor chain, citations, approvers; hash chain; transparency log | `test_uc1_object_creation` (blame), `test_tamper_detection` |
| 13 | Agent-facing API / MCP interface | `mcp_server.py` | `test_protocol_and_agent_flow` |
| 14 | End-to-end engineering task through an AI agent | `demo/TRANSCRIPT.md`, `demo/agent_session.py` | `test_end_to_end_mbom_task_through_agent_surface` |
| — | Rejection of invalid and unauthorized operations | Throughout | ~30 negative tests |
| 15 | Documents, review, CAD, reports, exports (docs/11) | `enterprise.py`, file and CAD intents | `tests/test_enterprise.py` (6) |
| 16 | Business rules, reactions, gates, facet ownership (docs/12) | derivation pass, `process.py`, `gate` rule, facet-aware policy | `tests/test_rules.py` (6) |
| 17 | Independent-review regressions (R1–R15) | possession, prior-state authority, labels as of now, one export mediation | `tests/test_hardening.py` (14) |
| 18 | Backend independence | SQLite, PostgreSQL SSI, PostgreSQL serial | the full suite on each backend |
