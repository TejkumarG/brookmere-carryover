"""Measure recorded working time from the session traces.

Active time = sum of gaps between consecutive events in each session file, ignoring any gap longer
than --idle-minutes (default 15). Wall-clock span is reported too. Sub-agent sessions run in parallel
with the main session, so only the main session counts towards hours; they are listed separately.

Usage: python3 traces/redact/hours.py
"""

import argparse
import datetime as dt
import glob
import json
import os

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def stamps(path):
    out = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                t = json.loads(line).get("timestamp")
            except (ValueError, AttributeError):
                continue
            if t:
                out.append(dt.datetime.fromisoformat(t.replace("Z", "+00:00")))
    return sorted(out)


def active(ts, idle):
    total = dt.timedelta()
    for a, b in zip(ts, ts[1:]):
        if b - a <= idle:
            total += b - a
    return total


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--idle-minutes", type=int, default=15)
    args = ap.parse_args()
    idle = dt.timedelta(minutes=args.idle_minutes)
    files = sorted(glob.glob(os.path.join(HERE, "claude-code", "**", "*.jsonl"), recursive=True))
    main_files = [f for f in files if "subagents" not in f]
    for f in main_files:
        ts = stamps(f)
        print(f"main session {os.path.basename(f)}: {ts[0]:%Y-%m-%d %H:%M} to {ts[-1]:%Y-%m-%d %H:%M} UTC, "
              f"active {active(ts, idle).total_seconds() / 3600:.1f} h "
              f"(gaps over {args.idle_minutes} min excluded), wall clock {(ts[-1] - ts[0]).total_seconds() / 3600:.1f} h")
    subs = [f for f in files if "subagents" in f]
    sub_hours = sum(active(stamps(f), idle).total_seconds() for f in subs) / 3600
    print(f"{len(subs)} sub-agent sessions, {sub_hours:.1f} h of agent time in total (ran in parallel; not added to hours)")


if __name__ == "__main__":
    main()
