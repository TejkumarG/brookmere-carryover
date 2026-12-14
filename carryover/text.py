"""Text normalisation, quote anchoring and revision alignment."""

import difflib
import re

_PUNCT = re.compile(r"[^\w\s/]")


class Normaliser:
    def __init__(self, cfg):
        self.shorthand = cfg["shorthand"]
        self.synonyms = sorted(cfg["phrase_synonyms"].items(), key=lambda kv: -len(kv[0]))
        self.filler = set(cfg["filler_words"])
        self.list_seps = cfg["list_separators"]

    def object(self, text):
        s = text.lower().strip()
        s = re.sub(r"(?<=[a-z])-(?=[a-z])", "", s)      # air-locked -> airlocked
        s = _PUNCT.sub(" ", s)
        tokens = [self.shorthand.get(t, t) for t in s.split()]
        s = " ".join(tokens)
        for src, dst in self.synonyms:
            s = re.sub(rf"\b{re.escape(src)}\b", dst, s)
        return " ".join(s.split())

    def core(self, text):
        """Content words of a normalised object, used for shorthand-tolerant equivalence."""
        return frozenset(t for t in self.object(text).split() if t not in self.filler)

    def parts(self, text):
        """Split a list-valued object ('a and b', 'a, b') into normalised parts; [] if not a list."""
        pieces = [text]
        for sep in self.list_seps:
            pieces = [p for piece in pieces for p in piece.split(sep)]
        pieces = [self.object(p) for p in pieces if p.strip()]
        return pieces if len(pieces) > 1 else []


def locate(text, quote):
    """All character ranges where quote occurs in text."""
    out, start = [], 0
    if not quote:
        return out
    while True:
        i = text.find(quote, start)
        if i < 0:
            return out
        out.append((i, i + len(quote)))
        start = i + 1


class Alignment:
    """Maps character ranges from an older revision of a document onto a newer one."""

    def __init__(self, old, new):
        self.identical = old == new
        self.ops = [] if self.identical else difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes()

    def map(self, start, end):
        """Return (new_start, new_end, intact). intact means the range is unchanged text in the new revision."""
        if self.identical:
            return start, end, True
        intact = True
        new_start = new_end = None
        for tag, i1, i2, j1, j2 in self.ops:
            # an insert has i1 == i2; it touches the range only if it lands strictly inside it
            if i2 <= start or i1 >= end:
                continue
            if tag != "equal":
                intact = False
            if new_start is None:
                new_start = j1 + (start - i1) if tag == "equal" else j1
            new_end = j1 + (end - i1) if tag == "equal" and end <= i2 else j2
        if new_start is None:
            return start, end, False
        return new_start, max(new_end, new_start), intact


def overlaps(a, b):
    return a[0] < b[1] and b[0] < a[1]
