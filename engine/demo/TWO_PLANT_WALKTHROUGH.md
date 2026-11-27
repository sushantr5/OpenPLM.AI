# Two-plant walkthrough: from an EBOM to two plant MBOMs, under change notices

Runnable: `python demo/two_plants.py` (from `prototype/`).
- Full output of a real run: [`two_plants_output.txt`](two_plants_output.txt).
- Regression test: `tests/test_two_plant_demo.py`. It passes on SQLite, PostgreSQL SSI and PostgreSQL serial.

**The one idea to keep in mind:** nothing is "saved".
- Every change is a **change set** of typed intents: draft → dry run → submit → approve → commit.
- A change notice (ECN) is the **purpose** that ties its change sets together.
- Who must approve is **computed** from what the change touches. No workflow templates are needed.

---

## 1. Admin configuration (change set `CFG-7`, proposed by admin1, approved by admin2)

| Configured | How | Used for |
|---|---|---|
| Part property `finish` (vocabulary), `drawing_no` | `schema_change` → `add_property` on `MechanicalPart` | Facts about the part definition |
| Assembly flag `top_level` | `add_property` on `Assembly` | Marks products whose release should notify plants |
| BOM-line properties `ref_designators`, `torque_nm`, `operation` | `add_property` on `Usage` | Facts about one use of a part (EBOM or MBOM line) |
| Release gate `gate.drawing` | `add_rule` (gate) | A part cannot be released without a drawing number |
| Reactions `mbom.sync.a`, `mbom.sync.b` | `add_rule` (reaction) | A top-level EBOM release creates work for each plant's planners |
| Plant B organization | directory: roles PlantPlanner@B, PlantMfgAuthority@B; teams `team:plant-a`, `team:plant-b`; agent `mbom-planner#B7` with a ceiling of allowed intents | Authority for plant B, and the agent that drafts its MBOM |
| Kits | Plant A: `KA-20-1`, `KA-20-2`. Plant B: `KB-20-1`. Each is a change set by the plant planner, approved by the plant's manufacturing authority | How each plant groups material |

Plant rules (which item goes into which kit or station) are passed to `derive_mbom`. In production they are a versioned document.
- Plant A: `P-300, P-301, F-8 → KA-20-1`; `S-30 → KA-20-2`.
- Plant B: `P-300, P-301, F-8 → KB-20-1`; `S-30 → station B-2`.

## 2. ECN-101: new actuator A-20

| # | Who | What | System checks / outcome |
|---|---|---|---|
| 1 | e.mueller (design) | `create_part` for P-300, P-301, C-243, S-30, A-20 with **part properties**; `add_usage` with **BOM-line properties** (find number, qty, effectivity, `torque_nm`, `ref_designators`) | Dry run: 78 ops, risk T1; needs a program member's approval. r.chen approves → commit |
| 2 | e.mueller | Release P-300, P-301, S-30, C-243 | **Blocked by the gate:** "P-301 lacks drawing_no". The change set stays a draft |
| 3 | e.mueller | `set_attributes(P-301, drawing_no=DRW-301)`, then release again | Commits; releases are sealed and fingerprinted |
| 4 | e.mueller | Release EBOM A-20 | Pins every child release. Dry run shows it **will request work** from both plants. Design authority approves |
| 5 | j.ortiz (plant A, human) | `derive_mbom(plant A, EBOM A-20/A, plant A rules)`; then MBOM-line `operation` on the kit lines | Needs plant A's manufacturing authority (m.ali). Every MBOM line pins a *released* EBOM item; allocations record which EBOM line each one accounts for |
| 6 | agent `mbom-planner#B7` for b.kumar | `derive_mbom(plant B, …, plant B rules)`, plus a **plant-only line** (threadlocker C-243 at station B-1, `OP05`) | The agent works under a capability scoped to "A-20, view manufacturing@B". b.weber approves; agents never approve |
| 7 | each plant | Release its MBOM, `accountable_to` EBOM A-20/A | Commits only if **every EBOM line is allocated**, **ERP confirmed readiness**, and the plant authority approved. The work items close with these change sets |

Result: two plants, two structures (from `two_plants_output.txt`):
```
MBOM plant A — two kits:                       MBOM plant B — one kit, S-30 at a station, plant-only consumable:
A-20                                           A-20
├─ KA-20-1  · operation OP10 bracket pre-asm   ├─ S-30   · station B-2
│  ├─ P-300 ×2 · P-301 ×1 · F-8 ×8             ├─ C-243  · station B-1 · operation OP05 apply threadlocker
├─ KA-20-2  · operation OP20 drive build       ├─ KB-20-1
│  ├─ S-30 ×1                                  │  ├─ P-300 ×2 · P-301 ×1 · F-8 ×8
```

## 3. ECN-102: replace bracket P-300 with reinforced P-310 from unit 1001

| # | Who | What | Outcome |
|---|---|---|---|
| 1 | e.mueller | Create and release P-310 | Gate passes (it has a drawing) |
| 2 | e.mueller | `supersede_part(P-300 → P-310, parents A-20, from unit 1001)` | The old line ends at unit 1000 and a new line starts at 1001. Design authority approves |
| 3 | e.mueller | Release EBOM **A-20/B** | Both plants get a work item |
| 4 | each plant | Re-run `derive_mbom` against A-20/B | **Desired state**: 1 line updated (P-300 now ends at 1000), 1 line added (P-310 from 1001), allocations recorded against A-20/B. Plant-only lines are untouched. No duplicates |
| 5 | each plant | Release its MBOM rev B (ERP readiness, plant authority) | ERP receives all six releases |

What each plant builds, resolved from the released MBOMs:
```
plant A, unit 1000: F-8×8, P-300×2, P-301×1, S-30×1        plant A, unit 1001: F-8×8, P-301×1, P-310×2, S-30×1
plant B, unit 1000: C-243×1, F-8×8, P-300×2, P-301×1, S-30×1   plant B, unit 1001: C-243×1, F-8×8, P-301×1, P-310×2, S-30×1
```

## 4. What the user sees
- **Engineer or planner:** drafts intents in a structure editor, or asks an agent to draft them. The dry-run panel shows the diff, findings (gate violations), required approvals, and the work the change will create.
- **Approver:** the inbox shows exactly what will be signed. A later change to what they approved makes the approval stale.
- **Everyone:** "blame" on any value answers who, through which agent, under whose sponsorship, approved by whom, and under which ECN. Example from the run: plant B's P-310 line came from b.kumar → mbom-planner#B7, approved by b.weber.
- The prototype exercises all of this through its API, CLI and MCP surfaces. The workbench UI is designed but not built.

**Code changes made for this walkthrough:**
- `derive_mbom` is now true desired state. Re-running it updates lines in place, replaces lines whose pinned release changed, obsoletes lines that disappeared, records allocations to the new release, and carries find numbers and effectivity into the MBOM.
- `add_usage` accepts `properties` for tenant-defined BOM-line properties, checked against the schema.
