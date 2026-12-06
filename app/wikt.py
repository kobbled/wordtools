"""Pull the English section out of a Wiktionary page served by kiwix-serve (/raw/...).

The Kiwix Wiktionary HTML is flat: <div class="mw-heading mw-headingN"><hN id=...></div>
followed by sibling content (<ul>, <p>, <ol>) until the next heading div.
"""
import re

from bs4 import BeautifulSoup, Tag

POS = {
    "Noun", "Proper noun", "Verb", "Adjective", "Adverb", "Pronoun", "Preposition",
    "Conjunction", "Interjection", "Determiner", "Article", "Numeral", "Particle",
    "Prefix", "Suffix", "Phrase", "Prepositional phrase", "Proverb", "Idiom",
    "Contraction", "Symbol", "Letter",
}
_SPACE = re.compile(r"\s+")
_BEFORE_PUNCT = re.compile(r"\s+([,.;:)\]])")
_AFTER_OPEN = re.compile(r"([(\[“‘])\s+")
_BEFORE_CLOSE = re.compile(r"\s+([”’])")
MAX_SENSES = 40


def _text(el: Tag) -> str:
    t = _SPACE.sub(" ", el.get_text(" ", strip=True))
    t = _BEFORE_PUNCT.sub(r"\1", t)
    t = _BEFORE_CLOSE.sub(r"\1", _AFTER_OPEN.sub(r"\1", t))
    return t.strip()


def parse_english(html: str) -> dict | None:
    soup = BeautifulSoup(html, "html.parser")
    h2 = soup.find("h2", id="English")
    if h2 is None:
        return None
    start = h2.parent if "mw-heading" in (h2.parent.get("class") or []) else h2

    out = {"pronunciation": [], "etymology": [], "senses": []}
    section, took_ol, took_ety = "", False, False
    for el in start.find_next_siblings():
        if not isinstance(el, Tag):
            continue
        classes = el.get("class") or []
        if "mw-heading" in classes:
            if "mw-heading2" in classes:      # next language: stop
                break
            h = el.find(re.compile(r"^h[2-6]$"))
            section = h.get_text(" ", strip=True) if h else ""
            took_ol = took_ety = False
            continue

        if section.startswith("Pronunciation"):
            for ipa in el.select("span.IPA"):
                t = ipa.get_text(strip=True)
                if t and t not in out["pronunciation"] and len(out["pronunciation"]) < 6:
                    out["pronunciation"].append(t)

        elif section.startswith("Etymology") and el.name == "p" and not took_ety:
            t = _text(el)
            if t:
                out["etymology"].append(t[:600])
                took_ety = True

        elif section in POS and el.name == "ol" and not took_ol:
            took_ol = True
            for li in el.find_all("li", recursive=False):
                if "mw-empty-elt" in (li.get("class") or []):
                    continue
                ex = li.select_one(".h-usage-example")
                example = _text(ex) if ex else None
                for junk in li.find_all(["dl", "ul", "ol", "style", "sup"]):
                    junk.decompose()
                t = _text(li)
                if t and len(out["senses"]) < MAX_SENSES:
                    out["senses"].append({"pos": section, "def": t, "example": example})
    return out
