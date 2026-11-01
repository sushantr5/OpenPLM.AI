# SoR Workbench

A web workbench for basic PLM work on the agent-native system of record (the "engine", developed in the research
workspace `../System of Record/`). It is a separate project: it imports the engine and copies none of it.

**What you can do:**
- find parts and read their structures (engineering and plant views, working or released, unit and date effectivity, the
  record "as of" any date);
- compare two configurations;
- draft changes as change sets, check them, submit them, sign them (or dissent) and commit them;
- follow engineering changes (ECNs) through their stages, with each guard, the evidence, the timeline of signatures and the
  work per plant;
- work the queue of your teams;
- look after agents' capabilities (kill switch);
- administer users with four eyes.

The design, the research behind it (195 sources) and the decisions are in `../System of Record/docs/16_UI_WORKBENCH.md`.

![Home](docs/screenshots/home.jpg)

## Run it
Requirements: Python 3.9+ (standard library only) and the engine's folder (`../System of Record/prototype`, or set
`SOR_ENGINE`). No packages, no build step.

```bash
python -m workbench serve            # builds a demonstration record on first run, then serves http://127.0.0.1:8765
python -m workbench demo             # rebuild the demonstration record (data/workbench.db)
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
| `b.kumar` | plant B planner | Work: the overdue plant B release |
| `admin1`, `admin2` | platform admins | Administration: request a grant as one, approve as the other; Directory log → Verify |
| `s.novak` | supplier | a narrow view: contract parts only |

## How it is built
```
browser (ES modules, no build)  --JSON-->  workbench/server.py + api.py  --in-process-->  engine (sor)
  web/js/pages/*.js                          sessions, CSRF header, Host check, CSP         kernel, workspace, admin,
  web/js/ui.js (tree-grid, dialogs, ...)     one route per engine call                      changes, compare, search
                                             runs work queue, change driver, search index
```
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
python -m unittest discover -s tests -p "test_*.py"     # API end to end against a real server on a free port
node --test tests/js/format.test.mjs                     # formatting and routing helpers
```

## Layout
```
workbench/   engine.py (locate the engine), server.py (HTTP), api.py (routes), demo.py (demonstration record), __main__.py
web/         index.html, css/app.css, js/ (app shell, api client, dom builder, router, components, intent forms, pages/)
tests/       test_api.py, js/format.test.mjs
docs/        screenshots/
```

## Limits
- Development sign-in only; signing re-authentication is simulated.
- The tree-grid is not virtualized: large structures load whole.
- One engine connection, calls serialized: a research tool, not a multi-user server.
- Not built: 3D, markup, file upload, saved searches, mobile layout, access-review campaigns.
