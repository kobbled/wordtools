"""Follow one WordNet relation several steps out (/api/related with depth > 1, and rel=sisters).

thes.py answers "what is directly linked to this word". This walks further:
  narrower, depth 3:  tree -> conifer -> pine -> stone pine
  sisters:            fear -> (emotion) -> joy, anger, love ...
Only lemmas are read, not definitions, and the walk stops at MAX_SYNSETS, to keep the Pi responsive.
"""
from .thes import POS_NAME

MAX_SYNSETS = 400
STEP = {
    "synonyms": ("similar", "also"),
    "broader": ("hypernym", "instance_hypernym"),
    "narrower": ("hyponym", "instance_hyponym"),
}


def _neighbours(ss, rel: str) -> list:
    if rel == "related":
        out = ss.get_related("attribute")
        for se in ss.senses():
            for r in ("derivation", "pertainym"):
                out += [t.synset() for t in se.get_related(r)]
        return out
    out = []
    for r in STEP[rel]:
        out += ss.get_related(r)
    return out


def spread(EN, words: list[str], rel: str, depth: int) -> tuple[list[dict], bool]:
    """([{word, pos, depth}], truncated), nearest first. `words` are left out of the result."""
    start = [s for w in words for s in EN.synsets(w)]
    seen = {s.id for s in start}
    skip = {w.lower() for w in words}
    found: dict[str, dict] = {}
    truncated = False

    def visit(ss, d: int) -> None:
        for lemma in ss.lemmas():
            key = lemma.lower()
            if key not in skip and key not in found:
                found[key] = {"word": lemma, "pos": POS_NAME.get(ss.pos, ss.pos), "depth": d}

    if rel == "sisters":
        parents = {p.id: p for s in start for p in _neighbours(s, "broader")}
        frontier, rel, depth = list(parents.values()), "narrower", 1
    else:
        frontier = start
        if rel == "synonyms":
            for s in start:
                visit(s, 1)

    for d in range(1, depth + 1):
        following = []
        for s in frontier:
            for t in _neighbours(s, rel):
                if t.id in seen:
                    continue
                if len(seen) >= MAX_SYNSETS + len(start):
                    truncated = True
                    break
                seen.add(t.id)
                visit(t, d)
                following.append(t)
            if truncated:
                break
        if truncated or not following:
            break
        frontier = following
    return list(found.values()), truncated
