"""Command line entry point: run, undo, redo, validate.

Exit codes: 0 ok, 2 input cannot be processed, 3 needs attention: queue or lost reviews above threshold, or a field
could not be mapped (outputs still written), 4 another run holds the lock.
"""

import argparse
import hashlib
import json
import os
import sys
import time
from collections import Counter

from .engine import TOOL_VERSION, load_config, run_pack
from .pack import DECISIONS, PackError, load_pack
from .store import Ledger, LockedError, dumps, remove_temp_files, run_lock, write_atomic, write_jsonl

EXIT_OK, EXIT_INPUT, EXIT_QUEUE, EXIT_LOCKED = 0, 2, 3, 4


def _code_hash():
    h = hashlib.sha256()
    pkg = os.path.dirname(os.path.abspath(__file__))
    for name in sorted(os.listdir(pkg)):
        if name.endswith(".py"):
            with open(os.path.join(pkg, name), "rb") as f:
                h.update(name.encode() + f.read())
    return h.hexdigest()


def _summary(pack, step, status_before):
    reviewed = {cid: st["kind"] for cid, st in status_before.items() if st["kind"] in ("confirmed", "rejected")}
    carried_src, queued_src = set(), set()
    for r in step.rows:
        (carried_src if r["action"] == "carry" else queued_src).update(r["source_claim_ids"])
    lost = {r["claim_id"] for r in step.lost}
    per_region = {}
    for r in step.rows:
        c = per_region.setdefault(r["region"], Counter())
        c["carry_" + r.get("decision", "")] += r["action"] == "carry"
        c["queue"] += r["action"] == "queue"
    for r in step.lost:
        per_region.setdefault(r["region"], Counter())["lost_reviews"] += 1
    return {
        "step": f"v{step.source_version}->v{step.target_version}",
        "source_claims": len(pack.claims[step.source_version]),
        "target_claims": len(pack.claims[step.target_version]),
        "reviews_in": len(reviewed),
        "reviews_in_by_decision": dict(sorted(Counter(reviewed.values()).items())),
        "target_rows": {
            "carry_confirmed": sum(1 for r in step.rows if r.get("decision") == "confirmed"),
            "carry_rejected": sum(1 for r in step.rows if r.get("decision") == "rejected"),
            "queue": sum(1 for r in step.rows if r["action"] == "queue"),
            "queue_high_priority": sum(1 for r in step.rows if r.get("priority") == "high"),
        },
        "source_reviews": {
            "carried": len(carried_src & reviewed.keys()),
            "queued_only": len((queued_src - carried_src) & reviewed.keys()),
            "lost": len(lost),
        },
        "suppressed_by_undo": len(step.suppressed),
        "carry_rules": dict(sorted(Counter(r["rule_id"] for r in step.rows if r["action"] == "carry").items())),
        "per_region": {k: dict(sorted(v.items())) for k, v in sorted(per_region.items())},
    }


def _report(summaries, final_rows, lost, issues):
    lines = ["# Review carry-over report", ""]
    for s in summaries:
        lines += [f"## Step {s['step']}", "",
                  "| Measure | Count |", "|---|---|",
                  f"| Reviews coming in | {s['reviews_in']} |",
                  f"| Target claims carried as confirmed | {s['target_rows']['carry_confirmed']} |",
                  f"| Target claims carried as rejected | {s['target_rows']['carry_rejected']} |",
                  f"| Queue (high priority) | {s['target_rows']['queue']} ({s['target_rows']['queue_high_priority']}) |",
                  f"| Reviews lost | {s['source_reviews']['lost']} |",
                  f"| Carries suppressed by undo | {s['suppressed_by_undo']} |", ""]
    queue = [r for r in final_rows if r["action"] == "queue"]
    lines += ["## Queue (final step)", ""]
    if not queue:
        lines.append("Empty.")
    for r in sorted(queue, key=lambda r: (r["priority"] != "high", r["region"], r["claim_id"])):
        lines.append(f"- **{r['claim_id']}** ({r['region']}, {r['doc_id']}, {r['priority']}): {r['reason']}")
    lines += ["", "## Reviews not carried (final step)", ""]
    for r in lost:
        lines.append(f"- {r['claim_id']} ({r['region']}, {r['doc_id']}, was {r['decision']}): {r['reason']}")
    if not lost:
        lines.append("None.")
    lines += ["", "## Input issues", ""]
    for i in issues:
        lines.append(f"- {i['kind']} in {i['file']}: {i['detail']}")
    if not issues:
        lines.append("None.")
    return "\n".join(lines) + "\n"


def load_prior(path):
    """Strictly read a carryover.jsonl from an earlier run; any malformed row stops the run (exit 2)."""
    try:
        with open(path, "rb") as f:
            lines = f.read().decode("utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as e:
        raise PackError(f"cannot read --prior-carry {path}: {e}") from e
    rows, problems = [], []
    for n, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            problems.append(f"line {n}: not JSON")
            continue
        if not isinstance(row, dict) or not isinstance(row.get("claim_id"), str):
            problems.append(f"line {n}: not an object with a claim_id")
        elif row.get("action") not in ("carry", "queue"):
            problems.append(f"line {n}: action must be carry or queue")
        elif row["action"] == "carry" and row.get("decision") not in DECISIONS:
            problems.append(f"line {n}: carried decision must be one of {DECISIONS}")
        elif "target_version" in row and (isinstance(row["target_version"], bool)
                                          or not isinstance(row["target_version"], int)):
            problems.append(f"line {n}: target_version must be an integer")
        else:
            rows.append(row)
    if problems:
        raise PackError(f"--prior-carry {path} is not a valid carry output: " + "; ".join(problems[:3]))
    if not rows:
        raise PackError(f"--prior-carry {path} has no rows")
    return rows


def _fraction(text):
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a number") from None
    if not 0 <= value <= 1:  # also rejects nan
        raise argparse.ArgumentTypeError("must be between 0 and 1")
    return value


def execute_run(pack_dir, out, config=None, prior_carry=None, max_queue_fraction=None):
    """Run the carry-over and write outputs. Returns (exit_code, result or None, messages).

    Shared by the command line and the HTTP API so both behave identically.
    """
    messages = []
    try:
        cfg = load_config(config)
        if max_queue_fraction is None:
            max_queue_fraction = cfg.get("queue_threshold_fraction", 0.25)
        with run_lock(out):
            remove_temp_files(out)
            t0 = time.perf_counter()
            ledger = Ledger(out)
            undone = ledger.undone()
            prior = load_prior(prior_carry) if prior_carry else None
            pack, steps = run_pack(pack_dir, cfg, prior_rows=prior, suppressed_ids=undone)
            elapsed = time.perf_counter() - t0
            if not steps:
                orphan = sorted(v for v in pack.reviews if not pack.claims.get(v))
                if orphan:
                    messages.append(f"nothing to do: reviews_v{orphan[0]}.jsonl has no matching "
                                    f"claims_v{orphan[0]}.jsonl; add it or pass --prior-carry")
                else:
                    messages.append("nothing to do: the pack has no later claims version than the reviewed one")
                return EXIT_INPUT, None, messages
            run_hash = hashlib.sha256(json.dumps({
                "inputs": pack.input_hashes, "tool": TOOL_VERSION, "code": _code_hash(), "config": cfg,
                "prior": sorted(dumps(r) for r in prior or []), "undone": sorted(undone)},
                sort_keys=True).encode()).hexdigest()[:16]

            from .engine import chain_status, _status_from_reviews
            _, status = chain_status(pack, prior)
            summaries = []
            for step in steps:
                summaries.append(_summary(pack, step, status))
                name = f"v{step.source_version}_to_v{step.target_version}"
                write_jsonl(os.path.join(out, "steps", f"{name}.jsonl"), step.rows)
                write_jsonl(os.path.join(out, "steps", f"{name}_lost.jsonl"), step.lost)
                status = dict(step.status)
                if pack.reviews.get(step.target_version):
                    status.update(_status_from_reviews(pack.reviews[step.target_version], step.target_version))
            final = steps[-1]
            write_jsonl(os.path.join(out, "issues.jsonl"), pack.issues)
            summary = {"run_id": run_hash, "tool_version": TOOL_VERSION, "pack": os.path.abspath(pack_dir),
                       "input_sha256": pack.input_hashes, "steps": summaries, "input_issues": len(pack.issues)}
            write_atomic(os.path.join(out, "summary.json"), json.dumps(summary, indent=2, sort_keys=True) + "\n")
            write_atomic(os.path.join(out, "report.md"), _report(summaries, final.rows, final.lost, pack.issues))
            # the scored file goes last so its presence means the run completed
            write_jsonl(os.path.join(out, "carryover.jsonl"), final.rows)
            new_events = sum(ledger.record_carries(s.rows, run_hash) for s in steps)
    except LockedError as e:
        return EXIT_LOCKED, None, [str(e)]
    except PackError as e:
        return EXIT_INPUT, None, [f"input error: {e}"]
    except (OSError, ValueError) as e:  # unreadable config, unwritable out dir
        return EXIT_INPUT, None, [f"error: {e}"]

    last = summaries[-1]
    result = {"run_id": run_hash, "out": os.path.abspath(out), "final_step": last["step"],
              "carried": last["target_rows"]["carry_confirmed"] + last["target_rows"]["carry_rejected"],
              "queue": last["target_rows"]["queue"], "lost_reviews": last["source_reviews"]["lost"],
              "new_ledger_events": new_events, "seconds": round(elapsed, 3)}
    attention = False
    for issue in pack.issues:
        if issue["kind"] in ("inferred_field_rename", "unmapped_field"):
            messages.append(f"warning: {issue['detail']}")
            attention = attention or issue["kind"] == "unmapped_field"
    if last["reviews_in"] == 0:
        messages.append("no reviews came in: nothing was carried (check reviews or --prior-carry)")
        attention = True
    reviews_in = max(last["reviews_in"], 1)
    if last["target_rows"]["queue"] / reviews_in > max_queue_fraction:
        messages.append(f"queue above threshold {max_queue_fraction:.0%} of incoming reviews")
        attention = True
    lost_limit = cfg.get("lost_threshold_fraction", 0.1)
    if last["source_reviews"]["lost"] / reviews_in > lost_limit:
        messages.append(f"reviews not carried above threshold {lost_limit:.0%} of incoming reviews; see report.md")
        attention = True
    return (EXIT_QUEUE if attention else EXIT_OK), result, messages


def cmd_run(args):
    code, result, messages = execute_run(args.pack, args.out, args.config, args.prior_carry, args.max_queue_fraction)
    if result is not None:
        print(json.dumps(result, sort_keys=True))
    for m in messages:
        print(m, file=sys.stderr)
    return code


def execute_mark(out, carry_id, by, note="", redo=False):
    """Record an undo or redo in the ledger. Returns (exit_code, message)."""
    if not os.path.isfile(os.path.join(out, "ledger.jsonl")):
        return EXIT_INPUT, f"no ledger in {out}: run the tool there first"
    ledger = Ledger(out)
    try:
        with run_lock(out):
            fn = ledger.redo if redo else ledger.undo
            changed = fn(carry_id, by, note)
    except KeyError as e:
        return EXIT_INPUT, str(e).strip("'")
    except LockedError as e:
        return EXIT_LOCKED, str(e)
    verb = "redo" if redo else "undo"
    return EXIT_OK, f"{verb} {'recorded' if changed else 'already in effect'} for {carry_id}; rerun to apply"


def cmd_undo(args, redo=False):
    code, message = execute_mark(args.out, args.carry_id, args.by, args.note, redo)
    print(message, file=sys.stderr if code else sys.stdout)
    return code


def cmd_validate(args):
    try:
        pack = load_pack(args.pack)
    except PackError as e:
        print(f"input error: {e}", file=sys.stderr)
        return EXIT_INPUT
    print(json.dumps({"versions": pack.versions, "reviews": {v: len(r) for v, r in pack.reviews.items()},
                      "issues": pack.issues}, indent=2))
    return EXIT_OK


def main(argv=None):
    ap = argparse.ArgumentParser(prog="carryover", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="carry reviews through every claims version in a pack")
    r.add_argument("--pack", required=True)
    r.add_argument("--out", default="out")
    r.add_argument("--config")
    r.add_argument("--prior-carry", help="carryover.jsonl from an earlier run, used as the starting reviews")
    r.add_argument("--max-queue-fraction", type=_fraction, default=None)
    for name in ("undo", "redo"):
        u = sub.add_parser(name, help=f"{name} one carried review (takes effect on the next run)")
        u.add_argument("--out", default="out")
        u.add_argument("--carry-id", required=True)
        u.add_argument("--by", required=True)
        u.add_argument("--note", default="")
    v = sub.add_parser("validate", help="check a pack and list input issues")
    v.add_argument("--pack", required=True)
    args = ap.parse_args(argv)
    if args.cmd == "run":
        return cmd_run(args)
    if args.cmd in ("undo", "redo"):
        return cmd_undo(args, redo=args.cmd == "redo")
    return cmd_validate(args)
