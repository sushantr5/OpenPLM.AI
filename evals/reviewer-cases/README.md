# Reviewer eval cases

One JSON file per change that caused a real bug, plus a few known-clean changes. The nightly workflow
(`.github/workflows/nightly.yml` → `.github/scripts/reviewer_evals.py`) re-runs the AI reviewer on each one and fails
if a prompt, model or tool change makes it catch fewer bugs or raise more false alarms than `evals/baseline.json`.

```json
{
  "base": "<sha just before the buggy change>",
  "head": "<sha of the buggy change>",
  "expected": [{"file": "agenthost/runtime.py", "lines": [120, 160], "what": "resume in tick is not atomic; two ticks resume a parked run twice"}]
}
```

Use `"expected": []` for a known-clean change: any important finding on it is a false alarm.

Good first cases are the review findings fixed in fd65ed8 (listed in `REVIEW.md`): double resume of a parked run, a
stop not honoured at the park, claims on another run's change sets, abandon-on-stop as the wrong principal, agent text
shown to non-readers, one signature per signer per version. They were fixed in the same commit that added the code, so
cut a small branch that re-introduces each bug on top of fd65ed8 and use that as `head`. This repository is public:
never put private data in a case.
