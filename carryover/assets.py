"""Resolve claim subjects to register asset ids, region by region."""

import re

_ID = re.compile(r"^([A-Za-z]+)[-\s]?0*(\d+)([A-Za-z]?)$")
_CHAT_DATE = re.compile(r"\[(\d{4}-\d{2}-\d{2})")


def _parse(asset_id):
    m = _ID.match(asset_id.strip())
    if not m:
        return None
    return m.group(1).upper(), int(m.group(2)), m.group(3).upper()


def doc_date(doc):
    m = _CHAT_DATE.search(doc.get("text", ""))
    if m:
        return m.group(1)
    return (doc.get("observed_at") or "")[:10]


class SubjectResolver:
    """Resolution result: (asset_id, status, note). status is exact, renamed, shorthand, ambiguous, mismatch or unknown."""

    def __init__(self, pack, cfg):
        self.pack = pack
        self.aliases = {k.upper(): v.upper() for k, v in cfg["subject_prefix_aliases"].items()}
        self.by_region = {}
        for (region, aid), row in pack.assets.items():
            self.by_region.setdefault(region, {})[aid] = row
        self.parsed = {}  # region -> list of (parsed, id_as_known, register_id)
        for region, ids in self.by_region.items():
            for aid in ids:
                p = _parse(aid)
                if p:
                    self.parsed.setdefault(region, []).append((p, aid))
        for (region, old), new in pack.renames.items():
            p = _parse(old)
            if p:
                self.parsed.setdefault(region, []).append((p, old))

    def _rename(self, region, aid):
        return self.pack.renames.get((region, aid), aid)

    def resolve(self, subject, region, doc):
        register = self.by_region.get(region, {})
        renamed = self._rename(region, subject)
        if renamed in register:
            doc_assets = {self._rename(region, a) for a in doc.get("asset_ids", [])}
            if doc_assets and renamed not in doc_assets:
                return renamed, "mismatch", f"{renamed} is not among the assets of {doc.get('doc_id', 'the document')} {sorted(doc_assets)}"
            return (renamed, "exact" if renamed == subject else "renamed",
                    "" if renamed == subject else f"{subject} renamed to {renamed}")
        p = _parse(subject)
        if p is None:
            return subject, "unknown", f"{subject} is not in the {region} register"
        prefix = self.aliases.get(p[0], p[0])
        matches = sorted({self._rename(region, known) for (q, known) in self.parsed.get(region, [])
                          if q == (prefix, p[1], p[2])})
        variants = sorted({self._rename(region, known) for (q, known) in self.parsed.get(region, [])
                           if q[0] == prefix and q[1] == p[1] and q[2] != p[2]})
        if len(matches) != 1:
            return subject, "unknown" if not matches else "ambiguous", (
                f"{subject} matches {matches or 'no asset'} in the {region} register")
        resolved = matches[0]
        date = doc_date(doc)
        live_variants = [v for v in variants
                         if not register.get(v, {}).get("installed") or not date
                         or register[v]["installed"] <= date]
        if live_variants:
            return resolved, "ambiguous", (
                f"{subject} could mean {resolved} or {', '.join(live_variants)} (in service on {date or 'unknown date'})")
        doc_assets = {self._rename(region, a) for a in doc.get("asset_ids", [])}
        if doc_assets and resolved not in doc_assets:
            return resolved, "ambiguous", f"{subject} resolved to {resolved}, but the document lists {sorted(doc_assets)}"
        note = f"shorthand {subject} resolved to {resolved}"
        if variants:
            note += f" ({', '.join(variants)} not yet installed on {date})"
        return resolved, "shorthand", note
