## What and why
<!-- One paragraph. Link the issue this addresses, e.g. "Closes #12". -->

## Requirements
<!-- Implements: WB-SEC-04, ... (IDs from docs/specs/), or "none" for a refactor. New requirements: link the spec PR. -->

## Testing
<!-- The commands you ran and their real output (agents: paste it, do not summarise). Screenshots for UI changes. -->
- [ ] `cd engine && python -m unittest discover -s tests -p "test_*.py"`
- [ ] `python -m unittest discover -s tests -p "test_*.py"`
- [ ] `node --test tests/js/*.mjs`
- [ ] `python .github/scripts/traceability.py --strict`

## Risk
<!-- low / medium / high + why. The setting or agent configuration that keeps it off by default, if any. -->

## How to revert
<!-- One step: revert the commit, or turn the setting off. -->

## Upstream
<!-- engine/ changed? "Applied in the research workspace" or "Not yet applied". Otherwise "No engine change". -->

## Checklist
- [ ] I have read and agree to CLA.md, the [contributor license agreement](https://github.com/sushantr5/OpenPLM.AI/blob/main/CLA.md). <!-- Required for contributors other than the maintainer: see CONTRIBUTING.md. The CLA is a draft; until it is final, code contributions cannot be merged. -->
- [ ] New source files start with the license header (`python tools/add_license_headers.py --check`).
- [ ] No confidential engineering data, credentials or personal information is included.

<!-- Agent PRs: the GitHub login of the maintainer who asked for this change. -->
Prompted-by: @
