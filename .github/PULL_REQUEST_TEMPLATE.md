## What this changes and why

<!-- Link the issue this addresses, e.g. "Closes #12". -->

## Checklist
- [ ] I have read and agree to the [contributor license agreement](https://github.com/sushantr5/OpenPLM.AI/blob/main/CLA.md). <!-- Required: see CONTRIBUTING.md. The CLA is a draft; until it is final, code contributions cannot be merged. -->
- [ ] Tests pass:
  - `cd engine && python -m unittest discover -s tests -p "test_*.py"`
  - `python -m unittest discover -s tests -p "test_*.py"`
  - `node --test tests/js/*.mjs`
- [ ] New source files start with the license header (`python tools/add_license_headers.py --check`).
- [ ] No confidential engineering data, credentials or personal information is included.
