#!/usr/bin/env python3
"""Build books.db, the bookshelf's catalogue, from two files:

  full_by_popularity.js   the list of books inside the Gutenberg ZIM (title, author, formats, number, shelf)
                          http://<kiwix>/raw/gutenberg_en_all/content/full_by_popularity.js
  rdf-files.tar.bz2       Project Gutenberg's own catalogue: subjects, categories, downloads, summaries, dates
                          https://www.gutenberg.org/cache/epub/feeds/rdf-files.tar.bz2

  python tools/build_books.py data/raw/full_by_popularity.js data/raw/rdf-files.tar.bz2 data/books.db

Only books in the ZIM are kept. A book the catalogue doesn't have still gets its title, author and class.
Run it with the app's requirements installed. Takes about a minute on a desktop.
"""
import html
import json
import math
import os
import re
import sqlite3
import sys
import tarfile
import time
from concurrent.futures import ProcessPoolExecutor
from itertools import islice
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.gutenberg import fold, neat  # noqa: E402  the server folds what people type the same way

SCHEMA_VERSION = 1      # app/books.py checks it
SCHEMA = """
CREATE TABLE book (
    id INTEGER PRIMARY KEY,
    ztitle TEXT NOT NULL,       -- as the ZIM has it: the addresses of the book's page and EPUB are made from it
    title TEXT NOT NULL,
    tsort TEXT NOT NULL,        -- folded, without The / A / An
    author TEXT NOT NULL,
    asort TEXT NOT NULL,        -- folded, surname first
    birth INTEGER, death INTEGER,
    year INTEGER,               -- when it was written, see written(). Gutenberg's catalogue has no year of publication
    dated INTEGER NOT NULL,     -- 1: the summary gives the year. 0: year is an estimate
    issued TEXT,                -- when Project Gutenberg released it
    downloads INTEGER NOT NULL, -- last 30 days, when the catalogue was made
    pos INTEGER NOT NULL,       -- place by downloads, 0 is the most read
    ease REAL,                  -- Flesch reading ease: higher is easier
    lcc TEXT NOT NULL,
    formats TEXT NOT NULL       -- three digits: page, EPUB, PDF
);
CREATE TABLE detail (id INTEGER PRIMARY KEY, summary TEXT NOT NULL, auto INTEGER NOT NULL,  -- auto: a program wrote the summary
    wiki TEXT NOT NULL, author_wiki TEXT NOT NULL);
CREATE TABLE tag (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL, n INTEGER NOT NULL, UNIQUE (kind, name));
CREATE TABLE book_tag (tag INTEGER NOT NULL, pos INTEGER NOT NULL, book INTEGER NOT NULL, PRIMARY KEY (tag, pos)) WITHOUT ROWID;
CREATE VIRTUAL TABLE fts USING fts5(title, author, tags, summary, content='', prefix='2 3', tokenize='unicode61 remove_diacritics 2');
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
"""
INDEXES = """
CREATE INDEX book_tag_book ON book_tag (book, tag);
CREATE UNIQUE INDEX book_pos ON book (pos);
CREATE INDEX book_title ON book (tsort);
CREATE INDEX book_author ON book (asort, tsort);
CREATE INDEX book_by ON book (author);
CREATE INDEX book_issued ON book (issued);
CREATE INDEX book_year ON book (year);
CREATE INDEX book_ease ON book (ease);
"""

_SPACE = re.compile(r"\s+")


def title_key(title: str) -> str:
    return re.sub(r"^(the|an?) (?=.)", "", fold(title))


# ---------- the catalogue: one small RDF file per book. Regular expressions are several times faster than an XML parser,
# and these files are all written by the same program ----------

def _all(pattern: str):
    return re.compile(pattern, re.S)


_ONE = {
    "issued": _all(r"<dcterms:issued[^>]*>([^<]+)<"),
    "downloads": _all(r"<pgterms:downloads[^>]*>(\d+)<"),
    "summary": _all(r"<pgterms:marc520>(.*?)</pgterms:marc520>"),
    "ease": _all(r"<pgterms:marc908>Reading ease score: (-?[\d.]+)"),
    "wiki": _all(r"<dcterms:description>[^<]*?https?://en\.wikipedia\.org/wiki/([^\s<]+)"),
}
_CREATOR = _all(r"<dcterms:creator>(.*?)</dcterms:creator>")
_NAME = _all(r"<pgterms:name>([^<]+)<")
_BIRTH = _all(r"<pgterms:birthdate[^>]*>(-?\d+)<")
_DEATH = _all(r"<pgterms:deathdate[^>]*>(-?\d+)<")
_PAGE = _all(r'<pgterms:webpage rdf:resource="https?://en\.wikipedia\.org/wiki/([^"]+)"')
_SUBJECT = _all(r'<dcterms:subject>.*?memberOf rdf:resource="[^"]*/(LCSH|LCC)"/>\s*<rdf:value>([^<]+)<.*?</dcterms:subject>')
_SHELF = _all(r"<pgterms:bookshelf>.*?<rdf:value>([^<]+)<.*?</pgterms:bookshelf>")
_AUTO = re.compile(r"\s*\(This is an automatically generated summary\.?\)\s*$")


def _text(raw: str) -> str:
    return _SPACE.sub(" ", html.unescape(raw)).strip()


def parse(rdf: str) -> dict:
    """What we keep of a book's RDF record."""
    out: dict = {}
    for key, pattern in _ONE.items():
        m = pattern.search(rdf)
        out[key] = _text(m.group(1)) if m else None
    creator = _CREATOR.search(rdf)
    who = creator.group(1) if creator else ""
    for key, pattern in (("name", _NAME), ("birth", _BIRTH), ("death", _DEATH), ("author_wiki", _PAGE)):
        m = pattern.search(who)
        out[key] = _text(m.group(1)) if m else None
    subjects = _SUBJECT.findall(rdf)
    out["subjects"] = list(dict.fromkeys(_text(v) for kind, v in subjects if kind == "LCSH"))
    shelves = [_text(v) for v in _SHELF.findall(rdf)]
    out["categories"] = list(dict.fromkeys(s.removeprefix("Category: ") for s in shelves if s.startswith("Category: ")))
    out["shelves"] = list(dict.fromkeys(s for s in shelves if not s.startswith("Category: ")))
    for key in ("birth", "death", "downloads"):
        out[key] = int(out[key]) if out[key] else None
    out["ease"] = float(out["ease"]) if out["ease"] else None
    out["auto"] = bool(_AUTO.search(out["summary"] or ""))
    out["summary"] = _AUTO.sub("", out["summary"] or "")
    return out


def _parse_many(batch: list[tuple[int, bytes]]) -> list[tuple[int, dict]]:
    return [(n, parse(raw.decode("utf-8", "replace"))) for n, raw in batch]


def records(archive: str, wanted: set[int]) -> dict[int, dict]:
    """Read the archive as a stream: unpacked it's 78,000 files."""
    def files():
        with tarfile.open(archive, "r|*") as tar:
            for member in tar:
                m = re.search(r"/pg(\d+)\.rdf$", member.name)
                if m and int(m.group(1)) in wanted:
                    yield int(m.group(1)), tar.extractfile(member).read()

    found: dict[int, dict] = {}
    stream = files()
    with ProcessPoolExecutor(max(1, min(6, (os.cpu_count() or 2) - 1))) as pool:
        waiting = []
        while batch := list(islice(stream, 400)):
            waiting.append(pool.submit(_parse_many, batch))
            if len(waiting) > 24:
                found.update(waiting.pop(0).result())
        for w in waiting:
            found.update(w.result())
    return found


_MADE = r"\b(?:[Pp]ublished|[Ww]ritten|[Cc]ompiled|[Cc]omposed|[Ii]ssued)\b"
_YEAR = re.compile(_MADE + r"[^.]{0,40}?\b(?:in|between|from|around|during|on)\b[^.]{0,30}?\b(1[0-9]{3}|20[0-2]\d)\b")
_CENTURY = re.compile(_MADE + r"[^.]{0,60}?\b(?:(early|mid|late)[- ]+(?:to[- ]\w+[- ])?)?(?:the )?(\d\d?)(?:st|nd|rd|th)[- ]century")


def written(summary: str, birth: int | None, death: int | None) -> tuple[int | None, bool]:
    """(year, whether the summary states it). Otherwise the middle of the author's working life, or of the century
    the summary mentions."""
    start = summary[:400]
    m = _YEAR.search(start)
    if m:
        year = int(m.group(1))
        if (birth is None or year >= birth + 12) and (death is None or year <= death + 60):
            return year, True
    if birth is not None:
        return (birth + 38 if death is None else min(birth + 38, death)), False
    if death is not None:
        return death - 15, False
    m = _CENTURY.search(start)
    if m:
        century = int(m.group(2))
        if century > 19:        # nearly everything here is out of copyright, so "20th century" is its beginning
            return (1915 if m.group(1) != "late" else 1980) if century == 20 else 2010, False
        return (century - 1) * 100 + {"early": 15, "late": 85}.get(m.group(1), 50), False
    return None, False


_TITLES = r"(?:baron(?:ess)?|earl|count(?:ess)?|vis?count(?:ess)?|marquess|marquis|marchioness|duke|duchess|graf|freiherr|comte|comtesse|vicomte|duc|lord|lady)"
_FULL = re.compile(r"\s*\([^)]*\)")


def person(name: str | None, author: str) -> str:
    """The catalogue's "Byron, George Gordon Byron, Baron" as "George Gordon Byron", and "Wells, H. G. (Herbert George)"
    as "H. G. Wells". The ZIM turns these round without looking, as "Baron George Gordon Byron Byron"."""
    parts = [x.strip() for x in (name or "").split(",") if x.strip()]
    if len(parts) < 2 or "(" in parts[0] or re.search(r"\d", name):                 # one name, or a group
        return author
    surname, first, rest = parts[0], parts[1], parts[2:]
    if re.match(r"(?:King|Queen|Emperor|Empress|Prince|Princess|Pope|Bishop)\b", first):   # Victoria, Queen of Great Britain
        return ", ".join(parts)
    if re.match(r"(?:the |de (?!la\b)|Aquinas|Chrysostom)", first) and "Saint" in rest or re.match(r"of (?!the\b)", first):
        return f"{surname} {first}"                                                 # Lucian, of Samosata
    if first in ("Saint", "of the Resurrection"):                                   # Ambrose, Saint, Bishop of Milan
        return f"{first} {surname}" if first == "Saint" else f"{surname} {first}"
    short = _FULL.sub("", first).strip()
    if short in ("Mrs.", "Mr.", "Miss", "Dr.", ""):                                  # Oliphant, Mrs. (Margaret)
        short = " ".join([short, *re.findall(r"\(([^)]*)\)", first)]).strip()
    peer = next((x for x in rest if re.match(_TITLES + r"\b", x, re.I)), None)
    if peer and peer.lower().endswith(" of") and not short.split()[-1:] == [surname]:  # Chesterfield, Philip Dormer Stanhope, Earl of
        return f"{short}, {peer} {surname}"
    whole = short if peer and (short == surname or short.endswith(f" {surname}")) else f"{short} {surname}"
    before = [x for x in rest if x in ("Sir", "Mrs.", "Miss", "Dr.", "Rev.")]
    after = [x for x in rest if x in ("Jr.", "Sr.", "II", "III", "IV")]
    return " ".join([*before, whole, *after])


def zim_list(path: str) -> list:
    with open(path, encoding="utf-8") as f:
        source = f.read()
    return json.loads(source[source.index("["):source.rindex("]") + 1])


def build(rows: list, found: dict[int, dict], dst: str, date: str = "") -> dict:
    tmp = dst + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    con = sqlite3.connect(tmp)
    con.executescript(SCHEMA)
    tags: dict[tuple[str, str], int] = {}
    count: dict[int, int] = {}
    rows = list({row[3]: row for row in reversed(rows)}.values())[::-1]      # each number once, the ZIM's own order
    seen = {row[3] for row in rows}
    called: dict[str, set] = {}         # two people with the same short name keep the long ones
    for row in rows:
        full = (found.get(row[3]) or {}).get("name")
        called.setdefault(person(full, (row[1] or "Unknown").strip()), set()).add(full)
    rows.sort(key=lambda row: -((found.get(row[3]) or {}).get("downloads") or 0))
    for pos, (ztitle, author, formats, number, lcc) in enumerate(rows):
        r = found.get(number) or {}
        title, author = neat(ztitle), (author or "Unknown").strip()
        listed, short = author, person(r.get("name"), author)
        if len(called[short]) == 1:
            author = short
        year, dated = written(r.get("summary") or "", r.get("birth"), r.get("death"))
        con.execute("INSERT INTO book VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            number, ztitle, title, title_key(title), author, fold(r.get("name") or author), r.get("birth"), r.get("death"),
            year, dated, r.get("issued"), r.get("downloads") or 0, pos, r.get("ease"),
            lcc or "", str(formats)))
        con.execute("INSERT INTO detail VALUES (?,?,?,?,?)", (
            number, r.get("summary") or "", bool(r.get("auto")), r.get("wiki") or "", r.get("author_wiki") or ""))
        mine = [("category", x) for x in r.get("categories", ())] + [("shelf", x) for x in r.get("shelves", ())] \
            + [("subject", x) for x in r.get("subjects", ())]
        for key in mine:
            t = tags.setdefault(key, len(tags) + 1)
            count[t] = count.get(t, 0) + 1
            con.execute("INSERT INTO book_tag VALUES (?,?,?)", (t, pos, number))
        con.execute("INSERT INTO fts (rowid, title, author, tags, summary) VALUES (?,?,?,?,?)", (
            number, f"{title} {fold(title)}", f"{listed} {r.get('name') or ''} {fold(listed)} {fold(author)}", " ; ".join(x for _, x in mine), r.get("summary") or ""))
    con.executemany("INSERT INTO tag VALUES (?,?,?,?)", ((t, kind, name, count[t]) for (kind, name), t in tags.items()))
    con.executescript(INDEXES)
    con.execute("INSERT INTO fts (fts) VALUES ('optimize')")
    con.executemany("INSERT INTO meta VALUES (?,?)", (("books", str(len(seen))), ("catalogue", date)))
    con.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    con.commit()
    con.execute("ANALYZE")
    con.commit()
    con.execute("VACUUM")
    stats = {
        "books": len(seen), "in catalogue": len(seen & set(found)),
        "with summary": con.execute("SELECT count(*) FROM detail WHERE summary != ''").fetchone()[0],
        "with downloads": con.execute("SELECT count(*) FROM book WHERE downloads > 0").fetchone()[0],
        "with reading ease": con.execute("SELECT count(*) FROM book WHERE ease IS NOT NULL").fetchone()[0],
        "with a year or an estimate": con.execute("SELECT count(*) FROM book WHERE year IS NOT NULL").fetchone()[0],
        "with a Wikipedia page": con.execute("SELECT count(*) FROM detail WHERE wiki != ''").fetchone()[0],
        "tags": len(tags),
    }
    con.close()
    os.replace(tmp, dst)
    return stats


def main() -> None:
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    listing, archive, dst = sys.argv[1:]
    start = time.time()
    rows = zim_list(listing)
    found = records(archive, {r[3] for r in rows})
    with tarfile.open(archive, "r|*") as tar:
        date = time.strftime("%Y-%m-%d", time.gmtime(tar.next().mtime))
    for k, v in build(rows, found, dst, date).items():
        print(f"{v:>8,}  {k}")
    print(f"{dst}: {math.ceil(os.path.getsize(dst) / 1e6)} MB in {time.time() - start:.0f} s")


if __name__ == "__main__":
    main()
