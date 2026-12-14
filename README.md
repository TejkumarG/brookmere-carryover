# Brookmere Water: review carry-over

Carries engineer reviews (`confirmed` / `rejected`) from one extraction pipeline version to the next, and on through later versions (v1 to v2 to v3). The tool is deliberately conservative. It carries a review only when the new claim is anchored to the same unchanged source text, names the same asset, field and object, and keeps the same polarity. Uncertain cases go to a short queue with a reason. Everything else is reported as not carried.

## Run it

```sh
git clone <repo> && cd brookmere-carryover
./run.sh                                  # data/pack_v2 -> out/
```

Other packs (for example the hidden set or version 3):

```sh
./run.sh /path/to/pack out_v3             # chains every claims_v<N>.jsonl it finds
./run.sh /path/to/pack out_v3 --prior-carry out/carryover.jsonl   # pack holds only v2 + v3
```

**Requirements:** Python 3.10 or later, standard library only. No model, no network, no GPU. Developed and timed on an Apple M3 laptop with 8 GB RAM.

**Exit codes:** `0` ok. `2` input cannot be processed (missing or unreadable file, invalid `--prior-carry`, bad config, output folder not writable). `3` needs attention: the queue is above `queue_threshold_fraction` or lost reviews are above `lost_threshold_fraction` of incoming reviews, a field could not be mapped, or no reviews came in. Outputs are still written, so a release pipeline can gate on it. `4` another run holds the lock.

## Optional HTTP API (FastAPI)

The command line above needs no packages. For callers that prefer HTTP, a thin FastAPI layer runs the same engine through the same function and writes the same files:

```sh
pip install -r requirements-api.txt       # fastapi 0.128, uvicorn 0.40
./serve.sh                                # http://127.0.0.1:8000/docs (Swagger UI)
```

| Endpoint | Purpose |
|---|---|
| `POST /runs` | Run on `pack_dir`, write to `out_dir` (optional `prior_carry`, `max_queue_fraction`). Returns `status` ok / needs_attention / input_error, matching exit codes 0 / 3 / 2; 409 if locked |
| `GET /runs/summary`, `/runs/rows`, `/runs/queue`, `/runs/lost`, `/runs/issues` | Read the outputs of the last run in `out_dir` (rows filter by `action` and `region`) |
| `POST /carries/undo`, `POST /carries/redo` | Record an undo or redo in the ledger; applied on the next run |
| `GET /packs/validate` | Check a pack without running |
| `GET /health` | Liveness |

The API reads and writes local folders named in the request, so it listens on localhost only and has no authentication. It is not meant to be exposed on a network.

## What it writes (`out/`)

| File | Content |
|---|---|
| `carryover.jsonl` | The scored file. One row per target claim acted on, in the README format (`claim_id`, `action`, `decision`, `source_claim_ids`, `reason`), plus `rule_id`, `relation`, `evidence`, `origin_reviews`, `carry_id`, `priority`, `warnings` |
| `steps/v1_to_v2.jsonl`, `steps/v2_to_v3.jsonl` | The rows for each step of the chain, plus `*_lost.jsonl` (reviews not carried, with reasons) |
| `summary.json` | Counts per step and region, run id, input hashes. For machines |
| `report.md` | Queue, lost reviews and input issues. For people |
| `issues.jsonl` | Input rows quarantined by validation |
| `ledger.jsonl` | Append-only record of carries applied, undos and redos |

## Undo a carried review

```sh
python3 -m carryover undo --out out --carry-id <carry_id> --by "<engineer>" --note "why"
./run.sh                                  # the next run drops that carry and records it as suppressed
python3 -m carryover redo --out out --carry-id <carry_id> --by "<engineer>"
```

## How matching works

1. **Load and validate.** Malformed rows, duplicate ids, unknown documents, spans out of range, claims whose region differs from their document, and conflicting reviews are quarantined and listed in `issues.jsonl`. A missing required file stops the run with exit code 2.
2. **Normalise.** Field renames come from the changelog ("`a` is now `b`", "renamed `a` to `b`", "`a` -> `b`" and similar) and from `config/default.json`, composed across versions. A stated rename is ignored if the old field is still in use. A field that disappears with no stated rename is mapped only when the data shows it unambiguously (at least 90% of matching claims, same asset and object), and that is logged. Otherwise it is reported as unmapped and the run exits 3. Assets are resolved per region: renames, plus crew-chat shorthand such as `P5` to `P-05`. A shorthand that could mean a sibling asset in service on the message date (for example V-04 and V-04A) is marked ambiguous. Objects are normalised with a shorthand dictionary.
3. **Anchor.** Each old claim's quote is located in its document revision. When the document changed, the old range is mapped onto the new revision with a character diff, which records whether the quoted text and the whole sentence around it survived unchanged. An edit next to the quote, such as "... was ruled out", blocks the carry.
4. **Match.** Within a region, document, asset and field, an old claim is linked to a new claim whose span overlaps the mapped anchor.
5. **Decide**, with the rule recorded in `rule_id`. Objects are compared in word order with numbers kept whole; filler words are dropped only for informal shorthand text. A claim whose asset is not listed in its document, or a new version that states both a claim and its negation, goes to the queue.

| Situation | Outcome |
|---|---|
| Same object, anchor unchanged (`R-SAME`, or `R-SAME-NORMALISED` after shorthand expansion) | carry the decision |
| Confirmed list split into one claim per item (`R-SPLIT`) | carry `confirmed` to each item |
| Rejected list split | queue: the rejection may apply to one item only |
| Merged claim, every part confirmed (`R-MERGED`) | carry `confirmed` |
| Merged claim, parts differ or a part is unreviewed | queue (high priority if any part was confirmed) |
| Source corrected after a confirmed review | queue, high priority |
| New revision negates a confirmed claim | queue, high priority |
| Ambiguous asset, conflicting reviews, item still in an earlier queue | queue |
| No counterpart (for example a wrong-field extraction the new pipeline dropped) | not carried; listed in `*_lost.jsonl` |

Regions are separate by construction: the match key includes the region, and the writer asserts that no row links claims from two regions. Text inside documents is treated as data. Documents containing reviewer-directed text (two in this pack: SB-2026-14 and CH-KO-0010) get a warning on their rows, and that text has no effect on any decision.

## Results on the provided pack

From `eval/results/evaluation.json` (regenerate with `python3 eval/evaluate.py`):

| Measure | Value |
|---|---|
| Labelled reviewed examples (of 40) | 32 |
| Carried correctly | 25 |
| Carried wrongly | 0 (0 wrong `confirmed`) |
| Queued | 3 (2 corrected sources, 1 mixed merge) |
| Correctly not carried (no counterpart) | 4 |
| Lost (should have carried, did not) | 0 |
| Whole pack: 271 reviews in | 251 target claims carried (225 confirmed, 26 rejected), 17 queued (13 high priority), 4 reviews not carried |
| Determinism | 20 runs, 1 distinct output |
| Time per 1,000 claims | about 0.06 s (371 claims), 0.08 s (18,550 claims, pack replicated 50 times) |
| Cost per 1,000 claims | 0 (no model, no paid service) |

Synthetic version 3 (`eval/make_v3.py`: a field rename, an asset rename, one corrected and one negated report): 249 carried, 19 queued (the 17 still-open v2 items plus the 2 planted changes, both caught), 0 lost. See `eval/results/synthetic_v3_chain_summary.json`.

**Limits of this evaluation.** The 40 labels are a small set, and I saw their relation types while profiling the data, so they are not a fully blind holdout. The rules were written from the changelog and the source texts rather than tuned to the labels, but treat these numbers as indicative. The synthetic v3 was generated by me and tests only the change types I anticipated.

## Tests

```sh
python3 -m unittest discover -s tests
```

The 32 tests (4 of them for the API, skipped if FastAPI is not installed) cover the labelled examples, region isolation (including a same-id twin in the other region), identical reruns, restart after a torn ledger line and a stale lock, undo and redo, malformed and duplicate rows, conflicting reviews, bad spans, injected instructions, the v1 to v3 chain, a `--prior-carry` run matching the full chain, changelog wording variants, and a regression test for each wrong carry found by the independent test agents.

## Independent testing

Three separate agents tested the tool without being told how it works:

| Agent | What it did | Found | Status |
|---|---|---|---|
| Blind audit | Hand-labelled 60 reviewed claims outside the 40 labels before reading the code, then built five v3 variants | 60 of 60 agreed. Unstated or differently worded field renames lost up to 135 reviews with exit 0 | Fixed: wider parsing, safe inference, loud failure |
| Wrong-carry hunt | 25 crafted perturbations | 11 wrong carries: meaning changed next to the quote, numbers or word order ignored, filler words dropped from formal text, claim and its negation both present, stale asset, rename onto an existing asset, "wear and tear" split, withdrawn rename in changelog prose. No cross-region carry possible | All fixed; each has a regression test |
| Robustness | Environment variance, 80 random kills mid-run, up to 6 concurrent runs, about 120 malformed inputs | Determinism, restart and locking held. Malformed input and bad `--prior-carry` files caused tracebacks or silent zero-carry runs | Fixed: 0 tracebacks on rerun; bad `--prior-carry` exits 2 |

All fixes left the results on the provided pack unchanged.

## Layout

```
carryover/   pack.py (load, validate)  text.py (normalise, align)  assets.py (asset resolution)
             engine.py (match, decide, chain)  store.py (atomic writes, lock, ledger)  cli.py
config/      default.json: field renames, shorthand, queue threshold
eval/        evaluate.py, make_v3.py, results/
tests/       test_carryover.py
data/pack_v2 the candidate pack as received
```
