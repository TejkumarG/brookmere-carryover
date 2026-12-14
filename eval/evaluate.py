"""Score the tool against hand-labelled examples, check determinism and measure speed.

Usage: python3 eval/evaluate.py --pack data/pack_v2 --labels data/pack_v2/labelled_examples.jsonl --out eval/results
"""

import argparse
import hashlib
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from carryover.engine import load_config, run_pack  # noqa: E402


def load_jsonl(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def score(labels, reviews, rows):
    """Outcome per labelled, reviewed source claim.

    carried_correct, carried_wrong, queued, lost (should have carried, nothing done),
    correctly_held (nothing should carry and nothing did).
    """
    by_target = {r["claim_id"]: r for r in rows}
    carried_from = {}
    queued_from = {}
    for r in rows:
        bucket = carried_from if r["action"] == "carry" else queued_from
        for s in r["source_claim_ids"]:
            bucket.setdefault(s, []).append(r)
    details = []
    for lab in labels:
        v1, targets, rel = lab["v1_claim_id"], lab["v2_claim_ids"], lab["relation"]
        rev = reviews.get(v1)
        if rev is None:
            continue
        d = rev["decision"]
        carries = carried_from.get(v1, [])
        queued = queued_from.get(v1, [])
        wrong = [r for r in carries if r["claim_id"] not in targets]
        if rel == "same":
            ok = [r for r in carries if r["claim_id"] in targets and r["decision"] == d]
            wrong += [r for r in carries if r["claim_id"] in targets and r["decision"] != d]
            expected = "carry"
        elif rel == "split":
            ok = [r for r in carries if r["claim_id"] in targets and d == "confirmed" and r["decision"] == d]
            wrong += [r for r in carries if r["claim_id"] in targets and r not in ok]
            expected = "carry" if d == "confirmed" else "queue"
        elif rel == "merged":
            ok = []
            for r in carries:
                if r["claim_id"] in targets:
                    srcs_ok = all(reviews.get(s, {}).get("decision") == r["decision"] for s in r["source_claim_ids"])
                    (ok if srcs_ok and r["decision"] == d else wrong).append(r)
            expected = "carry_or_queue"
        else:  # meaning_changed, no_counterpart
            ok = []
            wrong += [r for r in carries if r not in wrong]
            expected = "hold"
        if wrong:
            outcome = "carried_wrong"
        elif ok:
            outcome = "carried_correct"
        elif queued:
            outcome = "queued"
        elif expected == "hold":
            outcome = "correctly_held"
        else:
            outcome = "lost"
        worst = any(r["decision"] == "confirmed" for r in wrong)
        details.append({"v1_claim_id": v1, "relation": rel, "review": d, "outcome": outcome,
                        "wrong_confirmed": worst, "rows": [r["claim_id"] + ":" + r["action"] for r in
                                                           carries + queued]})
    counts = Counter(d["outcome"] for d in details)
    return {"labelled_reviewed": len(details), "outcomes": dict(sorted(counts.items())),
            "wrong_confirmed_carries": sum(d["wrong_confirmed"] for d in details),
            "by_relation": {rel: dict(Counter(d["outcome"] for d in details if d["relation"] == rel))
                            for rel in sorted({d["relation"] for d in details})},
            "details": details}


def determinism(pack_dir, runs):
    hashes = set()
    for i in range(runs):
        out = tempfile.mkdtemp(prefix="det-")
        try:
            subprocess.run([sys.executable, "-m", "carryover", "run", "--pack", pack_dir, "--out", out],
                           cwd=ROOT, check=True, capture_output=True)
            with open(os.path.join(out, "carryover.jsonl"), "rb") as f:
                hashes.add(hashlib.sha256(f.read()).hexdigest())
            # second run into the same directory: must not change output or add ledger events
            with open(os.path.join(out, "ledger.jsonl"), "rb") as f:
                before = f.read()
            subprocess.run([sys.executable, "-m", "carryover", "run", "--pack", pack_dir, "--out", out],
                           cwd=ROOT, check=True, capture_output=True)
            with open(os.path.join(out, "carryover.jsonl"), "rb") as f:
                hashes.add(hashlib.sha256(f.read()).hexdigest())
            with open(os.path.join(out, "ledger.jsonl"), "rb") as f:
                assert f.read() == before, "rerun changed the ledger"
        finally:
            shutil.rmtree(out)
    return {"runs": runs * 2, "distinct_outputs": len(hashes), "output_sha256": sorted(hashes)}


def scaled_pack(src, dst, factor):
    """Replicate every document and claim factor times under new ids, to time larger inputs."""
    os.makedirs(dst, exist_ok=True)
    for name in os.listdir(src):
        if not name.endswith(".jsonl"):
            shutil.copy(os.path.join(src, name), dst)
    for name in ("sources.jsonl", "claims_v1.jsonl", "claims_v2.jsonl", "reviews_v1.jsonl"):
        rows = load_jsonl(os.path.join(src, name))
        with open(os.path.join(dst, name), "w") as f:
            for k in range(factor):
                for r in rows:
                    r = dict(r)
                    if "doc_id" in r:
                        r["doc_id"] = f"{r['doc_id']}-x{k}"
                    if "claim_id" in r:
                        r["claim_id"] = f"{r['claim_id']}x{k}"
                    f.write(json.dumps(r) + "\n")


def timing(pack_dir, factors, repeats):
    cfg = load_config()
    out = []
    for factor in factors:
        tmp = tempfile.mkdtemp(prefix="scale-")
        try:
            scaled_pack(pack_dir, tmp, factor)
            secs = []
            for _ in range(repeats):
                t0 = time.perf_counter()
                pack, steps = run_pack(tmp, cfg)
                secs.append(time.perf_counter() - t0)
            n = len(pack.claims[max(pack.versions)])
            med = statistics.median(secs)
            out.append({"factor": factor, "target_claims": n, "median_seconds": round(med, 4),
                        "seconds_per_1000_claims": round(med / n * 1000, 4),
                        "min_seconds": round(min(secs), 4), "max_seconds": round(max(secs), 4)})
        finally:
            shutil.rmtree(tmp)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pack", default=os.path.join(ROOT, "data", "pack_v2"))
    ap.add_argument("--labels")
    ap.add_argument("--out", default=os.path.join(ROOT, "eval", "results"))
    ap.add_argument("--determinism-runs", type=int, default=5)
    ap.add_argument("--scale", default="1,10,50")
    ap.add_argument("--repeats", type=int, default=3)
    args = ap.parse_args()
    labels_path = args.labels or os.path.join(args.pack, "labelled_examples.jsonl")

    pack, steps = run_pack(args.pack, load_config())
    rows = steps[0].rows
    reviews = {cid: r for cid, r in pack.reviews[min(pack.reviews)].items() if isinstance(r, dict)}
    result = {"labelled": score(load_jsonl(labels_path), reviews, rows)}
    result["whole_pack"] = {
        "reviews_in": len(reviews),
        "target_rows": dict(Counter(r["action"] + ":" + r.get("decision", r.get("priority", "")) for r in rows)),
        "lost_reviews": len(steps[0].lost)}
    result["determinism"] = determinism(args.pack, args.determinism_runs)
    result["timing"] = timing(args.pack, [int(x) for x in args.scale.split(",")], args.repeats)
    result["cost_per_1000_claims_usd"] = 0.0
    result["model"] = "none (deterministic rules)"
    os.makedirs(args.out, exist_ok=True)
    with open(os.path.join(args.out, "evaluation.json"), "w") as f:
        json.dump(result, f, indent=2, sort_keys=True)
    brief = {k: v for k, v in result.items() if k != "labelled"}
    brief["labelled"] = {k: v for k, v in result["labelled"].items() if k != "details"}
    print(json.dumps(brief, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
