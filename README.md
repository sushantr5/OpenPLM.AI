# SoR Workbench

A web workbench for basic PLM work on the agent-native system of record (the "engine", developed in the research
workspace `../System of Record/`). `engine/` holds a snapshot of the engine, so this repository runs on its own;
`python tools/sync_engine.py` refreshes it from the research workspace (`--check` reports any difference). The engine's
own tests run from `engine/`: `python -m unittest discover -s tests -p "test_*.py"`.

**What you can do:**
- find parts and read their structures (engineering and plant views, working or released, unit and date effectivity, the
  record "as of" any date);
- compare two configurations;
- draft changes as change sets, check them, submit them, sign them (or dissent) and commit them;
- follow engineering changes (ECNs) through their stages, with each guard, the evidence, the timeline of signatures and the
  work per plant;
- work the queue of your teams;
- delegate a work item to an agent, watch it work, review and sign what it drafted, stop it or revoke it;
- look after agents' capabilities (kill switch);
- register agents (configuration, sponsor) under four eyes;
- administer users with four eyes.

The design, the research behind it (195 sources) and the decisions are in `../System of Record/docs/16_UI_WORKBENCH.md`.

![Home](docs/screenshots/home.jpg)

## Run it
Requirements: Python 3.9+ (standard library only). The engine comes from `SOR_ENGINE` if set, else the research
workspace (`../System of Record/prototype`) if present, else the bundled `engine/`. No packages, no build step.

```bash
python -m workbench serve            # builds a demonstration record on first run, then serves http://127.0.0.1:8765
python -m workbench demo             # rebuild the demonstration record (data/workbench.db)
python -m workbench demo --scenario onboarding   # plant B's agent and signer left for an admin to configure
python -m workbench serve --db postgresql://...   # or a SQLite path
```

Sign in by choosing a person. **This is a development sign-in with no authentication**: anyone who can reach the port
can act as anyone, so it binds to 127.0.0.1. What each person may see, draft, sign or commit is decided by the engine.

Personas worth trying:

| Person | Role | What to look at |
|---|---|---|
| `e.mueller` | design engineer, non-US | home, drafts (including an agent's), the ITAR sensor S-7 missing from structures |
| `r.chen` | design authority | Approvals: sign the pending ECN-201 change set |
| `c.meyer` | configuration management | Changes → ECN-201: overdue plant B, guards, timeline with dissent |
| `b.two` | change board | Approvals: the ECN-203 disposition |
| `b.kumar` | plant B planner | Work: delegate the overdue plant B release to an agent and watch the run |
| `b.weber` | plant B manufacturing authority | Approvals: review and sign the agent's plant B MBOM |
| `admin1`, `admin2` | platform admins | Administration: request a grant as one, approve as the other; Directory log → Verify |
| `s.novak` | supplier | a narrow view: contract parts only |

## The agentic workflow
A narrated video of this workflow, recorded live with a real Claude Code agent and including the administrator's
setup, is `../System of Record/video/usage/usage_demo.mp4`.

The sample in `../System of Record/docs/17_AGENT_WORKFLOW.md`, on the demonstration record:
1. Sign in as **b.kumar** → **Work** → *Delegate to an agent…* on "release A-10 in manufacturing@B under ECN-201". The
   dialog shows the agent, what it may draft, where (manufacturing@B of A-10), the budget, the expiry and what it can
   never do. Delegate.
2. The run page shows the agent working: its notes (its account), each tool call with the engine's answer, and refused
   calls. It reads ECN-201, the released EBOM and plant B's rules, notices a supplier note with text addressed to agents
   (and ignores it), drafts and checks the plant B MBOM, submits it, and parks.
3. Sign in as **b.weber** → **Approvals** → the agent's change set. The diff reads as BOM lines; the "Drafted by an agent"
   card shows its account beside the host's checks against the record. Sign.
4. The agent resumes, gets ERP's readiness, commits; the work item closes and ECN-201 moves to verification.

Without a browser (the operator signs as b.weber, and says so):
```bash
python -m agenthost work --as human:b.kumar
python -m agenthost run --as human:b.kumar --work <work id> --agent "agent:mbom-planner#44" --sign-as human:b.weber
```

**Planners.** The built-in planner is deterministic (no AI) and does plant MBOM work. The **Claude Code planner**
(`agenthost/claude_code.py`) is a real agent: the `claude` CLI run headless with every built-in tool disabled and one MCP
server, `agenthost/bridge.py`, which relays its calls to the agent host. It appears in the delegation dialog when
`claude` is on PATH and signed in; it uses that account and sends the agent's reads of the record to Anthropic. The
Claude API planner
(`agenthost/claude.py`, model `claude-opus-5-5`, override with `SOR_AGENT_MODEL`) runs the same tools under the same
capability; it appears in the delegation dialog once `pip install anthropic` is done and a credential is available
(`ANTHROPIC_API_KEY`, or a profile the SDK resolves). Using it sends the agent's reads of the demonstration record to the
Claude API.

### Configuring agents
Two layers (docs/17 §11 in the research workspace):
- **Administration -> Agents** (platform admins, four eyes): agent configurations are the ceiling of intents their agents
  may ever draft, with harness and export clearance. "Define a configuration" adds an immutable version; "Register an
  agent" names its configuration and accountable sponsor; "Change configuration…" moves an agent to another version
  (its old capabilities stop working); the kill switch disables it.
- **Work -> "Delegate to an agent…"** (the accountable person): a slice of the ceiling for one work item, its write scope,
  a budget of objects and tool calls (default 80), an expiry, the planner and instructions.

## CAD integration
Design: `../System of Record/docs/18_CAD_INTEGRATION.md`. CAD-neutral: agents get typed CAD tools (`cad_checkout`,
`cad_model`, `cad_set_parameters`, `cad_components`, `cad_export_step`, `cad_preview`, `cad_upload`,
`cad_cancel_checkout`), executed by the agent host through the adapter configured for the model's file format; no
arbitrary code. FreeCAD is the reference adapter (`agenthost/adapters/freecad.py`, headless `freecadcmd`); a customer adds
theirs by naming it in `SOR_CAD_CONFIG`:
```json
{"adapters": ["agenthost.adapters.freecad:FreeCadAdapter", "customer_cad.nx:NxAdapter"],
 "attribute_map": {"part_number": "DB_PART_NO", "name": "DB_PART_NAME", "material": "MATERIAL"}}
```
The demo assembly **ASM-500** (P-501, P-502 ×2, P-503 ×4, F-501 ×4) is built from `cad/fixtures` (regenerate with
`python -m agenthost.cad fixtures cad/fixtures`, needs FreeCAD): every part holds its native `.FCStd`, a STEP and a
preview in the system of record's vault, the BOM comes from the assembly model, and the assembly model pins its
component files. ECN-205 (P-502's hole 6.6 -> 9.0 mm) is waiting for a design agent:
```bash
python -m agenthost run --as human:e.mueller --work <ECN-205 work id> --agent "agent:design-asst#1" --planner claude-code   --intents update_file,accept_extracted_properties,set_attributes,release --sign-as human:r.chen
```
In the workbench: Work -> "Delegate to an agent..." on the P-502 item; the reviewer sees the file changes with before and
after previews.

Both plants build ASM-500: plant A by its rules (plate and brackets kitted in K-50, spacers and fasteners at station
A-3) and plant B in one cell (station B-2). Their MBOMs are released against ASM-500 rev A, each plant has a planning
agent (`agent:mbom-planner#45` for plant A, `#44` for plant B).

### The designer's connector (FreeCAD)
People check models out and in from inside their CAD tool through the same engine operations as agents
(`connectors/`, docs/18 §8):
- `connectors/workspace.py` is the CAD-neutral workflow: check-out takes the edit lease and downloads the model (an
  assembly brings its component files read-only); check-in drafts one change set under a change (changed and new
  models, STEP and preview renditions, masses with provenance, the assembly's references and BOM, children-first
  releases), dry-runs and submits it; commit, after the signatures, returns the leases.
- `connectors/freecad/` is the FreeCAD panel (an add-on: copy or link the folder into FreeCAD's `Mod` folder, then
  Tools -> System of Record, or `import sor_freecad; sor_freecad.show("http://127.0.0.1:8765")` from FreeCAD's Python
  console with that folder on `sys.path`).
- Routes it uses besides the change-set routes: `POST /api/blobs` (raw upload), `POST /api/files/{rep}/lease`,
  `POST /api/files/{rep}/lease/release`.

Screens: `docs/screenshots/freecad-connector-checkin.jpg` (check-in submitted), `freecad-connector-commit.jpg` (commit, releases).
The end-to-end video of ECN-206 (change request, FreeCAD design, engineering release, both plants' MBOMs by agents) is in
`../System of Record/video/ecn206/`.

## How it is built
```
browser (ES modules, no build)  --JSON-->  workbench/server.py + api.py  --in-process-->  engine (sor)
  web/js/pages/*.js                          sessions, CSRF header, Host check, CSP         kernel, workspace, admin,
  web/js/ui.js (tree-grid, dialogs, ...)     one route per engine call                      changes, compare, search
                                             runs work queue, change driver, search index
                                             agenthost/: agent runs ──JSON-RPC──> sor.mcp_server (agent + token)
```
- **Agents hold no more than their capability.** The agent host runs each agent in a thread with one capability token; it
  reaches the engine only through the MCP tools, re-authorized on every call. A run's state is derived from its
  activity stream; its hand-back is checked against the record; it parks for human signatures.
- **The workbench holds no authority.** Every read is one of the engine's mediated reads, so hidden items read as "not
  found". Every write is a change set. The actions offered on an item come from the engine's own discovery (`evaluate`).
- **Safety:**
  - it binds to localhost;
  - it checks the Host header;
  - the session cookie is HttpOnly and SameSite=Strict;
  - state-changing calls need an `X-Workbench` header;
  - a Content-Security-Policy allows no inline script;
  - engine data is always inserted as text, never parsed as HTML.
- **Accessibility:**
  - structures are a W3C treegrid (arrow keys, `aria-level`, set size and position);
  - tabs use arrow keys;
  - dialogs trap focus and close on Escape;
  - status messages go to a polite live region;
  - rows are about 32 px.

## Tests
```bash
python -m unittest discover -s tests -p "test_*.py"     # API end to end on a real server; the agent host
node --test tests/js/*.mjs                               # formatting and routing helpers
```

## Layout
```
workbench/   engine.py (locate the engine), server.py (HTTP), api.py (routes), demo.py (demonstration record), __main__.py
connectors/  client.py (workbench API client), workspace.py (CAD-neutral check-out/check-in), freecad/ (FreeCAD panel)
agenthost/   runtime.py (runs, activity stream, checks, stop), planners.py (built-in), claude_code.py + bridge.py
             (Claude Code), claude.py (Claude API), cad.py (CAD-neutral core), cad_tools.py (agent CAD tools),
             adapters/ (freecad.py + freecad_worker.py), __main__.py
cad/         fixtures/ (the demo assembly's FreeCAD models, STEP files, previews, manifest)
web/         index.html, css/app.css, js/ (app shell, api client, dom builder, router, components, intent forms, pages/)
tests/       test_api.py, test_agenthost.py, fake_claude.py (stand-in CLI), js/format.test.mjs
docs/        screenshots/
```

## Limits
- Development sign-in only; signing re-authentication is simulated.
- The tree-grid is not virtualized: large structures load whole.
- One engine connection, calls serialized: a research tool, not a multi-user server.
- Agent runs do not survive a server restart (they are marked interrupted); agents run in-process, isolated by
  convention (the stdio MCP server is the isolated option).
- Not built: 3D, markup, file upload, saved searches, mobile layout, access-review campaigns.
