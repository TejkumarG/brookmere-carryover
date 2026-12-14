"""Load and validate a pack directory.

Bad rows are quarantined with an issue record, never silently used.
"""

import csv
import hashlib
import json
import os
import re
from dataclasses import dataclass, field

DECISIONS = ("confirmed", "rejected")
CLAIM_REQUIRED = ("claim_id", "region", "doc_id", "doc_revision", "subject", "predicate", "object", "quote")
SOURCE_REQUIRED = ("doc_id", "revision", "region", "text")


class PackError(Exception):
    """A pack cannot be processed at all (missing required file)."""


@dataclass
class Pack:
    root: str
    sources: dict = field(default_factory=dict)        # (doc_id, revision) -> row
    latest_revision: dict = field(default_factory=dict)  # doc_id -> int
    assets: dict = field(default_factory=dict)          # (region, asset_id) -> row
    renames: dict = field(default_factory=dict)         # (region, old_id) -> final new_id
    claims: dict = field(default_factory=dict)          # version -> {claim_id: row}
    reviews: dict = field(default_factory=dict)         # version -> {claim_id: row or CONFLICT}
    changelogs: dict = field(default_factory=dict)      # version -> text
    issues: list = field(default_factory=list)
    input_hashes: dict = field(default_factory=dict)

    @property
    def versions(self):
        return sorted(self.claims)

    def issue(self, kind, file, detail, **extra):
        row = {"kind": kind, "file": file, "detail": detail}
        row.update(extra)
        self.issues.append(row)


CONFLICT = "conflict"


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_jsonl(pack, path):
    name = os.path.basename(path)
    rows = []
    for n, line in _lines(pack, path):
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except (ValueError, RecursionError) as e:
            pack.issue("malformed_json", name, str(e)[:200], line=n)
            continue
        if not isinstance(row, dict):
            pack.issue("malformed_row", name, "row is not an object", line=n)
            continue
        rows.append((n, row))
    return rows


def _open_bytes(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError as e:
        raise PackError(f"cannot read {os.path.basename(path)}: {e.strerror or e}") from e


def _lines(pack, path):
    """Yield (line number, text) decoding each line on its own; undecodable lines become issues."""
    name = os.path.basename(path)
    data = _open_bytes(path)
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    for n, raw in enumerate(data.splitlines(), 1):
        try:
            yield n, raw.decode("utf-8")
        except UnicodeDecodeError as e:
            pack.issue("bad_encoding", name, f"line is not valid UTF-8 ({e.reason})", line=n)


def _read_csv(pack, path):
    name = os.path.basename(path)
    text = "\n".join(line for _, line in _lines(pack, path))
    rows = []
    for n, r in enumerate(csv.DictReader(text.splitlines()), 2):
        if None in r or any(v is None for v in r.values()):
            pack.issue("bad_csv_row", name, "row has a different number of columns than the header", line=n)
            continue
        rows.append({k.strip(): v.strip() for k, v in r.items()})
    return rows


def _as_int(value):
    """Integer from an int or a digit string; None otherwise (bools and fractions are rejected)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value)
    return None


def _wrong_types(row, str_fields):
    return [k for k in str_fields if not isinstance(row.get(k), str) or not row[k].strip()]


def _versioned(root, pattern):
    out = {}
    for name in sorted(os.listdir(root)):
        m = re.fullmatch(pattern, name)
        if m:
            out[int(m.group(1))] = os.path.join(root, name)
    return out


def load_pack(root):
    if not os.path.isdir(root):
        raise PackError(f"pack directory not found: {root}")
    pack = Pack(root=root)
    claim_files = _versioned(root, r"claims_v(\d+)\.jsonl")
    if len(claim_files) < 1:
        raise PackError("no claims_v<N>.jsonl files in pack")
    for required in ("sources.jsonl", "assets.csv"):
        if not os.path.exists(os.path.join(root, required)):
            raise PackError(f"required file missing: {required}")

    tracked = ["sources.jsonl", "assets.csv", "asset_renames.csv"]
    tracked += [os.path.basename(p) for p in claim_files.values()]
    review_files = _versioned(root, r"reviews_v(\d+)\.jsonl")
    tracked += [os.path.basename(p) for p in review_files.values()]
    changelog_files = _versioned(root, r"pipeline_changelog_v(\d+)\.md")
    tracked += [os.path.basename(p) for p in changelog_files.values()]
    for name in sorted(tracked):
        path = os.path.join(root, name)
        if os.path.exists(path):
            try:
                pack.input_hashes[name] = _sha256(path)
            except OSError as e:
                raise PackError(f"cannot read {name}: {e.strerror or e}") from e

    _load_sources(pack, os.path.join(root, "sources.jsonl"))
    _load_assets(pack, os.path.join(root, "assets.csv"))
    _load_renames(pack, os.path.join(root, "asset_renames.csv"))
    for v, path in sorted(claim_files.items()):
        pack.claims[v] = _load_claims(pack, path)
    for v, path in sorted(review_files.items()):
        pack.reviews[v] = _load_reviews(pack, path, pack.claims.get(v, {}))
    for v, path in sorted(changelog_files.items()):
        pack.changelogs[v] = "\n".join(line for _, line in _lines(pack, path))
    return pack


def _load_sources(pack, path):
    seen = {}
    bad_docs = set()
    for n, row in _read_jsonl(pack, path):
        missing = [k for k in SOURCE_REQUIRED if k not in row]
        if missing:
            pack.issue("missing_field", "sources.jsonl", f"missing {missing}", line=n)
            continue
        bad = _wrong_types(row, ("doc_id", "region")) + (["text"] if not isinstance(row["text"], str) else [])
        assets = row.get("asset_ids", [])
        if not isinstance(assets, list) or not all(isinstance(a, str) for a in assets):
            bad.append("asset_ids")
        if bad:
            pack.issue("bad_value", "sources.jsonl", f"wrong type or empty: {bad}", line=n)
            continue
        row["asset_ids"] = assets
        row["revision"] = _as_int(row["revision"])
        if row["revision"] is None:
            pack.issue("bad_value", "sources.jsonl", "revision is not an integer", line=n)
            continue
        key = (row["doc_id"], row["revision"])
        if key in seen:
            if seen[key]["text"] != row["text"] or seen[key]["region"] != row["region"]:
                pack.issue("conflicting_revision", "sources.jsonl",
                           f"{key[0]} revision {key[1]} appears twice with different content", doc_id=key[0])
                bad_docs.add(key[0])
            continue
        seen[key] = row
    regions = {}
    for (doc, rev), row in seen.items():
        regions.setdefault(doc, set()).add(row["region"])
    for doc, rs in regions.items():
        if len(rs) > 1:
            pack.issue("region_conflict", "sources.jsonl", f"{doc} revisions disagree on region {sorted(rs)}", doc_id=doc)
            bad_docs.add(doc)
    for key, row in seen.items():
        if key[0] in bad_docs:
            continue
        pack.sources[key] = row
        pack.latest_revision[key[0]] = max(pack.latest_revision.get(key[0], 0), key[1])


def _load_assets(pack, path):
    for row in _read_csv(pack, path):
        key = (row.get("region", ""), row.get("asset_id", ""))
        if not all(key):
            pack.issue("bad_asset_row", "assets.csv", f"missing region or asset_id: {row}")
            continue
        if key in pack.assets:
            pack.issue("duplicate_asset", "assets.csv", f"{key} listed twice; first kept")
            continue
        pack.assets[key] = row


def _load_renames(pack, path):
    if not os.path.exists(path):
        return
    direct = {}
    for row in _read_csv(pack, path):
        key = (row.get("region", ""), row.get("old_id", ""))
        new = row.get("new_id", "")
        if not all(key) or not new:
            pack.issue("bad_rename_row", "asset_renames.csv", f"incomplete row: {row}")
            continue
        if key in direct and direct[key] != new:
            pack.issue("conflicting_rename", "asset_renames.csv", f"{key} renamed to both {direct[key]} and {new}")
            direct[key] = None
            continue
        direct[key] = new
    for (region, old), new in sorted(direct.items(), key=lambda kv: (kv[0], kv[1] or "")):
        if new is None:
            continue
        if (region, old) in pack.assets and (region, new) in pack.assets:
            pack.issue("rename_collision", "asset_renames.csv",
                       f"{old} -> {new} in {region}: both are separate assets in the register; rename ignored")
            continue
        seen = {old}
        cur = new
        while (region, cur) in direct and direct[(region, cur)] is not None:
            cur = direct[(region, cur)]
            if cur in seen:
                pack.issue("rename_cycle", "asset_renames.csv", f"rename cycle through {old} in {region}")
                cur = None
                break
            seen.add(cur)
        if cur is not None:
            pack.renames[(region, old)] = cur


def _load_claims(pack, path):
    name = os.path.basename(path)
    out = {}
    dup = set()
    for n, row in _read_jsonl(pack, path):
        missing = [k for k in CLAIM_REQUIRED if k not in row]
        if missing:
            pack.issue("missing_field", name, f"missing {missing}", line=n)
            continue
        bad = _wrong_types(row, [k for k in CLAIM_REQUIRED if k != "doc_revision"])
        if row.get("polarity") not in (None, "positive", "negative"):
            bad.append("polarity")
        if bad:
            pack.issue("bad_value", name, f"wrong type or empty: {bad}", line=n)
            continue
        row["doc_revision"] = _as_int(row["doc_revision"])
        if row["doc_revision"] is None:
            pack.issue("bad_value", name, "doc_revision is not an integer", line=n, claim_id=row["claim_id"])
            continue
        cid = row["claim_id"]
        if cid in out or cid in dup:
            if cid in out and out[cid] == row:
                continue
            pack.issue("duplicate_claim_id", name, f"{cid} appears with different content; quarantined", claim_id=cid)
            out.pop(cid, None)
            dup.add(cid)
            continue
        doc = pack.sources.get((row["doc_id"], row["doc_revision"]))
        if doc is None:
            pack.issue("unknown_source", name, f"{row['doc_id']} revision {row['doc_revision']} not in sources",
                       claim_id=cid)
            continue
        if doc["region"] != row["region"]:
            pack.issue("region_mismatch", name,
                       f"claim region {row['region']} but document region {doc['region']}", claim_id=cid)
            continue
        span = row.get("span")
        if span is not None:
            ok = (isinstance(span, list) and len(span) == 2 and all(isinstance(x, int) for x in span)
                  and 0 <= span[0] < span[1] <= len(doc["text"]))
            if not ok:
                pack.issue("bad_span", name, f"span {span} invalid for document text", claim_id=cid)
                continue
        out[cid] = row
    return out


def _load_reviews(pack, path, claims):
    name = os.path.basename(path)
    out = {}
    for n, row in _read_jsonl(pack, path):
        cid = row.get("claim_id")
        decision = row.get("decision")
        if not isinstance(cid, str):
            pack.issue("bad_value", name, "claim_id is not a string", line=n)
            continue
        if decision not in DECISIONS:
            pack.issue("bad_decision", name, f"decision {decision!r} not in {DECISIONS}", line=n, claim_id=cid)
            continue
        if cid not in claims:
            pack.issue("review_unknown_claim", name, f"review for unknown claim {cid}", line=n, claim_id=cid)
            continue
        prev = out.get(cid)
        if prev is None:
            out[cid] = row
        elif prev is not CONFLICT and prev["decision"] != decision:
            pack.issue("conflicting_reviews", name, f"{cid} has both confirmed and rejected reviews", claim_id=cid)
            out[cid] = CONFLICT
    return out
