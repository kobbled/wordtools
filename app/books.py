"""The bookshelf (/books/): /api/books, over every Project Gutenberg book in the ZIM.

books.db is built on a desktop by tools/build_books.py from the ZIM's own list and Project Gutenberg's catalogue, and
only read here. Covers, pages and EPUBs come straight from Kiwix.
"""
import math
import os
import re
import sqlite3
from contextlib import closing
from functools import lru_cache
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query

from .gutenberg import BOOK, address, fold

DB = os.environ.get("BOOKS_DB", "/datasets/gutenberg/books.db")
SCHEMA_VERSION = 1      # the one tools/build_books.py writes

router = APIRouter(prefix="/api/books")

ERAS = {        # name: (from, up to), by the year the book was written
    "Before 1500": (None, 1500), "1500–1699": (1500, 1700), "1700–1799": (1700, 1800), "1800–1849": (1800, 1850),
    "1850–1899": (1850, 1900), "1900–1919": (1900, 1920), "1920 and later": (1920, None),
}
LEVELS = {      # Flesch reading ease
    "Easy": (80, None), "Standard": (60, 80), "Challenging": (45, 60), "Hard": (None, 45),
}
SORTS = {       # what each sort can't place goes last
    "popular": "pos",
    "title": "tsort < 'a', tsort, pos",      # numbers after Z
    "author": "author IN ('Anonymous', 'Various', 'Unknown'), asort, tsort",
    "new": "issued IS NULL, issued DESC, id DESC",
    "oldest": "year IS NULL, year, pos",
    "latest": "year IS NULL, year DESC, pos",
    "easy": "ease IS NULL, ease DESC, pos",
    "hard": "ease IS NULL, ease, pos",
}
LCC = {
    "A": "General works", "B": "Philosophy, psychology, religion", "C": "History: auxiliary sciences", "D": "World history",
    "E": "History of the Americas", "F": "Local history of the Americas", "G": "Geography, anthropology, recreation",
    "H": "Social sciences", "J": "Political science", "K": "Law", "L": "Education", "M": "Music", "N": "Fine arts",
    "P": "Language and literature", "PA": "Greek and Latin literature", "PE": "English language", "PG": "Slavic literature",
    "PJ": "Oriental literature", "PK": "Indo-Iranian literature", "PN": "Literature: general", "PQ": "Romance literature",
    "PR": "English literature", "PS": "American literature", "PT": "Germanic literature", "PZ": "Fiction and children's books",
    "Q": "Science", "R": "Medicine", "S": "Agriculture", "T": "Technology", "U": "Military science", "V": "Naval science",
    "Z": "Bibliography, library science",
}
SHELVES = [     # rows on the front page, after the most read
    ("category", "Classics of Literature"), ("category", "Science-Fiction & Fantasy"), ("shelf", "Gothic Fiction"),
    ("category", "Poetry"), ("category", "Crime, Thrillers and Mystery"), ("category", "Mythology, Legends & Folklore"),
    ("category", "Adventure"), ("category", "Short Stories"), ("category", "Philosophy & Ethics"),
    ("category", "Children & Young Adult Reading"), ("category", "Humour"), ("category", "Plays/Films/Dramas"),
    ("category", "Travel Writing"), ("category", "History - Ancient"), ("category", "Romance"), ("category", "Art"),
    ("category", "Music"), ("category", "Nature/Gardening/Animals"), ("category", "Cooking & Drinking"),
    ("category", "Engineering & Technology"), ("category", "Biographies"), ("category", "Historical Novels"),
    ("category", "Science - Physics"), ("category", "Russian Literature"), ("category", "French Literature"),
]


def ready() -> str | None:
    """The date of the catalogue, or None if there's no database this version can read."""
    try:
        with closing(sqlite3.connect(f"file:{DB}?mode=ro", uri=True)) as con:
            if con.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION:
                return con.execute("SELECT value FROM meta WHERE key = 'catalogue'").fetchone()[0]
    except (sqlite3.Error, TypeError):
        pass
    return None


def open_db() -> closing:
    if not os.path.exists(DB):
        raise HTTPException(503, "the bookshelf's catalogue isn't installed on this server")
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    con.create_function("ln", 1, math.log, deterministic=True)      # not every SQLite is built with it
    return closing(con)


def place(book: sqlite3.Row, kind: str = "") -> str:
    """Address of a book's page, or of its EPUB."""
    return f"/content/{BOOK}/{quote(address(book['ztitle'], book['id']) + kind, safe='')}"


def card(b: sqlite3.Row) -> dict:
    return {"id": b["id"], "title": b["title"], "author": b["author"], "year": b["year"], "dated": bool(b["dated"]),
            "downloads": b["downloads"], "page": place(b) if b["formats"][0] == "1" else None,
            "epub": place(b, ".epub") if b["formats"][1] == "1" else None}


def match(q: str) -> str:
    """What someone typed as an FTS5 query: every word, the last ones may be unfinished."""
    return " ".join(f'"{w}"*' for w in fold(q).split()[:12])


def conditions(q: str, category: tuple, shelf: str, subject: str, author: str, era: str, level: str) -> tuple[list[str], list]:
    where, args = [], []
    if fold(q):
        where.append("id IN (SELECT rowid FROM fts WHERE fts MATCH ?)")
        args.append(match(q))
    for kind, names in (("category", category), ("shelf", (shelf,)), ("subject", (subject,))):
        for name in filter(None, names):
            where.append("id IN (SELECT book FROM book_tag WHERE tag = (SELECT id FROM tag WHERE kind = ? AND name = ?))")
            args += [kind, name]
    if author:
        where.append("author = ?")
        args.append(author)
    for column, ranges, name in (("year", ERAS, era), ("ease", LEVELS, level)):
        if name:
            if name not in ranges:
                raise HTTPException(422, f"unknown value {name!r}: use one of {', '.join(ranges)}")
            low, high = ranges[name]
            where.append(f"{column} IS NOT NULL")
            for sign, edge in ((">=", low), ("<", high)):
                if edge is not None:
                    where.append(f"{column} {sign} ?")
                    args.append(edge)
    return where, args


def _bands(column: str, ranges: dict) -> str:
    """SQL that says which band a value is in, as its place in the list."""
    tests = " ".join(f"WHEN {column} < {high} THEN {i}" for i, (_, high) in
                     sorted(enumerate(ranges.values()), key=lambda x: x[1][1] or 1e9) if high is not None)
    top = next(i for i, (_, high) in enumerate(ranges.values()) if high is None)
    return f"CASE WHEN {column} IS NULL THEN NULL {tests} ELSE {top} END"


@lru_cache(maxsize=128)
def facets(*key) -> dict:
    """How many of the books found are in each category, era and level."""
    where, args = conditions(*key)
    test = " AND ".join(where) or "1"
    with open_db() as con:
        if where:
            tags = con.execute(f"""SELECT t.name, count(*) FROM (SELECT id FROM book WHERE {test}) b JOIN book_tag bt ON bt.book = b.id
                                   JOIN tag t ON t.id = bt.tag WHERE t.kind = 'category' GROUP BY t.id ORDER BY 2 DESC, 1""", args).fetchall()
        else:
            tags = con.execute("SELECT name, n FROM tag WHERE kind = 'category' ORDER BY n DESC, name").fetchall()
        out = {"category": [tuple(r) for r in tags]}
        for name, column, ranges in (("era", "year", ERAS), ("level", "ease", LEVELS)):
            got = dict(con.execute(f"SELECT {_bands(column, ranges)} b, count(*) FROM book WHERE {test} GROUP BY b", args).fetchall())
            out[name] = [(label, got[i]) for i, label in enumerate(ranges) if got.get(i)]
    return out


Name = Annotated[str, Query(max_length=300)]


@router.get("")
def books(q: Annotated[str, Query(max_length=200)] = "", category: Annotated[list[str], Query(max_length=6)] = [],
          shelf: Name = "", subject: Name = "", author: Name = "", era: Name = "", level: Name = "",
          sort: str = Query("", pattern="^(|relevance|random|" + "|".join(SORTS) + ")$"), seed: int = Query(1, ge=1, le=1_000_000),
          limit: int = Query(48, ge=1, le=100), offset: int = Query(0, ge=0, le=100_000), counts: bool = True):
    """{total, books, sort, facets}. q looks in titles, authors, subjects and summaries; every word has to be there.

    sort: relevance (the default with q), popular (the default without), title, author, new (to Project Gutenberg),
    oldest or latest (when written; often an estimate), easy, hard, random (the same order for the same seed).
    """
    key = (q, tuple(category), shelf, subject, author, era, level)
    where, args = conditions(*key)
    test = " AND ".join(where) or "1"
    typed = bool(fold(q))
    sort = sort or ("relevance" if typed else "popular")
    if sort == "relevance" and not typed:
        sort = "popular"
    with open_db() as con:
        total = con.execute(f"SELECT count(*) FROM book WHERE {test}", args).fetchone()[0]
        if sort == "relevance":
            # the book or author itself first, then how well the words fit, helped by how much a book is read
            rows = con.execute(
                f"""SELECT book.* FROM (SELECT rowid AS hit, bm25(fts, 10, 8, 2, 1) AS fit FROM fts WHERE fts MATCH ?) JOIN book ON id = hit
                    WHERE {test} ORDER BY (tsort = ?) DESC, fit - ln(downloads + 1) LIMIT ? OFFSET ?""",
                (match(q), *args, re.sub(r"^(the|an?) (?=.)", "", fold(q)), limit, offset)).fetchall()
        else:
            order = f"((id * 7919 + {seed} * 104729) % 1000003) * ((id * 7919 + {seed} * 104729) % 1000003) % 1000003, id" if sort == "random" else SORTS[sort]
            rows = con.execute(f"SELECT * FROM book WHERE {test} ORDER BY {order} LIMIT ? OFFSET ?", (*args, limit, offset)).fetchall()
    return {"total": total, "books": [card(b) for b in rows], "sort": sort, "facets": facets(*key) if counts else None}


@lru_cache(maxsize=1)
def _shelves() -> list[dict]:
    out = []
    with open_db() as con:
        first = con.execute("SELECT * FROM book ORDER BY pos LIMIT 24").fetchall()
        out.append({"kind": "", "name": "Most read", "total": con.execute("SELECT count(*) FROM book").fetchone()[0],
                    "books": [card(b) for b in first]})
        for kind, name in SHELVES:
            tag = con.execute("SELECT id, n FROM tag WHERE kind = ? AND name = ?", (kind, name)).fetchone()
            if tag is None:
                continue
            rows = con.execute("""SELECT book.* FROM (SELECT book AS hit FROM book_tag WHERE tag = ? ORDER BY pos LIMIT 24)
                                  JOIN book ON id = hit ORDER BY pos""", (tag["id"],)).fetchall()
            out.append({"kind": kind, "name": name, "total": tag["n"], "books": [card(b) for b in rows]})
    return out


def warm() -> None:
    """Read what the front page needs before anyone opens it: the first time takes the Pi's hard disk several seconds."""
    if ready():
        _shelves()
        books(category=[], sort="", seed=1, limit=48, offset=0)


@router.get("/shelves")
def shelves():
    """The front page: rows of the most read books in a choice of categories. {shelves: [{kind, name, total, books}]}"""
    return {"shelves": _shelves()}


@router.get("/names")
def names(kind: str = Query(..., pattern="^(author|subject|shelf)$"), q: str = Query(..., min_length=1, max_length=100),
          limit: int = Query(12, ge=1, le=50)):
    """Authors, subjects or bookshelves with these words, for the filter boxes: [{name, n}], biggest first."""
    words = fold(q).split()
    if not words:
        return []
    with open_db() as con:
        con.create_function("fold", 1, fold, deterministic=True)
        if kind == "author":
            test = " AND ".join("(' ' || asort || ' ' || fold(author)) LIKE ?" for _ in words)
            rows = con.execute(f"SELECT author, count(*) n FROM book WHERE {test} GROUP BY author ORDER BY n DESC LIMIT ?",
                               (*(f"% {w}%" for w in words), limit)).fetchall()
        else:
            test = " AND ".join("(' ' || fold(name)) LIKE ?" for _ in words)
            rows = con.execute(f"SELECT name, n FROM tag WHERE kind = ? AND {test} ORDER BY n DESC LIMIT ?",
                               (kind, *(f"% {w}%" for w in words), limit)).fetchall()
    return [{"name": r[0], "n": r[1]} for r in rows]


def level_of(ease: float | None) -> str | None:
    if ease is None:
        return None
    return next(name for name, (low, _) in LEVELS.items() if low is None or ease >= low)


@router.get("/{number}")
def book(number: int):
    """Everything about a book, with similar books and more by the same author."""
    with open_db() as con:
        b = con.execute("SELECT * FROM book JOIN detail USING (id) WHERE id = ?", (number,)).fetchone()
        if b is None:
            raise HTTPException(404, f"no book {number} in the library")
        tags = con.execute("SELECT t.id, t.kind, t.name, t.n FROM book_tag bt JOIN tag t ON t.id = bt.tag WHERE bt.book = ? ORDER BY t.id",
                           (number,)).fetchall()
        # books that share tags with it: a rare tag says more than a common one. Huge tags say little and are slow to read
        similar = con.execute(
            """SELECT book.* FROM (SELECT bt.book AS hit, sum(1.0 / (20 + t.n)) AS s FROM book_tag mine JOIN tag t ON t.id = mine.tag
                 JOIN book_tag bt ON bt.tag = t.id WHERE mine.book = ?1 AND t.n <= 4000 AND bt.book != ?1 GROUP BY bt.book ORDER BY s DESC LIMIT 60)
               JOIN book ON id = hit WHERE tsort != ?2 ORDER BY s * (30 - min(20, ln(pos + 2))) DESC LIMIT 40""",
            (number, b["tsort"])).fetchall()
        similar = list({x["tsort"]: x for x in reversed(similar)}.values())[::-1][:12]      # one edition of each
        more = [] if b["author"] in ("Anonymous", "Various", "Unknown") else con.execute(
            "SELECT * FROM book WHERE author = ? AND tsort != ? ORDER BY pos LIMIT 60", (b["author"], b["tsort"])).fetchall()
        more = list({x["tsort"]: x for x in reversed(more)}.values())[::-1][:12]

    def named(kind):
        return [{"name": t["name"], "n": t["n"]} for t in tags if t["kind"] == kind]

    return {**card(b), "birth": b["birth"], "death": b["death"], "issued": b["issued"], "place": b["pos"] + 1,
            "ease": b["ease"], "level": level_of(b["ease"]), "class": LCC.get(b["lcc"]) or LCC.get(b["lcc"][:1]),
            "summary": b["summary"], "auto": bool(b["auto"]), "wiki": b["wiki"], "author_wiki": b["author_wiki"],
            "categories": named("category"), "shelves": named("shelf"), "subjects": named("subject"),
            "similar": [card(x) for x in similar], "more": [card(x) for x in more]}
