# Extraction pipeline: version 2 (run 2026-09-01)

Changes since version 1 (run 2026-05-10):

- Vocabulary: `root_cause` is now `caused_by`, and `fixed_by` is now `remediated_by`.
- Claims now carry `polarity` (positive or negative), a character `span` into the source revision they were read from, and a `confidence` score.
- Quotes may now include the surrounding sentence instead of the shortest phrase.
- Crew chat: shorthand and typos in quotes are expanded (for example "pmp" becomes "pump"), and the subject is resolved to a register asset id. The `span` still points at the original chat text.
- Lists of causes are split into one claim per cause. Related statements in one sentence may be merged into one claim.
- The pipeline reads the latest revision of every document. Some documents were corrected after the version 1 run.
- Assets renamed under the new naming standard appear under their new ids (see `asset_renames.csv`).
- Claim ids are a hash of the pipeline version and the claim content, so every claim has a new id.
