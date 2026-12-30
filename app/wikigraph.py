"""The Wikipedia graph (/graph/): /api/wiki/graph, /summary, /suggest, /start and /random.

graph.db is built on a desktop by tools/build_wikigraph.py from Wikipedia's public clickstream, and only read here:
an article's neighbours are the ones readers went to and came from. An article it doesn't have (few readers), or a server
without it, gets the links in the article's own text, read from Kiwix.
"""
import os
import random
import re
import sqlite3
import threading
from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextlib import closing
from functools import lru_cache
from html import unescape
from urllib.parse import quote, unquote, urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Query

from .gutenberg import fold
from .wiki import Links, Summary, spellings

KIWIX_URL = os.environ.get("KIWIX_URL", "http://kiwix:8080")
BOOK = os.environ.get("WIKI_BOOK", "wikipedia_en_all_maxi")
DB = os.environ.get("WIKIGRAPH_DB", "/datasets/wikigraph/graph.db")
SCHEMA_VERSION = 1      # the one tools/build_wikigraph.py writes
FEW = 8                 # with fewer neighbours than this, look at the article's own links too
_SPECIAL = re.compile(r"(Category|Template|Portal|Help|Wikipedia|File|Draft|Module|MediaWiki):")
TOPICS = {
    "Arts": ["Poetry", "Baroque_music", "Impressionism", "Film_noir", "Architecture", "Gothic_fiction"],
    "Ideas": ["Existentialism", "Ethics", "Stoicism", "Mythology", "Linguistics", "Psychology"],
    "History": ["Ancient_Rome", "Silk_Road", "Middle_Ages", "Industrial_Revolution", "Age_of_Discovery", "Cold_War"],
    "Nature": ["Ocean", "Evolution", "Volcano", "Tardigrade", "Boreal_forest", "Dinosaur"],
    "Universe": ["Black_hole", "Quantum_mechanics", "Solar_System", "Relativity", "Time", "Light"],
    "Making": ["Robotics", "3D_printing", "Laser", "Synthesizer", "Computer_graphics", "Clock"],
}

router = APIRouter(prefix="/api/wiki")
_HTTP = httpx.Client(base_url=KIWIX_URL, timeout=60)
_ONE, _TURN, _next = ThreadPoolExecutor(1), threading.Lock(), None      # see _titles


def ready() -> str | None:
    """The month of the reader data, or None if there's no database this version can read."""
    try:
        with closing(sqlite3.connect(f"file:{DB}?mode=ro", uri=True)) as con:
            if con.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION:
                return con.execute("SELECT value FROM meta WHERE key = 'month'").fetchone()[0]
    except (sqlite3.Error, TypeError):
        pass
    return None


def _near(con: sqlite3.Connection | None, title: str) -> list[tuple[str, int]]:
    """Neighbours from the reader data, best first. Empty if it doesn't know the article."""
    row = con.execute("SELECT near FROM article WHERE title = ?", (title,)).fetchone() if con else None
    if not row or not row[0]:
        return []
    return [(t, int(n)) for t, n in (line.rsplit("\t", 1) for line in row[0].split("\n"))]


def _place(page: str) -> str:
    return f"/content/{BOOK}/{quote(page, safe='')}"


def _read(page: str, parser) -> str | None:
    """Feed an article to a parser until it has enough. Follows Kiwix's redirects, and returns the article's own name."""
    for _ in range(4):
        with _HTTP.stream("GET", f"/raw/{BOOK}/content/{quote(page, safe='')}") as r:
            if r.status_code == 200:
                for piece in r.iter_text(32768):
                    parser.feed(piece)
                    if parser.done:
                        break
                return page
            prefix = f"/content/{BOOK}/"
            where = urlsplit(r.headers.get("location", "")).path
            if not r.is_redirect or prefix not in where:
                return None
            page = unquote(where.split(prefix, 1)[1])
    return None


def _find(name: str, make) -> tuple[str, object] | None:
    """The article someone means, read with a new make(). Tries the usual ways to write a title."""
    try:
        for page in dict.fromkeys([name.strip().replace(" ", "_"), *spellings(name)]):
            parser = make()
            found = _read(page, parser)
            if found:
                return found, parser
    except httpx.HTTPError as e:
        raise HTTPException(502, f"kiwix unreachable: {e}") from e
    return None


@lru_cache(maxsize=128)
def _links(name: str) -> tuple[str, tuple[tuple[str, int], ...]] | None:
    """(article, its links best first), from its text."""
    got = _find(name, Links)
    if got is None:
        return None
    page, parser = got
    return page, tuple(parser.best(page, 40))


@lru_cache(maxsize=256)
def _graph(name: str, depth: int, limit: int, branch: int) -> dict | None:
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, check_same_thread=False) if ready() else None
    try:
        title, source = name.strip().replace(" ", "_"), "readers"
        if title and title[0].islower():
            title = title[0].upper() + title[1:]
        near, got = _near(con, title), None
        if not near:
            got = _links(name)
            if got is None:
                return None
            title = got[0]
            near, source = _near(con, title), "links"        # a redirect may lead to an article it knows
        if len(near) < FEW:
            # few readers: the article's own links fill it up
            got = got or _links(title)
            known = {t for t, _ in near}
            source = "both" if near else "links"
            near += [x for x in (got[1] if got else ()) if x[0] not in known]
        elif source == "links":
            source = "readers"
        nodes = {title: 0}
        links: dict[tuple[str, str], int] = {}

        def join(a: str, b: str, n: int):
            if a != b and (b, a) not in links:
                links.setdefault((a, b), n)

        first = [(t, n) for t, n in near if t != title and not t.endswith("_(disambiguation)")][:limit]
        for t, n in first:
            nodes[t] = 1
            join(title, t, n)
        if depth > 1:
            around = {t: _near(con, t) for t, _ in first}
            for t, _ in first:
                # what the neighbours share comes with them: that's what makes clusters
                for other, n in around[t]:
                    if nodes.get(other) == 1:
                        join(t, other, n)
                new = 0
                for other, n in around[t]:
                    if new == branch:
                        break
                    if nodes.get(other) == 1 or other == title or other.endswith("_(disambiguation)"):
                        continue
                    if other not in nodes:
                        nodes[other] = 2
                    new += 1
                    join(t, other, n)
        return {"title": title, "page": _place(title), "source": source,
                "nodes": [{"id": t, "depth": d, "page": _place(t)} for t, d in nodes.items()],
                "links": [[a, b, n] for (a, b), n in links.items()]}
    finally:
        if con:
            con.close()


Title = Query(..., min_length=1, max_length=300)


@router.get("/graph")
def graph(title: str = Title, depth: int = Query(2, ge=1, le=2), limit: int = Query(16, ge=3, le=40), branch: int = Query(5, ge=1, le=12)):
    """An article and the ones around it: {title, page, source, nodes: [{id, depth, page}], links: [[from, to, readers]]}.

    source is "readers" (where people went), "links" (from the article's text) or "both". limit is the number of neighbours, and
    branch how many new ones each of those adds with depth 2.
    """
    found = _graph(title, depth, limit, branch)
    if found is None:
        raise HTTPException(404, f"no article {title!r}")
    return found


@lru_cache(maxsize=512)
def _summary(name: str) -> dict | None:
    got = _find(name, Summary)
    if got is None:
        return None
    page, s = got
    return {"title": page, "page": _place(page), "text": s.text, "image": f"/content/{BOOK}/{s.image}" if s.image else None}


@router.get("/summary")
def summary(title: str = Title):
    """An article's first paragraph and picture: {title, page, text, image}."""
    found = _summary(title)
    if found is None:
        raise HTTPException(404, f"no article {title!r}")
    return found


@lru_cache(maxsize=512)
def _ask(q: str, limit: int) -> tuple[tuple[str, str], ...]:
    r = _HTTP.get("/suggest", params={"content": BOOK, "term": q, "count": limit})
    found = r.json() if r.status_code == 200 else []
    return tuple((unescape(x["path"]), unescape(x["value"])) for x in found if x.get("kind") == "path")


def _titles(q: str, limit: int, wait: float) -> tuple[tuple[str, str], ...]:
    """Kiwix's suggestions, or none if they take too long. A short prefix can take it 10 seconds, and it only has two threads,
    which articles need: so one search at a time, and only the newest waits for its turn."""
    global _next
    with _TURN:
        if _next:
            _next.cancel()          # does nothing to one that's already running
        _next = mine = _ONE.submit(_ask, q, limit)
    try:
        return mine.result(wait)
    except (TimeoutError, CancelledError):
        return ()


@router.get("/suggest")
def suggest(q: str = Query(..., min_length=1, max_length=200), limit: int = Query(10, ge=1, le=30)):
    """Titles for what's typed: [{title, name}]. Well-read articles that start with it, then Kiwix's own, which know every
    title and redirect but not which ones people mean."""
    key = fold(q)
    found: dict[str, str] = {}
    if key and ready():
        with closing(sqlite3.connect(f"file:{DB}?mode=ro", uri=True)) as con:
            rows = con.execute("SELECT title FROM find WHERE key >= ? AND key < ? GROUP BY title ORDER BY max(whole AND key = ?) DESC, views DESC LIMIT ?",
                               (key, key + "\U0010ffff", key, limit)).fetchall()
        found = {t: t.replace("_", " ") for t, in rows}
    if len(found) >= min(limit, 5):       # enough, without waiting for the disk
        return [{"title": t, "name": n} for t, n in found.items()]
    try:
        more = _titles(q, limit, 1.5 if found else 30)
    except httpx.HTTPError as e:
        if not found:
            raise HTTPException(502, f"kiwix unreachable: {e}") from e
        more = ()
    more = [(t, n) for t, n in more if not _SPECIAL.match(t)]
    same = [(t, n) for t, n in more if fold(n.replace("_", " ")) == key]          # a redirect such as "WWII" is just what was meant
    if same and not any(fold(n.replace("_", " ")) == key for n in found.values()):
        found = {**dict(same), **found}
    for t, n in more:
        found.setdefault(t, n)
    return [{"title": t, "name": n} for t, n in list(found.items())[:limit]]


@router.get("/start")
def start():
    """Where to begin: {topics: {name: [title]}, month of the reader data}."""
    return {"topics": TOPICS, "month": ready()}


@router.get("/random")
def anything():
    """A random article that a good number of people read."""
    if not ready():
        titles = [t for group in TOPICS.values() for t in group]
        return {"title": random.choice(titles)}
    with closing(sqlite3.connect(f"file:{DB}?mode=ro", uri=True)) as con:
        last = con.execute("SELECT max(n) FROM start").fetchone()[0]
        return {"title": con.execute("SELECT title FROM start WHERE n >= ? ORDER BY n LIMIT 1", (random.randint(0, last),)).fetchone()[0]}
