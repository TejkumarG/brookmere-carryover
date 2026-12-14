#!/usr/bin/env python3
"""Build the traces/ deliverable from local Claude Code session files.

Usage: python3 traces/redact/build_traces.py [--projects-root DIR] [--match STR ...]

Discovery: every *.jsonl directly inside a project directory under
--projects-root whose file name stem is a --match value, or whose content
contains a --match value (case-insensitive), is a session. For each such
session, the directory <session-id>/ next to it (sub-agent files and their
.meta.json) is included in full. Defaults for --match: 'brookmere' and the
main session id. Files under --projects-root are only read, never modified.

Copies go to traces/claude-code/<project-dir>/<same relative layout>.
Redaction is applied to the copies only: email-like tokens whose lowercase
SHA-256 is listed in redact/patterns.json become [REDACTED]. The secret is
never stored. Outputs: redact/REDACTIONS.csv and MANIFEST.csv. Re-runnable.
"""
import argparse, csv, hashlib, json, os, re, shutil, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
TRACES = os.path.dirname(HERE)
DEFAULT_MATCH = ["brookmere", "ba51bcf6-2435-47e6-9628-d083a81db0ce"]
EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+")
SHA = lambda b: hashlib.sha256(b).hexdigest()


def load_patterns():
    with open(os.path.join(HERE, "patterns.json"), encoding="utf-8") as f:
        p = json.load(f)
    return p["replacement"], {x["sha256_lowercase"]: x["label"] for x in p["patterns"]}


def redact_line(line, repl, hashes):
    """Return (new_line, {label: count}). Tries every substring of an
    email-like token so surrounding characters cannot hide a match."""
    counts = {}
    if "@" not in line:
        return line, counts
    out, pos = [], 0
    for m in EMAIL.finditer(line):
        tok = m.group(0)
        if len(tok) > 300:
            continue
        found = None
        at = tok.index("@")
        for i in range(0, at + 1):
            for j in range(len(tok), at, -1):
                label = hashes.get(SHA(tok[i:j].lower().encode()))
                if label:
                    found = (i, j, label)
                    break
            if found:
                break
        if found:
            i, j, label = found
            out.append(line[pos:m.start() + i]); out.append(repl)
            pos = m.start() + j
            counts[label] = counts.get(label, 0) + 1
    out.append(line[pos:])
    return "".join(out), counts


def discover(root, matches):
    files, sessions = set(), []
    low = [m.lower().encode() for m in matches]
    for proj in sorted(os.listdir(root)):
        pd = os.path.join(root, proj)
        if not os.path.isdir(pd):
            continue
        for name in sorted(os.listdir(pd)):
            if not name.endswith(".jsonl"):
                continue
            p = os.path.join(pd, name)
            stem = name[:-6]
            with open(p, "rb") as f:
                data = f.read().lower()
            if stem in matches or any(m in data for m in low):
                sessions.append(p)
                files.add(p)
                sub = os.path.join(pd, stem)
                for dp, _, fn in os.walk(sub):
                    for x in fn:
                        files.add(os.path.join(dp, x))
    return sorted(files), sessions


def scan(path):
    sid_set, ts, ver = set(), [], None
    with open(path, encoding="utf-8", errors="replace") as f:
        for ln in f:
            try:
                d = json.loads(ln)
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            if d.get("sessionId"):
                sid_set.add(d["sessionId"])
            if isinstance(d.get("timestamp"), str):
                ts.append(d["timestamp"])
            if d.get("version"):
                ver = d["version"]
    return sid_set, (min(ts) if ts else ""), (max(ts) if ts else ""), ver


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--projects-root", default=os.path.expanduser("~/.claude/projects"))
    ap.add_argument("--match", nargs="*", default=DEFAULT_MATCH)
    a = ap.parse_args()
    root = os.path.abspath(a.projects_root)
    repl, hashes = load_patterns()
    try:
        cli = subprocess.run(["claude", "--version"], capture_output=True, text=True, timeout=30).stdout.split()[0]
    except Exception:
        cli = ""
    files, sessions = discover(root, a.match)
    dest_root = os.path.join(TRACES, "claude-code")
    shutil.rmtree(dest_root, ignore_errors=True)
    red_rows, man_rows, times = [], [], {}
    for src in files:
        rel = os.path.relpath(src, root)
        dst = os.path.join(dest_root, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(src, "rb") as f:
            raw = f.read()
        text = raw.decode("utf-8", errors="surrogateescape")
        lines = text.splitlines(keepends=True)
        new = []
        for n, ln in enumerate(lines, 1):
            nl, c = redact_line(ln, repl, hashes)
            for label, k in sorted(c.items()):
                red_rows.append((os.path.relpath(dst, TRACES), n, label, k))
            new.append(nl)
        with open(dst, "wb") as f:
            f.write("".join(new).encode("utf-8", errors="surrogateescape"))
    for src in files:
        rel = os.path.relpath(src, root)
        dst = os.path.join(dest_root, rel)
        parts = rel.split(os.sep)
        if src.endswith(".jsonl"):
            sids, t0, t1, ver = scan(dst)
            sid = parts[-1][:-6] if len(parts) == 2 else parts[1]
            if len(parts) > 2:
                sid = "%s/%s" % (parts[1], parts[-1][:-6])  # parent session / agent id
            times[os.path.join(os.path.dirname(rel), parts[-1][:-6])] = (t0, t1, ver)
            man_rows.append([rel, sid, t0, t1, ver, dst])
        else:
            man_rows.append([rel, None, None, None, None, dst])
    out = []
    for rel, sid, t0, t1, ver, dst in man_rows:
        if sid is None:  # .meta.json: inherit from sibling agent jsonl
            sib = times.get(rel[:-len(".meta.json")] if rel.endswith(".meta.json") else "", ("", "", None))
            p = rel.split(os.sep)
            sid = "%s/%s" % (p[1], p[-1].replace(".meta.json", ""))
            t0, t1, ver = sib
        tool = "Claude Code %s" % (ver or cli)
        with open(dst, "rb") as f:
            h = SHA(f.read())
        out.append((os.path.join("claude-code", rel), tool, sid, t0, t1, h))
    out.sort()
    with open(os.path.join(TRACES, "MANIFEST.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["path", "tool and version", "session ID", "start time", "end time", "SHA-256"])
        w.writerows(out)
    with open(os.path.join(HERE, "REDACTIONS.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["file", "line number", "label", "replacements count"])
        w.writerows(sorted(red_rows))
    print("projects root: %s" % root)
    print("match: %s" % ", ".join(a.match))
    print("sessions found: %d; files copied: %d (sub-agent jsonl: %d)" % (
        len(sessions), len(files), sum(1 for r in out if r[0].endswith(".jsonl") and "/subagents/" in r[0])))
    print("redactions: %d in %d files" % (sum(r[3] for r in red_rows), len({r[0] for r in red_rows})))
    print("installed claude CLI: %s" % (cli or "unavailable"))
    for r in out:
        print("  %s  %s  %s -> %s" % (r[0], r[2], r[3], r[4]))


if __name__ == "__main__":
    sys.exit(main())
