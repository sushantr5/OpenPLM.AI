# Requirements (specifications)

Requirements live here, in git, next to the code, so people and agents read the same thing and every change to them is
reviewed like code. One file per area; one block per requirement.

| Area | File | ID prefix |
|---|---|---|
| Workbench security | [WB-SECURITY.md](WB-SECURITY.md) | `WB-SEC` |
| Workbench features | `WB-FEATURES.md` (add when needed) | `WB` |
| Agent host | `AGENT-HOST.md` (add when needed) | `AH` |
| CAD connector | `CAD.md` (add when needed) | `CAD` |

The engine's invariants (INV-01 … INV-20) and decisions (ADRs) are kept in the research workspace, not in this public
repository. A requirement here may cite them ("Source: INV-12").

## A requirement block
```markdown
### WB-SEC-04 — State-changing calls need the workbench header
Status: verified · Priority: must · Source: docs/WORKBENCH.md "How it is built"
When a request other than GET reaches the API without the header `X-Workbench: 1`, the workbench shall refuse it with
403 and change nothing.
Acceptance:
- A POST to /api/session without the header returns 403 and sets no cookie.
Verified by: tests/test_api.py::test_sign_in_session_and_request_safety
```

- **ID** — area prefix and a number, never reused or renumbered. A dropped requirement becomes `Status: retired`.
- **Status** — `proposed` → `approved` → `built` → `verified` → (`retired`).
  - `proposed`: written by a person or the architect agent, in a spec PR.
  - `approved`: the maintainer merged the spec PR. Only approved requirements may be built.
  - `built`: the code is merged.
  - `verified`: a test proves every acceptance criterion and is listed under "Verified by".
- **Priority** — `must`, `should` or `could`.
- **The sentence** — one "When/While/If …, the … shall …" sentence (the EARS pattern): one trigger, one system, one
  response. If it needs "and" twice, split it.
- **Acceptance** — observable checks a test can make. No "works correctly".
- **Verified by** — `path::test_function` for a Python test, `path::test name` for a JavaScript `node:test` case
  (no commas in the name), separated by commas; or `—` when nothing proves it yet (a known gap).
- A test also names the requirement it proves: in a Python docstring (`"""[WB-SEC-04] ..."""`) or at the start of a
  JavaScript test name (`test("[WB-SEC-08] ...")`).

## How a requirement travels
1. Someone opens an issue. The maintainer adds the label `agent:plan`.
2. The architect agent proposes requirement blocks (Status `proposed`) and a design, as a comment.
3. The requirement blocks go in a **spec PR**. `docs/specs/**` is medium risk, so the maintainer approves it. Merged:
   `approved`.
4. The label `agent:build`: the coding agent implements the approved requirements; its PR says
   `Implements: WB-SEC-04` and adds tests that name the IDs; the status moves to `built`.
5. When the tests prove every acceptance criterion, the status is `verified` and the tests are listed.

## The traceability check
`python .github/scripts/traceability.py` (in CI and in the Stop hook):
- **fails** when a "Verified by" test does not exist, a test names an unknown ID, an ID is defined twice, or a block is
  missing its Status line;
- **reports** gaps: `must` requirements that are `built` with no test, and `verified` ones with no test (`approved`
  without a test is expected: not built yet);
- `--strict` turns gaps into failures (CI runs it: there are no gaps today);
- `--matrix` prints the requirement → status → tests table.
