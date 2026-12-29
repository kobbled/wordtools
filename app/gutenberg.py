"""Project Gutenberg books served by kiwix-serve: /api/gutenberg/search and /api/gutenberg/text, for RiTa Lab.

The catalogue is the list the library's own pages use (full_by_popularity.js: title, author, formats, number,
shelf, most read first). It is kept in SQLite, as in cmu.py, and rebuilt when the library's date changes.
What a book is about isn't in it, so `subject` asks Kiwix's full-text index.

A book is parsed while it downloads and the rest is left once there's enough: some pages are 50 MB, and the Pi has
1 GB of memory.
"""
import json
import os
import re
import sqlite3
import threading
import unicodedata
from collections import OrderedDict
from functools import lru_cache
from html import unescape
from html.parser import HTMLParser
from typing import Annotated
from urllib.parse import quote, unquote
from xml.etree import ElementTree

import httpx
from fastapi import APIRouter, HTTPException, Query

KIWIX_URL = os.environ.get("KIWIX_URL", "http://kiwix:8080")
BOOK = os.environ.get("GUTENBERG_BOOK", "gutenberg_en_all")
DB = os.environ.get("GUTENBERG_DB", "/srv/data/gutenberg.db")
MAX_CHARS = 3_500_000      # about 600,000 words: War and Peace fits, the complete Shakespeare doesn't
SCHEMA_VERSION = 1         # bump when SCHEMA or fold() changes
SCHEMA = """
CREATE TABLE book (
    rank   INTEGER PRIMARY KEY,   -- 0 is the most read
    id     INTEGER NOT NULL UNIQUE,
    title  TEXT NOT NULL,         -- as the catalogue has it: the page's address is made from it
    author TEXT NOT NULL,
    shelf  TEXT NOT NULL,         -- Library of Congress class: PR, PS, Q ...
    tkey   TEXT NOT NULL,         -- folded title and author, with a space at each end
    akey   TEXT NOT NULL
);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
"""

router = APIRouter(prefix="/api/gutenberg")
_HTTP = httpx.Client(base_url=KIWIX_URL, timeout=90)
_SPACE = re.compile(r"\s+")


# ---------- catalogue ----------

def fold(text: str) -> str:
    """Lower case, no accents, words only: "Brontë, Charlotte" -> "bronte charlotte"."""
    t = unicodedata.normalize("NFKD", text.replace("æ", "ae").replace("Æ", "ae").replace("œ", "oe").replace("Œ", "oe"))
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    return " ".join(re.findall(r"\w+", re.sub(r"['’]", "", t)))


def neat(title: str) -> str:
    """The catalogue marks subtitles as "Title : $b subtitle"."""
    return _SPACE.sub(" ", re.sub(r"\s*[:;=/]?\s*\$b\s*", ": ", title)).strip(" :")


def address(title: str, number: int) -> str:
    return f"{title.replace('/', '-')[:230]}.{number}"


def build(rows: list, date: str, dst: str) -> None:
    tmp = dst + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    con = sqlite3.connect(tmp)
    con.executescript(SCHEMA)
    # formats is three digits: page, EPUB, PDF. A few books have no page to read
    con.executemany("INSERT INTO book VALUES (?,?,?,?,?,?,?)", (
        (rank, number, title, author, shelf or "", f" {fold(neat(title))} ", f" {fold(author)} ")
        for rank, (title, author, formats, number, shelf) in enumerate(rows) if str(formats).startswith("1")))
    con.execute("INSERT INTO meta VALUES ('date', ?)", (date,))
    con.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    con.commit()
    con.close()
    os.replace(tmp, dst)


def _date_of(path: str) -> str | None:
    if not os.path.exists(path):
        return None
    con = sqlite3.connect(path)
    try:
        if con.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            return None
        return con.execute("SELECT value FROM meta WHERE key='date'").fetchone()[0]
    except (sqlite3.Error, TypeError):
        return None
    finally:
        con.close()


_LOCK = threading.Lock()
_checked = False


def catalogue() -> sqlite3.Connection:
    """The catalogue, built on first use (a few seconds) and checked against the library once after each start."""
    global _checked
    with _LOCK:
        if not _checked:
            have = _date_of(DB)
            try:
                r = _HTTP.get(f"/raw/{BOOK}/meta/Date")
                if r.status_code == 200 and r.text.strip() != have:
                    page = _HTTP.get(f"/raw/{BOOK}/content/full_by_popularity.js")
                    page.raise_for_status()
                    source = page.text
                    build(json.loads(source[source.index("["):source.rindex("]") + 1]), r.text.strip(), DB)
                elif r.status_code != 200 and have is None:
                    raise HTTPException(404, "the Project Gutenberg library isn't installed on this server")
                _checked = r.status_code == 200
            except httpx.HTTPError as e:
                if have is None:    # an older catalogue is better than none
                    raise HTTPException(502, f"kiwix unreachable: {e}") from e
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _card(row: sqlite3.Row) -> dict:
    return {"id": row["id"], "title": neat(row["title"]), "author": row["author"], "shelf": row["shelf"]}


@lru_cache(maxsize=64)      # the Pi's disk needs several seconds for each
def _about(subject: str, most: int) -> tuple[int, ...]:
    """Numbers of the books whose text matches best, from Kiwix's index."""
    try:
        r = _HTTP.get("/search", params={"books.name": BOOK, "pattern": subject, "format": "xml", "pageLength": most})
    except httpx.HTTPError as e:
        raise HTTPException(502, f"kiwix unreachable: {e}") from e
    if r.status_code != 200:
        return ()
    out: dict[int, None] = {}
    for link in ElementTree.fromstring(r.content).iterfind("./channel/item/link"):
        m = re.search(r"\.(\d+)$", unquote(unescape(link.text or "")))
        if m:
            out[int(m.group(1))] = None
    return tuple(out)


Words = Annotated[str, Query(max_length=200)]    # not one shared Query(): FastAPI writes the parameter's name on it


@router.get("/search")
def search(q: Words = "", author: Words = "", title: Words = "", subject: Words = "",
           shelf: str = Query("", max_length=3, pattern="^[A-Za-z]*$"),
           limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0, le=100_000)):
    """Books, best match first: {total, books: [{id, title, author, shelf}], date}.

    q looks in titles and authors, and every word has to be there (the start of a word is enough).
    subject looks inside the books, among the 60 best matches (140 when combined with anything else). shelf is a Library of Congress class.
    """
    where, args = [], []
    for words, column in ((q, "(tkey || akey)"), (title, "tkey"), (author, "akey")):
        for w in fold(words).split():
            where.append(f"{column} LIKE ?")
            args.append(f"% {w}%")
    if shelf:
        where.append("shelf = ?")
        args.append(shelf.upper())
    if not where and not fold(subject):
        raise HTTPException(422, "say what to look for: q, title, author, subject or shelf")
    con = catalogue()
    try:
        date = con.execute("SELECT value FROM meta WHERE key='date'").fetchone()[0]
        test = " AND ".join(where) or "1"
        if fold(subject):
            found = _about(fold(subject), 140 if where else 60)
            order = {n: i for i, n in enumerate(found)}
            rows = con.execute(f"SELECT * FROM book WHERE id IN ({','.join('?' * len(found))}) AND {test}", (*found, *args)).fetchall()
            rows.sort(key=lambda r: order[r["id"]])
            total, rows = len(rows), rows[offset:offset + limit]
        else:
            total = con.execute(f"SELECT count(*) FROM book WHERE {test}", args).fetchone()[0]
            exact = f" {fold(title or q)} "     # the book itself before books about it
            rows = con.execute(f"SELECT * FROM book WHERE {test} ORDER BY tkey = ? DESC, akey = ? DESC, rank LIMIT ? OFFSET ?",
                               (*args, exact, exact, limit, offset)).fetchall()
        return {"total": total, "books": [_card(r) for r in rows], "date": date}
    finally:
        con.close()


# ---------- text ----------

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
LAYOUT = {"table", "h1", "h2", "h3", "h4", "h5", "h6"}     # skipped, unless the book itself turns out to be in them
SKIP_TAGS = LAYOUT | {"head", "style", "script", "figure", "figcaption", "noscript", "svg", "math", "audio", "video", "sup", "nav"}
SKIP_IDS = {"pg-header", "pg-footer"}      # the project's own opening and licence
_SKIP_CLASS = re.compile(
    r"^(page?_?(nos?|nums?|numbers?|breaks?)|pgnum|pageref|folio|pb|line_?(nos?|nums?|numbers?)|ln|fnanchor|foot_?notes?|fn|endnotes?|"
    r"trans(criber)?s?_?-?notes?|tnotes?|tnbox|sidenotes?|side_?note|caption\w*|figcenter|figleft|figright|illus\w*|image|toc|contents|"
    r"title_?page|covernote|x-ebookmaker-drop|zim_\w+)$", re.I)
PARAS = {"p", "td", "th", "tr", "li", "blockquote", "dd", "dt", "pre", "ul", "ol", "dl", "section", "article", "body", "hr"}
_STANZA = re.compile(r"^(stanza|poem|poetry|chapter|lg|linegroup|verse-?group|group)$", re.I)

_MARKS = re.compile(r"\[(?:pg|p|page)?\.?\s*\d+\]|\{\d+\}|\[\*+\]|\[Illustration[^\]]*\]|\[(?:Foot)?note[^\]]*\]", re.I)
_LETTER = re.compile(r"[^\W\d_]")
_BOOKISH = re.compile(r"^(contents|the end|finis|illustrations?|index|copyright\b.*|all rights reserved.*|printed (in|by|at)\b.*|"
                      r"transcriber.?s notes?\b.*|produced by\b.*|e-?text\b.*|(first )?published\b.*|(chapter|canto|book|act|scene|part|section)\s+[\divxlc]+\.?)$", re.I)

_CREDIT = re.compile(r"project gutenberg|distributed proofread|this e-?(book|text)\b", re.I)

_ROMAN = re.compile(r"^[IVXLC]+\.?$")


def _heading(line: str) -> bool:
    """XI. or NATURE'S CHANGES. above a poem, or BENVOLIO. above a speech."""
    return line == line.upper() and len(line) < 120 and bool(_ROMAN.match(line) or len(_LETTER.findall(line)) > 2)


class Reader(HTMLParser):
    """Running text of a book page, fed in pieces. Lines of verse stay lines, and a blank line ends a paragraph or stanza."""

    def __init__(self, limit: int = MAX_CHARS, layout: bool = False):
        super().__init__(convert_charrefs=True)
        self.skipped = SKIP_TAGS - LAYOUT if layout else SKIP_TAGS
        self.lost = 0                  # letters skipped in tables and headings
        self.limit, self.size, self.full = limit, 0, False
        self.title = self.rights = ""
        self.blocks: list[str] = []
        self.verse = 0                 # letters in blocks of several lines
        self._lines: list[tuple[int, str]] = []   # finished lines of this block, each with the <br>s before it
        self._breaks = 0
        self._buf: list[str] = []      # the line being read
        self._linked = self._chars = 0 # letters inside links, and in all: a list of links is a table of contents
        self._skip: list[str] = []     # open tags inside something we drop
        self._pre = self._a = 0

    def _line(self):
        t = _SPACE.sub(" ", _MARKS.sub("", "".join(self._buf))).strip()
        self._buf = []
        if _LETTER.search(t):                 # not a verse number or a row of stars
            self._lines.append((self._breaks, t))
            self._breaks = 0

    def _block(self):
        self._line()
        lines, linked, chars = self._lines, self._linked, self._chars
        self._lines, self._linked, self._chars, self._breaks = [], 0, 0, 0
        if not lines or linked * 2 > chars:
            return
        # a wider gap than usual ends a stanza. Some books put two <br>s after every line, so compare with the smallest
        usual = max(1, min((n for n, _ in lines[1:]), default=1))
        stanza = [lines[0][1]]
        for n, line in lines[1:]:
            if n > usual:
                self._keep(stanza)
                stanza = []
            stanza.append(line)
        self._keep(stanza)

    def _keep(self, lines: list[str]):
        while lines and _heading(lines[0]):
            lines = lines[1:]
        text = "\n".join(lines)
        if not text or _BOOKISH.match(text) or (len(text) < 400 and _CREDIT.search(text)):
            return
        self.blocks.append(text)
        self.size += len(text) + 2
        if len(lines) > 1:
            self.verse += len(text)
        self.full = self.full or self.size > self.limit

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta":
            if a.get("name") in ("dc.rights", "dcterms.rights") and not self.rights:
                self.rights = a.get("content") or ""
            return
        if tag in VOID:
            if not self._skip:
                if tag == "br":
                    self._line()
                    self._breaks += 1
                elif tag == "hr":
                    self._block()
            return
        if self._skip:
            self._skip.append(tag)
            return
        classes = (a.get("class") or "").split()
        if tag == "body":
            pass
        elif tag in self.skipped or a.get("id") in SKIP_IDS or any(_SKIP_CLASS.match(c) for c in classes):
            if tag not in ("span", "a", "sup"):
                self._block()
            self._skip.append(tag)
            return
        if tag in PARAS or any(_STANZA.match(c) for c in classes):
            self._block()
        elif tag == "div":
            self._line()
        if tag == "pre":
            self._pre += 1
        elif tag == "a" and a.get("href"):
            self._a += 1

    def handle_endtag(self, tag):
        if tag in VOID:
            return
        if self._skip:
            # close back to the matching tag: old pages leave <p> and <li> open
            for i in range(len(self._skip) - 1, -1, -1):
                if self._skip[i] == tag:
                    del self._skip[i:]
                    break
            return
        if tag in PARAS:
            self._block()
        elif tag == "div":
            self._line()
        if tag == "pre" and self._pre:
            self._pre -= 1
        elif tag == "a" and self._a:
            self._a -= 1

    def handle_data(self, data):
        if self._skip:
            if self._skip[0] in LAYOUT:
                self.lost += len(data) - data.count(" ")
            return
        n = len(data) - data.count(" ")
        self._chars += n
        if self._a:
            self._linked += n
        if self._pre:
            first, *rest = data.split("\n")
            self._buf.append(first)
            for line in rest:
                self._line()
                if line.strip():
                    self._buf.append(line)
                elif self._lines:
                    self._block()
        else:
            self._buf.append(data)

    def result(self) -> str:
        self._block()
        return "\n\n".join(self.blocks)


def read(row: sqlite3.Row, limit: int = MAX_CHARS) -> Reader | None:
    """Read a book from Kiwix. None if it isn't there."""
    path = f"/raw/{BOOK}/content/{quote(address(row['title'], row['id']), safe='')}"
    for layout in (False, True):
        reader = Reader(limit, layout)
        with _HTTP.stream("GET", path) as r:
            if r.status_code == 404:
                return None
            r.raise_for_status()
            for piece in r.iter_text(65536):
                reader.feed(piece)
                if reader.full:
                    break
        reader.result()
        # a few old pages keep the whole book in a table, or in a heading that's never closed
        if reader.lost <= reader.size:
            break
    return reader


_READING = threading.Lock()                          # one book at a time: they can be big
_BOOKS: "OrderedDict[int, dict]" = OrderedDict()     # the last two


@router.get("/text")
def text(id: int = Query(..., ge=1, le=10_000_000)):
    """A book as plain text, without the licence, contents, headings, notes and page numbers:
    {found, id, title, author, shelf, text, words, truncated, verse, rights}."""
    con = catalogue()
    try:
        row = con.execute("SELECT * FROM book WHERE id = ?", (id,)).fetchone()
    finally:
        con.close()
    if row is None:
        return {"found": False, "id": id}
    with _READING:
        if id in _BOOKS:
            _BOOKS.move_to_end(id)
            return _BOOKS[id]
        try:
            reader = read(row)
        except httpx.HTTPError as e:
            raise HTTPException(502, f"kiwix unreachable: {e}") from e
        if reader is None:
            return {"found": False, "id": id}
        words = reader.result()
        result = {"found": True, **_card(row), "text": words, "words": len(words.split()), "truncated": reader.full,
                  "verse": reader.verse * 2 > reader.size, "rights": reader.rights}
        _BOOKS[id] = result
        if len(_BOOKS) > 2:
            _BOOKS.popitem(last=False)
        return result
