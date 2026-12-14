"""Build a synthetic pipeline version 3 pack from the version 2 pack, to rehearse chaining v1 -> v2 -> v3.

v3 changes (written to pipeline_changelog_v3.md):
- `owned_by` is now `owner_team`
- Rheinland P-12 renamed to RH-PMP-012
- one Rheinland and one Konkan failure report get revision 3: one failure mode corrected, one cause negated
Writes labelled_examples_v3.jsonl (v2 claim -> v3 claim, relation) as ground truth.

Usage: python3 eval/make_v3.py --pack data/pack_v2 --out /path/to/pack_v3
"""

import argparse
import csv
import hashlib
import json
import os
import shutil


def load(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def dump(path, rows):
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")


def new_id(old):
    return "d" + hashlib.sha256(("v3" + old).encode()).hexdigest()[:15]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pack", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    for name in ("claims_v1.jsonl", "reviews_v1.jsonl", "claims_v2.jsonl", "pipeline_changelog_v2.md"):
        shutil.copy(os.path.join(args.pack, name), args.out)

    sources = load(os.path.join(args.pack, "sources.jsonl"))
    claims2 = load(os.path.join(args.pack, "claims_v2.jsonl"))
    latest = {}
    for s in sources:
        if s["revision"] > latest.get(s["doc_id"], {"revision": 0})["revision"]:
            latest[s["doc_id"]] = s

    # pick one untouched failure report per region with a failure_mode and a caused_by claim
    picks = {}
    for c in claims2:
        d = c["doc_id"]
        if d.startswith("FR-") and latest[d]["revision"] == 1 and c["region"] not in picks:
            preds = {x["predicate"] for x in claims2 if x["doc_id"] == d}
            subj = {x["subject"] for x in claims2 if x["doc_id"] == d}
            if {"failure_mode", "caused_by"} <= preds and subj != {"P-12"}:
                picks[c["region"]] = d
    correct_doc, negate_doc = picks["Rheinland"], picks["Konkan"]

    edits = {}
    for c in claims2:
        if c["doc_id"] == correct_doc and c["predicate"] == "failure_mode":
            edits[correct_doc] = (c["object"], "seal leak" if c["object"] != "seal leak" else "lost prime", c)
        if c["doc_id"] == negate_doc and c["predicate"] == "caused_by" and c["polarity"] == "positive":
            edits[negate_doc] = (c["object"], None, c)

    new_sources = list(sources)
    new_text = {}
    for doc, (old_obj, new_obj, c) in edits.items():
        text = latest[doc]["text"]
        if new_obj:
            text = text.replace(f"{c['subject']} {old_obj}", f"{c['subject']} {new_obj} (corrected after site visit)", 1)
        else:
            text = text.replace(f"Root cause: {old_obj}", f"Root cause: not {old_obj}; a second inspection found it "
                                                           "intact. Cause under investigation", 1)
        row = dict(latest[doc], revision=latest[doc]["revision"] + 1, observed_at="2026-11-20T07:00:00Z", text=text)
        new_sources.append(row)
        new_text[doc] = row
    dump(os.path.join(args.out, "sources.jsonl"), new_sources)

    with open(os.path.join(args.pack, "assets.csv"), newline="") as f:
        assets = list(csv.DictReader(f))
    for a in assets:
        if a["asset_id"] == "P-12" and a["region"] == "Rheinland":
            a["asset_id"] = "RH-PMP-012"
    with open(os.path.join(args.out, "assets.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(assets[0].keys()))
        w.writeheader()
        w.writerows(assets)
    with open(os.path.join(args.pack, "asset_renames.csv")) as f:
        renames = f.read().rstrip("\n") + "\nP-12,RH-PMP-012,Rheinland,2026-10-01,CR-RH-999\n"
    with open(os.path.join(args.out, "asset_renames.csv"), "w") as f:
        f.write(renames)
    with open(os.path.join(args.out, "pipeline_changelog_v3.md"), "w") as f:
        f.write("# Extraction pipeline: version 3 (run 2026-12-01)\n\n"
                "- Vocabulary: `owned_by` is now `owner_team`.\n"
                "- Rheinland P-12 appears as RH-PMP-012 (see `asset_renames.csv`).\n"
                "- The pipeline reads the latest revision of every document.\n")

    claims3, labels = [], []
    for c in claims2:
        n = dict(c, pipeline_version="3", claim_id=new_id(c["claim_id"]), extracted_at="2026-12-01T02:00:00Z")
        if n["predicate"] == "owned_by":
            n["predicate"] = "owner_team"
        if n["subject"] == "P-12" and n["region"] == "Rheinland":
            n["subject"] = "RH-PMP-012"
        relation = "same"
        doc = new_text.get(c["doc_id"])
        if doc:
            n["doc_revision"] = doc["revision"]
            old_obj, new_obj, edited = edits[c["doc_id"]]
            if c["claim_id"] == edited["claim_id"]:
                if new_obj:
                    n["object"], n["quote"] = new_obj, f"{c['subject']} {new_obj}"
                    relation = "meaning_changed"
                else:
                    n["polarity"], n["quote"] = "negative", f"Root cause: not {old_obj}"
                    relation = "negated"
            i = doc["text"].find(n["quote"])
            n["span"] = [i, i + len(n["quote"])]
        claims3.append(n)
        labels.append({"v2_claim_id": c["claim_id"], "v3_claim_ids": [n["claim_id"]], "relation": relation})
    dump(os.path.join(args.out, "claims_v3.jsonl"), claims3)
    dump(os.path.join(args.out, "labelled_examples_v3.jsonl"), labels)
    print(json.dumps({"out": args.out, "corrected_doc": correct_doc, "negated_doc": negate_doc,
                      "claims_v3": len(claims3)}))


if __name__ == "__main__":
    main()
