"""Everything under one WordNet sense, for RiTa Lab's pool builder (/api/senses and /api/branch).

/api/related starts from every sense of a word, so "narrower than tree" also brings diagrams.
A pool needs one sense: a root such as tree.n.01, meaning the 1st noun sense of "tree" in the
order /api/senses lists them. (Close to, but not always the same as, Princeton WordNet's numbers.)

Nouns and verbs follow "narrower". Adjectives have no narrower terms, so they follow "similar",
and "see also" from the root only: chained further, "see also" drifts to unrelated words.
"""
import re

from .thes import POS_NAME

ROOT_RE = re.compile(r"^(?P<word>.+)\.(?P<pos>[nvar])\.(?P<n>\d{1,2})$")
MAX_SYNSETS = 2000
DOWN = ("hyponym", "instance_hyponym")


def _pos(ss) -> str:
    return "a" if ss.pos == "s" else ss.pos  # satellite adjectives count as adjectives


def senses(EN, words: list[str]) -> list[dict]:
    """[{root, pos, definition, words, narrower}] for each sense; narrower is the number of direct steps down."""
    out = []
    for w in words:
        count: dict[str, int] = {}
        for ss in EN.synsets(w):
            p = _pos(ss)
            count[p] = count.get(p, 0) + 1
            out.append({"root": f"{w}.{p}.{count[p]:02d}", "pos": POS_NAME.get(p, p), "definition": ss.definition() or "",
                        "words": ss.lemmas()[:6], "narrower": len(_down(ss, True))})
    return out


def find(EN, root: str):
    """The synset for tree.n.01, or None."""
    m = ROOT_RE.match(root)
    if not m:
        return None
    same = [s for s in EN.synsets(m["word"]) if _pos(s) == m["pos"]]
    i = int(m["n"]) - 1
    return same[i] if 0 <= i < len(same) else None


def _down(ss, is_root: bool) -> list:
    if _pos(ss) == "a":
        return ss.get_related("similar", "also") if is_root else ss.get_related("similar")
    return ss.get_related(*DOWN)


def branch(EN, start, depth: int) -> tuple[list[dict], bool]:
    """([{word, depth, main}], truncated), nearest first, the root's own words at depth 0.

    main: this is the word's first sense for its part of speech, so a reader is likely to take it that way
    ("robin" the bird is main, "cardinal" the bird is not).
    """
    seen = {start.id}
    order: dict[str, dict] = {}
    truncated = False

    def visit(ss, d: int) -> None:
        for sense in ss.senses():
            word = sense.word()
            lemma = word.lemma()
            if lemma not in order:
                order[lemma] = {"word": lemma, "depth": d, "main": False}
            # any sense in the branch being the word's first one is enough
            if not order[lemma]["main"]:
                first = word.senses()
                order[lemma]["main"] = bool(first) and first[0].id == sense.id

    visit(start, 0)
    frontier = [start]
    for d in range(1, depth + 1):
        following = []
        for s in frontier:
            for t in _down(s, s is start):
                if t.id in seen:
                    continue
                if len(seen) > MAX_SYNSETS:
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
    return list(order.values()), truncated
