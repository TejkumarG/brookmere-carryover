# Decision note: review carry-over

## Main choices

1. **Deterministic rules, no model.** The brief ranks a wrong carry above a lost review, and requires identical reruns and an explanation for every carry. Rules gave one distinct output across 20 runs, cost nothing and take about 0.05 to 0.07 s per 1,000 claims on a laptop.
2. **Text anchoring plus revision diff as the core evidence.** A review carries only when the new claim is anchored to the same source text, names the same asset, field and object, and keeps the same polarity. A character diff between document revisions shows whether the reviewed text survived unchanged.
3. **Fail closed.** Any rule that is unsure queues the claim with a reason, or leaves it not carried. No rule turns uncertainty into a carry.
4. **Per-region partitioning.** The region is part of every match key, and the writer asserts that no row links two regions. P-05 Rheinland and P-05 Konkan never meet.
5. **Append-only ledger.** Each carry has a stable `carry_id`. Undo and redo are ledger entries, so they can be audited, and applying the same entry twice changes nothing. Writes are atomic and a lock blocks concurrent runs, so a halted run restarts safely.
6. **Chaining.** Each step treats carried reviews as the input for the next version. Open queue items move forward as queue items, never as reviews, so v3 cannot quietly settle a v2 question.

## What I rejected

- **An LLM or embedding similarity as the decider.** It is not reproducible, cannot explain why it decided, and is exposed to text planted in documents (SB-2026-14, CH-KO-0010). Similar wording is not evidence that the claim still holds.
- **Confidence thresholds.** A labelled "same" crew chat claim (CH-RH-0004) has confidence 0.41. Confidence describes the extraction, not whether a review still applies.
- **Quote equality.** 19 v2 chat quotes are expanded on purpose and differ from the span text. Requiring equality would lose correct carries.
- **Carrying rejections onto split parts.** A rejected list may be wrong in one item only. These 4 cases go to the queue.
- **100% automatic carry.** On this pack it would carry 13 high-risk cases: 5 negated causes, 5 corrected reports and 3 merges of mixed reviews.

## Ranked risks

1. **Unseen change types in the hidden set or v3** (new field, rename pattern or document type). Mitigation: renames are read from the changelog in several phrasings, inferred from the data only when unambiguous, and otherwise reported with exit code 3. Unverified: live v3 behaviour.
2. **Labels seen during profiling.** The 40 labels are not a blind holdout, so 25 correct, 0 wrong and 0 lost are indicative. Mitigation: rules come from the changelog and source text, not the labels. An independent agent labelled 60 further claims blind and agreed with the tool on all 60. Unverified: accuracy on the hidden set.
3. **Shorthand dictionary coverage.** New crew chat slang will not normalise. Mitigation: unmatched shorthand produces no carry, and ambiguous assets queue. Unverified: the rate of reviews lost to new slang.
4. **Split and merge detection relies on " and " and ", " separators.** Other list forms (semicolons, "plus", line breaks) will not be read as splits or merges. Mitigation: they fall to not carried or queue, never to a wrong carry. Unverified: list forms beyond this pack.
5. **Synthetic v3 built by the same author.** It caught both planted changes and lost nothing (249 carried, 19 queued), but it tests only changes I anticipated. Unverified: the live v3.
6. **Character diff on heavily rewritten documents.** Large rewrites can break the mapping from old to new text. Mitigation: any edit inside the reviewed text or its sentence blocks the carry. A red-team agent found 11 wrong carries on crafted inputs before this check and the stricter object comparison were added; all 11 now queue. Unverified: queue growth on heavily rewritten documents.

Hours spent: about 3 hours of recorded session time (2.6 h measured on 15 December, before final presentation prep), plus any time declared in traces/OFFLINE.md. Recompute with `python3 traces/redact/hours.py`.
Author: Tej Kumar
