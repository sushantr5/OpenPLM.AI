# Contributing to OpenPLM.AI

Thank you for your interest. Issues, questions, bug reports and ideas are welcome:
[open an issue](https://github.com/sushantr5/OpenPLM.AI/issues).

## Code contributions need a contributor license agreement
OpenPLM.AI is dual-licensed: under the [AGPL-3.0](LICENSE) and under a [commercial license](COMMERCIAL.md). To keep
offering both, the copyright holder must be able to license every line of the code under both. So **before a pull
request can be merged, its author must agree to the [contributor license agreement](CLA.md)** (CLA). You keep the
copyright in your contribution; the CLA gives the project the right to license it under the AGPL-3.0 and commercially.

**Status:** the CLA is a draft awaiting legal review. Until it is final, pull requests with code cannot be merged;
please open an issue describing the change instead.

If your employer has rights in your work (many employment contracts give it), your employer must agree to the CLA too,
or confirm in writing that it claims no rights in the contribution.

## How to contribute (once the CLA is final)
1. Open an issue first for anything larger than a small fix, so we can agree on the approach.
2. Keep the project's constraints: standard-library Python, no build step for the web UI, every write to the record
   through a change set.
3. Add tests. Before opening a pull request, run:
   ```bash
   cd engine && python -m unittest discover -s tests -p "test_*.py"
   python -m unittest discover -s tests -p "test_*.py"
   node --test tests/js/*.mjs
   ```
4. Start each new source file with the license header used in the existing files:
   ```python
   # SPDX-License-Identifier: AGPL-3.0-only
   # Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
   ```
5. In the pull request, state that you agree to the CLA (for example: "I have read and agree to CLA.md").

## Engine changes
`engine/` is a snapshot of the engine, which is developed in a separate research workspace. Changes to `engine/` are
welcome as issues or pull requests; the maintainer applies them upstream and refreshes the snapshot with
`tools/sync_engine.py`.
