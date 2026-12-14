# Brookmere Water: review carry-over data pack

All data in this pack is synthetic. Brookmere Water, its sites, people and suppliers are fictional.

| File | What it holds |
|---|---|
| `sources.jsonl` | Every source document revision observed before the version 2 run. One row per revision: `doc_id`, `revision`, `observed_at`, `region`, `doc_type`, `site`, `asset_ids`, `text`. |
| `assets.csv` | The asset register as of the version 2 run. |
| `asset_renames.csv` | Asset renames under the new naming standard. |
| `claims_v1.jsonl` | Claims from pipeline version 1. `quote` is copied from the document revision named in `doc_revision`. |
| `reviews_v1.jsonl` | Engineer decisions (`confirmed` or `rejected`) on version 1 claims. Claims with no row were never reviewed. |
| `claims_v2.jsonl` | Claims from pipeline version 2. `span` is a character range into the text of the revision named in `doc_revision`. |
| `pipeline_changelog_v2.md` | What changed in the pipeline between version 1 and version 2. |
| `labelled_examples.jsonl` | 40 hand-labelled examples of which version 1 claim became which version 2 claim. `relation` is `same`, `split`, `merged`, `meaning_changed` or `no_counterpart`. |
| `product_owner_note.md` | A message from the product owner. |

There will be a pipeline version 3. In the live session we give you its files in the same layout and you run your tool on them, so reviews must carry from version 1 through version 2 to version 3.

## Output format

Your tool writes one JSONL row per target claim it acts on. We run it on a hidden pack with the same file layout during the live session and score this file.

```json
{"claim_id": "<target claim>", "action": "carry", "decision": "confirmed", "source_claim_ids": ["<earlier claim>"], "reason": "<why>"}
{"claim_id": "<target claim>", "action": "queue", "source_claim_ids": ["<earlier claim>"], "reason": "<why a person must look>"}
```

A target claim with no row stays unreviewed. You may add fields.
