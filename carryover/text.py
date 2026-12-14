"""Text normalisation, quote anchoring and revision alignment."""

import difflib
import re

# numbers keep their sign and decimal point; words keep internal "/" (o/c)
_TOKEN = re.compile(r"[-+]?\d+(?:[.,]\d+)*|[a-z]+(?:/[a-z]+)*")
_SENTENCE_END = re.compile(r"[.!?;](?=\s|$)|\n")


class Normaliser:
    def __init__(self, cfg):
        self.shorthand = cfg["shorthand"]
        self.synonyms = sorted(cfg["phrase_synonyms"].items(), key=lambda kv: -len(kv[0]))
        self.filler = set(cfg["filler_words"])
        self.list_seps = cfg["list_separators"]

    def _raw_tokens(self, text):
        s = re.sub(r"(?<=[a-z])-(?=[a-z])", "", text.lower())  # air-locked -> airlocked
        return _TOKEN.findall(s)

    def object(self, text):
        s = " ".join(self.shorthand.get(t, t) for t in self._raw_tokens(text))
        for src, dst in self.synonyms:
            s = re.sub(rf"(?<!\S){re.escape(src)}(?!\S)", dst, s)
        return " ".join(s.split())

    def has_shorthand(self, text):
        return any(t in self.shorthand for t in self._raw_tokens(text))

    def core(self, text):
        """Ordered content words without filler. Only meaningful for informal text that used shorthand:
        dropping words such as 'hot' or 'bad' from a formal object could change its meaning."""
        return tuple(t for t in self.object(text).split() if t not in self.filler)

    def parts(self, text):
        """Split a list-valued object ('a and b', 'a, b') into normalised parts; [] if not a list."""
        pieces = [text]
        for sep in self.list_seps:
            pieces = [p for piece in pieces for p in piece.split(sep)]
        pieces = [self.object(p) for p in pieces if p.strip()]
        return pieces if len(pieces) > 1 else []


def sentence_range(text, start, end):
    """Widen [start, end) to the sentence(s) containing it, so edits next to a quote are seen."""
    s = 0
    for m in _SENTENCE_END.finditer(text, 0, start):
        s = m.end()
    m = _SENTENCE_END.search(text, max(end - 1, start))
    e = m.end() if m else len(text)
    return s, max(e, end)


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
