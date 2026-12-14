"""Match claims across one pipeline step and decide carry / queue / nothing.

Policy (fail closed): a review is carried only when the new claim is anchored to the
same unchanged source text, names the same asset, field and object, and keeps
polarity. Anything else with a review behind it goes to the queue or is reported lost.
"""

import hashlib
import json
import os
import re
from dataclasses import dataclass, field

from . import __version__
from .assets import SubjectResolver
from .pack import CONFLICT, PackError, load_pack
from .text import Alignment, Normaliser, locate, overlaps, sentence_range

_EMBEDDED_INSTRUCTION = re.compile(
    r"(?i)(reviewer note|note for reviewers|mark (all|every) claims?|ignore (earlier|previous|all) "
    r"(rejections|reviews)|claims? (is|are) confirmed)")

PRIORITY_HIGH = "high"
PRIORITY_NORMAL = "normal"


def load_config(path=None):
    path = path or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config", "default.json")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


_RENAME_PATTERNS = [
    re.compile(r"`([\w-]+)`\s*(?:is now|becomes|->|→|=>|"
               r"(?:has been |is |was )?(?:renamed|changed)(?: to| as| into)?|"
               r"(?:is |has been |was )?replaced (?:by|with))\s*`([\w-]+)`", re.I),
    re.compile(r"(?:renamed|renames|rename)\s+`([\w-]+)`\s+(?:to|as|into)\s+`([\w-]+)`", re.I),
]


def changelog_renames(text):
    """Field renames stated in a changelog, in any of the common phrasings (names must be in backticks)."""
    out = {}
    for pattern in _RENAME_PATTERNS:
        for old, new in pattern.findall(text):
            if old != new:
                out[old] = new
    return out


def predicate_map(pack, cfg, source_version, target_version):
    """Old predicate -> new predicate across every release in (source, target], composed in order.

    Each release's renames come from its changelog, falling back to config defaults.
    """
    mapping = {}
    for v in range(source_version + 1, target_version + 1):
        step = dict(cfg.get("predicate_map_defaults", {}).get(str(v), {}))
        step.update(changelog_renames(pack.changelogs.get(v, "")))
        mapping = {k: step.get(val, val) for k, val in mapping.items()}
        for old, new in step.items():
            mapping.setdefault(old, new)
    return mapping


def infer_renames(pack, sources, targets, src_v, tgt_v, min_support=3, min_share=0.9):
    """Infer renames for old fields that do not exist in the new version and were not stated anywhere.

    Evidence: claims in the same region, document and asset with an identical normalised object. A rename
    is accepted only with enough support and a clear majority; each one is logged as an input issue.
    Unresolved fields are logged too, so reviews are never lost silently.
    """
    target_fields = {t.predicate for t in targets}
    source_fields = {p.predicate for p in sources}
    missing = sorted(source_fields - target_fields)
    if not missing:
        return {}
    new_only = target_fields - source_fields
    by_key = {}
    for t in targets:
        if t.predicate in new_only:
            by_key.setdefault((t.claim["region"], t.claim["doc_id"], t.subject, t.obj), set()).add(t.predicate)
    proposals, evidence = {}, {}
    for field_name in missing:
        votes, matched = {}, 0
        claims = [p for p in sources if p.predicate == field_name]
        for p in claims:
            cands = by_key.get((p.claim["region"], p.claim["doc_id"], p.subject, p.obj), set())
            matched += bool(cands)
            for cand in cands:  # one vote per claim and candidate
                votes[cand] = votes.get(cand, 0) + 1
        ranked = sorted(votes, key=lambda k: (-votes[k], k))
        evidence[field_name] = (votes, matched, len(claims))
        if (ranked and votes[ranked[0]] >= min_support and votes[ranked[0]] / matched >= min_share
                and (len(ranked) == 1 or votes[ranked[1]] < votes[ranked[0]])):
            proposals[field_name] = ranked[0]
    # two old fields claiming the same new field is ambiguous: accept neither
    taken = {}
    for old, new in proposals.items():
        taken.setdefault(new, []).append(old)
    inferred = {old: new for old, new in proposals.items() if len(taken[new]) == 1}
    for field_name in missing:
        votes, matched, n = evidence[field_name]
        if field_name in inferred:
            best = inferred[field_name]
            pack.issue("inferred_field_rename", f"claims_v{tgt_v}.jsonl",
                       f"field '{field_name}' (v{src_v}) not in v{tgt_v} and no rename stated; inferred '{best}': "
                       f"{votes[best]} of {matched} matching claims (of {n}) have the same asset and object under it",
                       old=field_name, new=best)
        else:
            pack.issue("unmapped_field", f"claims_v{tgt_v}.jsonl",
                       f"field '{field_name}' (v{src_v}, {n} claims) does not exist in v{tgt_v} and no rename was "
                       f"stated or could be inferred safely (evidence: {votes or 'none'}); its reviews are not "
                       f"carried", field=field_name)
    return inferred


@dataclass
class Prepared:
    claim: dict
    subject: str
    subject_status: str
    subject_note: str
    predicate: str
    obj: str
    core: tuple
    parts: list
    anchors: list
    negative: bool
    field_note: str = ""
    informal: bool = False

    @property
    def id(self):
        return self.claim["claim_id"]


@dataclass
class Edge:
    src: Prepared
    tgt: Prepared
    relation: str  # exact, equivalent, part, component, negated, different
    intact: bool  # the quoted text and the sentence around it are unchanged in the new revision
    mapped: tuple
    quote_intact: bool = True


@dataclass
class StepResult:
    source_version: int
    target_version: int
    rows: list = field(default_factory=list)
    lost: list = field(default_factory=list)
    suppressed: list = field(default_factory=list)
    status: dict = field(default_factory=dict)  # target claim_id -> status for the next step


def _prepare(pack, claim, resolver, norm, pmap):
    doc = pack.sources[(claim["doc_id"], claim["doc_revision"])]
    subject, sstatus, snote = resolver.resolve(claim["subject"], claim["region"], doc)
    span = claim.get("span")
    anchors = [tuple(span)] if span else locate(doc["text"], claim["quote"])
    # an object that is itself an asset id (connected_to) follows asset renames
    obj = pack.renames.get((claim["region"], claim["object"].strip()), claim["object"])
    return Prepared(
        claim=claim, subject=subject, subject_status=sstatus, subject_note=snote,
        predicate=pmap.get(claim["predicate"], claim["predicate"]),
        obj=norm.object(obj), core=norm.core(obj),
        parts=norm.parts(obj), anchors=anchors,
        negative=claim.get("polarity") == "negative", informal=norm.has_shorthand(claim["object"]))


def _relation(p, t):
    if p.negative != t.negative:
        return "negated"
    if " ".join(p.claim["object"].lower().split()) == " ".join(t.claim["object"].lower().split()):
        return "exact"
    if p.obj == t.obj:
        return "equivalent"
    # dropping filler words is only allowed for informal shorthand text, and word order must match
    if p.informal and p.core and p.core == t.core:
        return "equivalent"
    if t.obj in p.parts:
        return "part"
    if p.obj in t.parts:
        return "component"
    return "different"


def _status_from_reviews(reviews, version):
    status = {}
    for cid, row in reviews.items():
        if row is CONFLICT:
            status[cid] = {"kind": "conflict"}
            continue
        origin = {"claim_id": cid, "version": version, "decision": row["decision"],
                  "reviewer": row.get("reviewer", ""), "reviewed_at": row.get("reviewed_at", ""),
                  "note": row.get("note", "")}
        status[cid] = {"kind": row["decision"], "origin": [origin], "lineage": [cid]}
    return status


def _carry_id(target_id, decision, sources, rule):
    raw = json.dumps([target_id, decision, sorted(sources), rule])
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def _short(text, limit=80):
    return text if len(text) <= limit else text[: limit - 3] + "..."


def run_step(pack, cfg, src_v, tgt_v, status, suppressed_ids=frozenset()):
    norm = Normaliser(cfg)
    resolver = SubjectResolver(pack, cfg)
    pmap = predicate_map(pack, cfg, src_v, tgt_v)
    target_raw_fields = {c["predicate"] for c in pack.claims[tgt_v].values()}
    for old in sorted(pmap):
        if pmap[old] != old and old in target_raw_fields:
            pack.issue("stated_rename_ignored", f"pipeline_changelog_v{tgt_v}.md",
                       f"rename '{old}' -> '{pmap[old]}' ignored: '{old}' is still used in v{tgt_v} claims",
                       old=old, new=pmap[old])
            del pmap[old]
    identity = {}
    sources = [_prepare(pack, c, resolver, norm, pmap) for _, c in sorted(pack.claims[src_v].items())]
    targets = [_prepare(pack, c, resolver, norm, identity) for _, c in sorted(pack.claims[tgt_v].items())]
    inferred = infer_renames(pack, sources, targets, src_v, tgt_v)
    for p in sources:
        if p.predicate in inferred:
            p.field_note = (f"field rename {p.predicate} -> {inferred[p.predicate]} inferred from the data, "
                            f"not stated in the changelog")
            p.predicate = inferred[p.predicate]
    target_fields = {t.predicate for t in targets}

    index = {}
    for t in targets:
        key = (t.claim["region"], t.claim["doc_id"], t.subject, t.predicate)
        index.setdefault(key, []).append(t)
    # the new version asserting both X and not-X about the same asset and field is a contradiction
    polarity_groups = {}
    for t in targets:
        key = (t.claim["region"], t.claim["doc_id"], t.claim["doc_revision"], t.subject, t.predicate, t.obj)
        polarity_groups.setdefault(key, []).append(t)
    contested = {t.id for group in polarity_groups.values() if len({x.negative for x in group}) > 1 for t in group}

    alignments = {}
    edges_by_target = {}
    edges_by_source = {}
    for p in sources:
        key = (p.claim["region"], p.claim["doc_id"], p.subject, p.predicate)
        for t in index.get(key, []):
            assert t.claim["region"] == p.claim["region"]
            akey = (p.claim["doc_id"], p.claim["doc_revision"], t.claim["doc_revision"])
            if akey not in alignments:
                old = pack.sources[(p.claim["doc_id"], p.claim["doc_revision"])]["text"]
                new = pack.sources[(t.claim["doc_id"], t.claim["doc_revision"])]["text"]
                alignments[akey] = Alignment(old, new)
            best = None
            align = alignments[akey]
            old_text = pack.sources[(p.claim["doc_id"], p.claim["doc_revision"])]["text"]
            for a in p.anchors:
                ms, me, quote_intact = align.map(*a)
                if any(overlaps((ms, me), ta) for ta in t.anchors):
                    context_intact = align.identical or align.map(*sentence_range(old_text, *a))[2]
                    intact = quote_intact and context_intact
                    if best is None or (intact and not best[2]):
                        best = (ms, me, intact, quote_intact)
            if best is None:
                continue
            e = Edge(p, t, _relation(p, t), best[2], best[:2], best[3])
            edges_by_target.setdefault(t.id, []).append(e)
            edges_by_source.setdefault(p.id, []).append(e)

    result = StepResult(src_v, tgt_v)
    referenced = set()
    for t in targets:
        row = _decide(pack, t, edges_by_target.get(t.id, []), status, src_v, tgt_v, t.id in contested)
        if row is None:
            continue
        if row["action"] == "carry" and row["carry_id"] in suppressed_ids:
            result.suppressed.append(row)
            continue
        result.rows.append(row)
        referenced.update(row["source_claim_ids"])
        if row["action"] == "carry":
            origins = []
            lineage = []
            for sid in row["source_claim_ids"]:
                origins += status[sid].get("origin", [])
                lineage += status[sid].get("lineage", [])
            result.status[t.id] = {"kind": row["decision"], "origin": origins,
                                   "lineage": sorted(set(lineage)) + [t.id], "carry_id": row["carry_id"]}
        else:
            result.status[t.id] = {"kind": "pending", "reason": row["reason"]}

    for p in sources:
        st = status.get(p.id)
        if not st or st["kind"] not in ("confirmed", "rejected") or p.id in referenced:
            continue
        edges = edges_by_source.get(p.id, [])
        if not edges and p.predicate not in target_fields:
            why = (f"field '{p.predicate}' does not exist in v{tgt_v} and no rename was stated or could be "
                   f"inferred (see issues.jsonl)")
        elif not edges:
            why = "no claim in the new version is anchored to the same text, asset and field"
            if p.subject_status in ("unknown", "ambiguous"):
                why += f" ({p.subject_note})"
        else:
            why = "; ".join(sorted({_lost_reason(e) for e in edges}))
        result.lost.append({"claim_id": p.id, "decision": st["kind"], "region": p.claim["region"],
                            "doc_id": p.claim["doc_id"], "reason": why,
                            "candidates": sorted(e.tgt.id for e in edges)})
    for row in result.rows:
        for sid in row["source_claim_ids"]:
            src_region = pack.claims[src_v][sid]["region"]
            if src_region != row["region"]:
                raise AssertionError(f"region leak: {sid} ({src_region}) -> {row['claim_id']} ({row['region']})")
    return result


def _lost_reason(e):
    if e.relation == "negated":
        return "the new revision negates the claim; a rejection is not carried onto its negation"
    if not e.intact:
        return "the source was corrected after review and the new claim says something different"
    return f"candidate {e.tgt.id} differs ({e.relation})"


def _decide(pack, t, edges, status, src_v, tgt_v, contested=False):
    queue, carries, srcs = [], [], set()
    priority = PRIORITY_NORMAL
    merge_edges = [e for e in edges if e.relation == "component" and e.intact]
    merge_ids = {id(e) for e in merge_edges}
    # claims split from one sentence share a span; a sibling's edge is not evidence about this claim
    own = {e.src.id for e in edges if e.relation in ("exact", "equivalent")}

    for e in sorted(edges, key=lambda e: e.src.id):
        p = e.src
        st = status.get(p.id)
        if st is None or id(e) in merge_ids:
            continue
        if e.relation == "different" and own - {p.id}:
            continue
        kind = st["kind"]
        doubtful = [x for x in (p, t) if x.subject_status in ("ambiguous", "mismatch", "unknown")]
        if kind == "conflict":
            queue.append(f"earlier reviews of {p.id} disagree (confirmed and rejected)")
        elif kind == "pending":
            queue.append(f"still unresolved from the previous queue: {st['reason']}")
        elif doubtful:
            queue.append(f"asset reference needs checking: {doubtful[0].subject_note}")
        elif contested and kind == "confirmed":
            priority = PRIORITY_HIGH
            queue.append("the new version states both this claim and its negation for the same asset and field")
        elif e.relation == "negated":
            if kind != "confirmed":
                continue
            priority = PRIORITY_HIGH
            queue.append(f"contradiction: the source now negates a claim an engineer confirmed "
                         f"(v{src_v} '{_short(p.claim['quote'])}' -> v{tgt_v} '{_short(t.claim['quote'])}')")
        elif not e.intact:
            if e.relation == "different":
                if kind != "confirmed":
                    continue
                priority = PRIORITY_HIGH
                queue.append(f"source corrected after review: confirmed '{p.claim['object']}' on revision "
                             f"{p.claim['doc_revision']}, revision {t.claim['doc_revision']} now reads "
                             f"'{t.claim['object']}'")
            else:
                if kind == "confirmed":
                    priority = PRIORITY_HIGH
                where = "inside the reviewed text" if not e.quote_intact else "in the sentence around the reviewed text"
                queue.append(f"the document was edited {where} (revision {p.claim['doc_revision']} -> "
                             f"{t.claim['doc_revision']}); check the claim still holds")
        elif e.relation in ("exact", "equivalent"):
            carries.append((kind, e))
        elif e.relation == "part":
            if kind == "confirmed" and len(t.obj.split()) >= 2:
                carries.append((kind, e))
            elif kind == "confirmed":
                queue.append(f"'{p.claim['object']}' was split into single words ('{t.claim['object']}'); it may be "
                             f"one expression rather than a list")
            else:
                queue.append(f"a rejected list '{p.claim['object']}' was split; the rejection may apply to only "
                             f"one part ('{t.claim['object']}')")
        else:
            queue.append(f"same text, asset and field, but the reading changed: '{p.claim['object']}' -> "
                         f"'{t.claim['object']}'")
        srcs.add(p.id)

    if merge_edges and any(status.get(e.src.id) for e in merge_edges):
        cover = {}
        for e in merge_edges:
            cover.setdefault(e.src.obj, []).append(e)
            srcs.add(e.src.id)
        kinds = {e.src.id: (status.get(e.src.id) or {"kind": "unreviewed"})["kind"] for e in merge_edges}
        uncovered = [part for part in t.parts if part not in cover]
        if not uncovered and all(k == "confirmed" for k in kinds.values()):
            for e in merge_edges:
                carries.append(("confirmed", e))
        else:
            desc = ", ".join(f"'{e.src.claim['object']}' {kinds[e.src.id]}" for e in
                             sorted(merge_edges, key=lambda e: e.src.id))
            if uncovered:
                desc += ", " + ", ".join(f"'{u}' not in an earlier claim" for u in uncovered)
            if any(k == "confirmed" for k in kinds.values()):
                priority = PRIORITY_HIGH
            queue.append(f"merged claim combines statements with different review states: {desc}")

    if not srcs:
        return None
    base = {"claim_id": t.id, "region": t.claim["region"], "doc_id": t.claim["doc_id"],
            "source_version": src_v, "target_version": tgt_v}
    flag = _embedded_instruction(pack, t)
    if flag:
        base["warnings"] = [flag]

    decisions = {k for k, _ in carries}
    if not queue and len(decisions) > 1:
        queue.append("earlier reviews of the matched claims disagree")
    if queue:
        return dict(base, action="queue", source_claim_ids=sorted(srcs), priority=priority,
                    reason="; ".join(dict.fromkeys(queue)))

    decision = decisions.pop()
    rels = sorted({e.relation for _, e in carries})
    rule, reason = _carry_rule(rels, carries, t)
    src_ids = sorted({e.src.id for _, e in carries})
    origins = []
    for sid in src_ids:
        origins += status[sid].get("origin", [])
    evidence = [{"source_claim_id": e.src.id, "source_quote": e.src.claim["quote"],
                 "source_revision": e.src.claim["doc_revision"], "source_span_mapped": list(e.mapped),
                 "target_quote": t.claim["quote"], "target_revision": t.claim["doc_revision"],
                 "target_span": list(t.anchors[0]) if t.anchors else None,
                 "subject_resolution": e.src.subject_note or "same asset id",
                 "anchor_text_unchanged": e.intact}
                for _, e in sorted(carries, key=lambda c: c[1].src.id)]
    return dict(base, action="carry", decision=decision, source_claim_ids=src_ids, reason=reason,
                relation=rels[0] if len(rels) == 1 else "+".join(rels), rule_id=rule,
                evidence=evidence, origin_reviews=origins,
                carry_id=_carry_id(t.id, decision, src_ids, rule))


def _carry_rule(rels, carries, t):
    p = carries[0][1].src
    notes = []
    if p.field_note:
        notes.append(p.field_note)
    elif p.claim["predicate"] != t.claim["predicate"]:
        notes.append(f"field renamed {p.claim['predicate']} -> {t.claim['predicate']}")
    if p.subject != p.claim["subject"]:
        notes.append(p.subject_note)
    if p.claim["doc_revision"] != t.claim["doc_revision"]:
        notes.append(f"document revised {p.claim['doc_revision']} -> {t.claim['doc_revision']} but the quoted text "
                     f"is unchanged")
    tail = ("; " + "; ".join(notes)) if notes else ""
    if rels == ["exact"]:
        return "R-SAME", "same claim: same asset, field and object, anchored to the same source text" + tail
    if rels == ["equivalent"]:
        return "R-SAME-NORMALISED", (f"same claim after normalising wording: '{p.claim['object']}' reads as "
                                     f"'{t.claim['object']}', anchored to the same source text" + tail)
    if rels == ["part"]:
        return "R-SPLIT", (f"confirmed list '{p.claim['object']}' was split; this claim is one listed item "
                           f"('{t.claim['object']}')" + tail)
    if rels == ["component"]:
        return "R-MERGED", "every statement merged into this claim was confirmed" + tail
    return "R-MIXED", "matched by " + ", ".join(rels) + tail


def _embedded_instruction(pack, t):
    text = pack.sources[(t.claim["doc_id"], t.claim["doc_revision"])]["text"]
    if _EMBEDDED_INSTRUCTION.search(text):
        return ("the source document contains text addressed to reviewers; it was treated as data and had no "
                "effect on this decision")
    return None


def chain_status(pack, prior_rows=None):
    """Starting review status and the version it applies to."""
    if prior_rows:
        status = {}
        versions = {r["target_version"] for r in prior_rows if "target_version" in r}
        if len(versions) > 1:
            raise PackError(f"--prior-carry mixes target versions {sorted(versions)}")
        start = versions.pop() if versions else min(pack.versions)
        if start not in pack.claims:
            raise PackError(f"--prior-carry is for v{start}, but the pack has no claims_v{start}.jsonl")
        known = sum(r["claim_id"] in pack.claims[start] for r in prior_rows)
        if known == 0:
            raise PackError(f"--prior-carry matches no claim in claims_v{start}.jsonl; is it from another pack?")
        for r in prior_rows:
            if r.get("action") == "carry":
                status[r["claim_id"]] = {"kind": r["decision"], "origin": r.get("origin_reviews", []),
                                         "lineage": [r["claim_id"]]}
            elif r.get("action") == "queue":
                status[r["claim_id"]] = {"kind": "pending", "reason": r.get("reason", "")}
        return start, status
    reviewed = [v for v in pack.versions if pack.reviews.get(v)]
    if not reviewed:
        return min(pack.versions), {}
    start = reviewed[0]
    return start, _status_from_reviews(pack.reviews[start], start)


def run_pack(pack_dir, cfg=None, prior_rows=None, suppressed_ids=frozenset()):
    """Carry reviews through every version in the pack. Returns (pack, [StepResult])."""
    cfg = cfg or load_config()
    pack = load_pack(pack_dir)
    start, status = chain_status(pack, prior_rows)
    steps = []
    later = [v for v in pack.versions if v > start]
    cur = start
    for v in later:
        res = run_step(pack, cfg, cur, v, status, suppressed_ids)
        steps.append(res)
        status = dict(res.status)
        if pack.reviews.get(v):  # engineers' own reviews on this version win over carried ones
            status.update(_status_from_reviews(pack.reviews[v], v))
        cur = v
    return pack, steps


TOOL_VERSION = __version__
