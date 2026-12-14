---
description: Run unit tests and the evaluation, and flag regressions
---
Run the full verification for the carry-over tool. Extra notes from the user: $ARGUMENTS

1. Run `python3 -m unittest discover -s tests`. Report pass or fail counts. If anything fails, show the failure and stop.
2. Before the evaluation, copy the committed eval/results/evaluation.json to a temp file (use `git show HEAD:eval/results/evaluation.json` if the working copy is already modified).
3. Run `python3 eval/evaluate.py`.
4. From eval/results/evaluation.json report: the labelled outcomes (carried, queued, lost, by label), wrong_confirmed_carries, the determinism result, and timing.
5. Compare each of these against the committed copy. Flag any regression: wrong_confirmed_carries above 0 or higher than before, more lost reviews, a larger queue, determinism failing, or timing clearly slower. State "no regression" only if every figure is equal or better.
6. Restore nothing and commit nothing. Say whether eval/results/evaluation.json now differs from the committed version.

Report honestly, including figures that got worse.
