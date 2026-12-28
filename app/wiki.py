"""Plain text of a Wikipedia article served by kiwix-serve (/raw/...), for RiTa Lab's corpora.

Keeps running prose: paragraphs, quotations and list items that read like sentences. Drops tables, infoboxes,
captions, footnote marks, formulas, navigation, and everything under References / See also and the like.
Uses the standard library's HTMLParser: articles can be 1 MB and the Pi has little memory for a parse tree.
"""
import re
from html.parser import HTMLParser

SKIP_TAGS = {"style", "script", "table", "figure", "math", "noscript", "audio", "video", "form"}
SKIP_CLASSES = {
    "hatnote", "navbox", "infobox", "reflist", "references", "mw-references-wrap", "thumb", "toc", "metadata", "gallery",
    "noprint", "reference", "mw-ref", "Inline-Template", "mwe-math-element", "catlinks", "printfooter", "zim-footer",
    "sistersitebox", "shortdescription", "mw-editsection", "authority-control", "mw-cite-backlink", "portalbox",
}
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
BLOCKS = {"p", "li", "blockquote", "dd"}
END_SECTIONS = {"references", "external links", "see also", "further reading", "notes", "bibliography", "sources",
                "citations", "footnotes", "notes and references", "works cited", "explanatory notes", "general references"}
MAX_CHARS = 600_000

_SPACE = re.compile(r"\s+")
_BEFORE_PUNCT = re.compile(r"\s+([,.;:!?)\]])")
_SOUND = re.compile(r"\s*\([^()]*[/ˈˌ⟨\[][^()]*\)")       # (/ˈniːɒn/ NEE-on)
_REFERS = re.compile(r"\b(refers?|also be) to\b.{0,60}:$")    # "Mercury most commonly refers to:"
_EMPTY = re.compile(r"\(\s*[;,]?\s*\)|\[\s*\]")


def tidy(text: str) -> str:
    t = _SOUND.sub("", _SPACE.sub(" ", text))
    return _SPACE.sub(" ", _BEFORE_PUNCT.sub(r"\1", _EMPTY.sub("", t))).strip()


class _Article(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks: list[str] = []
        self.links: list[str] = []       # first link of each list item: the choices on a disambiguation page
        self.title = ""
        self._skip = 0                   # depth inside something we drop
        self._heading = ""               # "h1", "h2" ... while inside one
        self._head_text: list[str] = []
        self._ended = False              # inside References, See also ...
        self._block = ""
        self._buf: list[str] = []
        self._item_link = False

    def _flush(self):
        t = tidy("".join(self._buf))
        self._buf = []
        if not t or self._ended:
            return
        words = len(t.split())
        if self._block in ("li", "dd") and (words < 6 or (words < 12 and t[-1] not in ".!?")):
            return
        self.blocks.append(t)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        classes = set((a.get("class") or "").split())
        if tag in VOID:
            if tag == "br" and not self._skip:
                self._buf.append(" ")
            return
        if self._skip:
            self._skip += 1
            return
        if tag in SKIP_TAGS or classes & SKIP_CLASSES:
            self._skip = 1
            return
        if re.fullmatch(r"h[1-6]", tag):
            self._flush()
            self._block, self._heading, self._head_text = "", tag, []
        elif tag in BLOCKS:
            self._flush()
            self._block, self._item_link = tag, tag == "li"
        elif tag == "a" and self._item_link and a.get("title") and not self._ended:
            self._item_link = False
            if a["title"] not in self.links:
                self.links.append(a["title"])

    def handle_endtag(self, tag):
        if tag in VOID:
            return
        if self._skip:
            self._skip -= 1
            return
        if self._heading and tag == self._heading:
            t = tidy("".join(self._head_text))
            if tag == "h1":
                self.title = self.title or t
            elif tag == "h2":
                self._ended = t.lower() in END_SECTIONS
            self._heading = ""
        elif tag in BLOCKS:
            self._flush()
            self._block = ""

    def handle_data(self, data):
        if self._skip:
            return
        if self._heading:
            self._head_text.append(data)
        elif self._block:
            self._buf.append(data)


def article(html: str) -> dict:
    """{title, text, words, truncated, disambiguation, options}. Paragraphs are separated by blank lines."""
    p = _Article()
    p.feed(html)
    p.close()
    p._flush()
    disambiguation = any(_REFERS.search(b) for b in p.blocks[:2]) and len(p.links) > 1
    text, truncated = "\n\n".join(p.blocks), False
    if len(text) > MAX_CHARS:
        text, truncated = text[:MAX_CHARS].rsplit("\n\n", 1)[0], True
    return {"title": p.title, "text": text, "words": len(text.split()), "truncated": truncated,
            "disambiguation": disambiguation, "options": p.links[:40] if disambiguation else []}


def entry(parsed: dict | None) -> str:
    """Plain text from wikt.parse_english(): etymology, definitions and their examples, one per line."""
    if not parsed:
        return ""
    lines = list(parsed["etymology"])
    for s in parsed["senses"]:
        lines.append(s["def"])
        if s.get("example"):
            lines.append(s["example"])
    return "\n".join(lines)


def spellings(title: str) -> list[str]:
    """Page names to try for a typed title: as typed, first letter up, and Each Word Up."""
    t = _SPACE.sub(" ", title.replace("_", " ")).strip()
    small = {"of", "the", "and", "in", "on", "at", "to", "a", "an", "for", "de", "la"}
    words = t.split(" ")
    each = " ".join(w if i and w.lower() in small else w[:1].upper() + w[1:] for i, w in enumerate(words))
    return list(dict.fromkeys(x.replace(" ", "_") for x in (t[:1].upper() + t[1:], each, t) if x))
