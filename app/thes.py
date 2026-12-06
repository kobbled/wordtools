"""WordNet thesaurus: synonyms, antonyms and related words, grouped for the UI.

WordNet keeps much of what a thesaurus calls "synonyms" outside the synset itself:
  - adjectives: head synsets link to satellites with `similar` (happy -> blissful, golden, ...)
    and to looser matches with `also` (happy -> cheerful, glad, content, ...)
  - antonymy is between *senses* (word forms), and satellite adjectives have none of their
    own: they inherit it through their head synset (felicitous -> happy -> unhappy)
So the lookup follows those links as well as the synset's own lemmas.

Every related word carries "links": the relation that produced it, the query sense
it came from, and the target synset's definition, examples, part of speech and topic,
which the UI shows on hover.
"""
POS_NAME = {"n": "noun", "v": "verb", "a": "adj", "s": "adj", "r": "adv"}
# lexfile suffixes that carry no topic information
_NO_TOPIC = {"all", "pert", "ppl", "Tops"}
GROUPS = ("synonyms", "antonyms", "related", "broader", "narrower")
NARROWER_PER_SENSE = 40


def _topic(ss) -> str | None:
    lf = ss.lexfile() or ""
    t = lf.split(".", 1)[-1] if "." in lf else lf
    return None if not t or t in _NO_TOPIC else t


def _info(ss) -> dict:
    return {
        "id": ss.id,
        "pos": POS_NAME.get(ss.pos, ss.pos),
        "topic": _topic(ss),
        "definition": ss.definition() or "",
        "examples": ss.examples()[:2],
        "lemmas": ss.lemmas()[:10],
    }


class _Collector:
    def __init__(self, query: str):
        self.query = query
        self.groups: dict[str, dict[str, dict]] = {g: {} for g in GROUPS}
        self._info_cache: dict[str, dict] = {}

    def add(self, group: str, word: str, rel: str, sense_no: int, sense_pos: str, target) -> bool:
        if word.lower() == self.query:
            return False
        bucket = self.groups[group]
        entry = bucket.get(word.lower())
        if entry is None:
            entry = bucket[word.lower()] = {"word": word, "pos": sense_pos, "links": []}
        if any(l["rel"] == rel and l["id"] == target.id for l in entry["links"]):
            return False
        info = self._info_cache.get(target.id) or self._info_cache.setdefault(target.id, _info(target))
        entry["links"].append({"rel": rel, "sense": sense_no, **info})
        return True

    def out(self) -> dict:
        return {g: list(b.values()) for g, b in self.groups.items()}


def thesaurus(EN, w: str) -> dict:
    col = _Collector(w)
    senses = []
    for n, s in enumerate(EN.synsets(w), start=1):
        pos = POS_NAME.get(s.pos, s.pos)
        own_senses = [se for se in s.senses() if se.word().lemma().lower() == w]
        syn, ant = [], []

        # synonyms: the synset's own lemmas, then similar-to and see-also synsets
        for lemma in s.lemmas():
            if col.add("synonyms", lemma, "synonym", n, pos, s):
                syn.append(lemma)
        for rel, label in (("similar", "similar"), ("also", "see also")):
            for t in s.get_related(rel):
                for lemma in t.lemmas():
                    col.add("synonyms", lemma, label, n, pos, t)
                    if lemma.lower() != w and lemma not in syn:
                        syn.append(lemma)

        # antonyms: of this word's sense, of its synonyms, and (satellites) of the head adjective
        for se in s.senses():
            lemma = se.word().lemma()
            label = "antonym" if lemma.lower() == w else f"antonym of {lemma}"
            for a in se.get_related("antonym"):
                al = a.word().lemma()
                col.add("antonyms", al, label, n, pos, a.synset())
                if al not in ant:
                    ant.append(al)
        if s.pos == "s":
            for head in s.get_related("similar"):
                for se in head.senses():
                    for a in se.get_related("antonym"):
                        al = a.word().lemma()
                        col.add("antonyms", al, f"indirect, via {se.word().lemma()}", n, pos, a.synset())
                        if al not in ant:
                            ant.append(al)

        # related forms: derivations and pertainyms of this word, attributes of the synset
        for se in own_senses:
            for rel, label in (("derivation", "derived form"), ("pertainym", "pertains to")):
                for r in se.get_related(rel):
                    col.add("related", r.word().lemma(), label, n, pos, r.synset())
        for t in s.get_related("attribute"):
            for lemma in t.lemmas():
                col.add("related", lemma, "attribute", n, pos, t)

        # broader / narrower
        broader = s.hypernyms() + s.get_related("instance_hypernym")
        for t in broader:
            for lemma in t.lemmas()[:3]:
                col.add("broader", lemma, "broader", n, pos, t)
        narrower = s.hyponyms() + s.get_related("instance_hyponym")
        for t in narrower[:NARROWER_PER_SENSE]:
            if t.lemmas():
                col.add("narrower", t.lemmas()[0], "narrower", n, pos, t)

        senses.append({
            "n": n,
            "pos": s.pos,
            "pos_name": pos,
            "topic": _topic(s),
            "definition": s.definition(),
            "synonyms": [l for l in syn if l.lower() != w],
            "antonyms": sorted(set(ant)),
            "broader": [t.lemmas()[0] for t in broader[:6] if t.lemmas()],
            "narrower": [t.lemmas()[0] for t in narrower[:8] if t.lemmas()],
            "examples": s.examples()[:2],
        })
    return {"word": w, "senses": senses, "groups": col.out()}
