"""Plain text of a Wikipedia article served by kiwix-serve (/raw/...), for RiTa Lab's corpora.

Keeps running prose: paragraphs, quotations and list items that read like sentences. Drops tables, infoboxes,
captions, footnote marks, formulas, navigation, and everything under References / See also and the like.
Uses the standard library's HTMLParser: articles can be 1 MB and the Pi has little memory for a parse tree.
"""
import re
from html.parser import HTMLParser
from urllib.parse import unquote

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


# ---------- for the graph (wikigraph.py) ----------

class _Page(HTMLParser):
    """Walks an article's running text: paragraphs and lists, without boxes, notes and navigation."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.done = False
        self._open: list[str] = []      # tags inside something we drop
        self._block = ""

    def handle_starttag(self, tag, attrs):
        if self.done:
            return
        a = dict(attrs)
        if tag in VOID:
            self.void(tag, a)
            return
        if self._open:
            self._open.append(tag)
            return
        classes = set((a.get("class") or "").split())
        if tag in SKIP_TAGS or classes & SKIP_CLASSES or a.get("role") == "navigation":
            self._open = [tag]
            return
        if tag in BLOCKS:
            self._block = tag
        self.start(tag, a)

    def handle_endtag(self, tag):
        if self.done or tag in VOID:
            return
        if self._open:
            # close back to the matching tag, in case one was left open
            for i in range(len(self._open) - 1, -1, -1):
                if self._open[i] == tag:
                    del self._open[i:]
                    break
            return
        self.end(tag)
        if tag in BLOCKS:
            self._block = ""

    def start(self, tag, a): ...
    def end(self, tag): ...
    def void(self, tag, a): ...


class Summary(_Page):
    """First paragraph (.text) and picture (.image, its path in the book). Done as soon as it has the paragraph:
    the picture beside an article comes before it."""

    def __init__(self):
        super().__init__()
        self.text = self.image = ""
        self._buf: list[str] = []

    def void(self, tag, a):
        if tag == "br" and not self._open and self._block:
            self._buf.append(" ")
        if tag != "img" or self.image or not a.get("src") or "_assets_/" not in a["src"]:
            return
        try:
            wide, high = int(a.get("width") or 0), int(a.get("height") or 0)
        except ValueError:
            return
        if min(wide, high) >= 80:       # not an icon or a signature
            self.image = re.sub(r"^(\.{1,2}/)+", "", a["src"])

    def start(self, tag, a):
        if tag in BLOCKS:
            self._buf = []

    def end(self, tag):
        if tag == "p":
            t = tidy("".join(self._buf).replace("ⓘ", ""))
            self._buf = []
            if len(t) > 40 or (t and _REFERS.search(t)):
                self.text = t if len(t) < 900 else t[:900].rsplit(" ", 1)[0] + " …"
                self.done = True

    def handle_data(self, data):
        if self._block == "p" and not self._open and not self.done:
            self._buf.append(data)


class Links(_Page):
    """Links in an article's text. Those in its opening, and those it repeats, say most about it."""
    MOST = 400

    def __init__(self):
        super().__init__()
        self.found: dict[str, float] = {}
        self._part = 0          # 0 is the opening, before the first heading
        self._heading = ""

    def start(self, tag, a):
        if tag == "h2":
            self._part, self._heading = self._part + 1, " "
        elif tag == "a" and self._block and a.get("href") and len(self.found) < self.MOST:
            href = a["href"]
            if "://" in href or href.startswith(("#", "/", "mailto:", "geo:")):
                return
            page = unquote(re.sub(r"^(\.{1,2}/)+", "", href.split("#", 1)[0].split("?", 1)[0]))
            # File:, Help:, Category: and the like. A title such as "Alien: Covenant" has a space after the colon
            if page and not re.match(r"[A-Za-z_]+:(?!_)", page):
                worth = 3.0 if self._part == 0 else 1.0
                self.found[page] = self.found.get(page, 1 / (1 + len(self.found) / 40)) + worth

    def end(self, tag):
        if tag == "h2":
            self.done = tidy(self._heading).lower() in END_SECTIONS
            self._heading = ""

    def handle_data(self, data):
        if self._heading and not self._open:
            self._heading += data

    def best(self, page: str, most: int) -> list[tuple[str, int]]:
        ranked = sorted(self.found.items(), key=lambda x: -x[1])
        return [(t, round(w)) for t, w in ranked if t != page and not t.endswith("_(disambiguation)")][:most]
