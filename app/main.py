"""wordtools: offline rhymes, thesaurus and definitions for the homelab.

  /api/pronounce?word=  CMUdict phones, syllables, stress
  /api/rhymes?word=     CMUdict perfect rhymes grouped by syllable count (type=near: scored near rhymes)
  /api/thesaurus?word=  WordNet (OEWN) senses + grouped synonyms/antonyms/related/broader/narrower
  /api/define?word=     Wiktionary (English section) via kiwix-serve
  /api/related?word=&rel=   one thesaurus group as a flat word list (lemmatized fallback; depth=2..4 goes further out)
  /api/senses?word=     a word's WordNet senses with their roots (tree.n.01)
  /api/branch?root=     every word under one sense, for RiTa Lab's pool builder
  /api/corpus/wiki?title=   plain text of a Wikipedia article or Wiktionary entry, for RiTa Lab's corpora
  /api/gutenberg/search?q=&author=&title=&subject=&shelf=   Project Gutenberg books (see gutenberg.py)
  /api/gutenberg/text?id=   a book as plain text
  /api/books...         every Gutenberg book, for the bookshelf (see books.py)
  /api/wiki/...         articles around an article, for the graph (see wikigraph.py)
  /api/library/...      RiTa Lab shared library (see library.py)
  /api/health           dataset status
  /                     web UI (static/index.html)
  /home/ /books/ /graph/   the library's front page, bookshelf and Wikipedia graph (static/, served on the Kiwix host)
"""
import os
import threading
from functools import lru_cache
from collections import OrderedDict
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

import httpx
import wn
import wn.morphy
from fastapi import FastAPI, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import books, wikigraph
from .branch import ROOT_RE, branch, find, senses
from .cmu import CMU
from .gutenberg import router as gutenberg_router
from .library import router as library_router
from .spread import spread
from .thes import thesaurus as thesaurus_lookup
from .wiki import article, entry, spellings
from .wikt import parse_english

KIWIX_URL = os.environ.get("KIWIX_URL", "http://kiwix:8080")
WIKT_BOOK = os.environ.get("WIKT_BOOK", "wiktionary_en_all_nopic")
WIKI_BOOK = os.environ.get("WIKI_BOOK", "wikipedia_en_all_maxi")
WN_DATA = os.environ.get("WN_DATA", "/datasets/wordnet/wn_data")
WN_LEXICON = os.environ.get("WN_LEXICON", "oewn:2025")
CMUDICT = os.environ.get("CMUDICT", "/datasets/cmudict/cmudict.dict")
CMU_DB = os.environ.get("CMU_DB", "/srv/data/cmu.db")
STATIC = Path(__file__).parent / "static"

wn.config.data_directory = WN_DATA
wn.config.allow_multithreading = True
EN = wn.Wordnet(WN_LEXICON)
CMUD = CMU(CMUDICT, CMU_DB)
KIWIX = httpx.AsyncClient(base_url=KIWIX_URL, timeout=60)

app = FastAPI(title="wordtools", docs_url="/api/docs", openapi_url="/api/openapi.json")
app.include_router(library_router)
app.include_router(gutenberg_router)
app.include_router(books.router)
app.include_router(wikigraph.router)
threading.Thread(target=books.warm, daemon=True).start()
MORPHY = wn.morphy.Morphy(EN)

Word = Query(..., min_length=1, max_length=64)


def _norm(word: str) -> str:
    return word.strip().lower()


@app.get("/", include_in_schema=False)
async def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/health")
async def health():
    return {"cmudict_words": CMUD.words, "wordnet": WN_LEXICON, "kiwix": KIWIX_URL, "wiktionary": WIKT_BOOK, "wikipedia": WIKI_BOOK,
            "bookshelf": books.ready(), "wikigraph": wikigraph.ready()}


@app.get("/api/pronounce")
async def pronounce(word: str = Word):
    w = _norm(word)
    return {"word": w, "pronunciations": CMUD.pronounce(w)}


@app.get("/api/rhymes")
async def rhymes(word: str = Word, type: str = Query("perfect", pattern="^(perfect|near)$"),
                 limit: int = Query(300, ge=1, le=1000)):
    """Perfect rhymes by syllable count, or type=near: scored near rhymes, best first (limit applies to near)."""
    w = _norm(word)
    if type == "near":
        found = await run_in_threadpool(CMUD.near_rhymes, w, limit)
        return {"word": w, "type": type, "in_cmudict": bool(CMUD.pronounce(w)), "words": found}
    groups = CMUD.rhymes(w)
    return {"word": w, "in_cmudict": bool(CMUD.pronounce(w)),
            "by_syllables": [{"syllables": k, "words": v} for k, v in sorted(groups.items())]}


# wn shares one SQLite connection; concurrent queries from the threadpool fail with
# "sqlite3.InterfaceError: bad parameter or other API misuse", so serialize WordNet access.
_WN_LOCK = threading.RLock()


@lru_cache(maxsize=256)
def _thesaurus(w: str) -> dict:
    with _WN_LOCK:
        return thesaurus_lookup(EN, w)


@app.get("/api/thesaurus")
async def thesaurus(word: str = Word):
    return await run_in_threadpool(_thesaurus, _norm(word))


RELATIONS = ("synonyms", "antonyms", "related", "broader", "narrower")


def _lemmas(w: str) -> list[str]:
    """Base forms WordNet knows for an inflected word (drifted -> drift, nights -> night)."""
    if EN.synsets(w):
        return [w]
    found = []
    for forms in MORPHY(w).values():
        for f in forms:
            if f != w and f not in found and EN.synsets(f):
                found.append(f)
    return found


def _related(w: str, rel: str) -> dict:
    with _WN_LOCK:
        lemmas = _lemmas(w)
    words, seen = [], set()
    for lemma in lemmas:
        for item in _thesaurus(lemma)["groups"][rel]:
            key = item["word"].lower()
            if key not in seen:
                seen.add(key)
                words.append({"word": item["word"], "pos": item["pos"]})
    return {"word": w, "rel": rel, "lemmas": lemmas, "words": words}


@lru_cache(maxsize=256)
def _spread(w: str, rel: str, depth: int) -> dict:
    with _WN_LOCK:
        lemmas = _lemmas(w)
        words, truncated = spread(EN, lemmas, rel, depth)
    return {"word": w, "rel": rel, "depth": depth, "lemmas": lemmas, "words": words, "truncated": truncated}


@app.get("/api/related")
async def related(word: str = Word,
                  rel: str = Query("synonyms", pattern="^(" + "|".join(RELATIONS + ("sisters",)) + ")$"),
                  depth: int = Query(1, ge=1, le=4)):
    """One thesaurus group as a flat list of {word, pos}, for RiTa Lab transforms.

    depth > 1 follows the relation further and adds each word's depth. rel=sisters gives words
    that share a broader term. antonyms has no depth.
    """
    if rel == "sisters" or (depth > 1 and rel != "antonyms"):
        return await run_in_threadpool(_spread, _norm(word), rel, depth)
    return await run_in_threadpool(_related, _norm(word), rel)


@app.get("/api/senses")
def word_senses(word: str = Word):
    """The WordNet senses of a word. Each has a root (tree.n.01) that /api/branch takes."""
    w = _norm(word)
    with _WN_LOCK:
        lemmas = _lemmas(w)
        return {"word": w, "lemmas": lemmas, "senses": senses(EN, lemmas)}


@lru_cache(maxsize=12)  # a big branch is about 1 MB
def _branch(root: str, depth: int) -> dict | None:
    with _WN_LOCK:
        start = find(EN, root)
        if start is None:
            return None
        words, truncated = branch(EN, start, depth)
        return {"root": root, "definition": start.definition() or "", "pos": root.rsplit(".", 2)[1],
                "words": words, "truncated": truncated}


@app.get("/api/branch")
def word_branch(root: str = Query(..., min_length=5, max_length=80), depth: int = Query(12, ge=1, le=12)):
    """Every word under one WordNet sense, nearest first: {word, depth, main}. Stops after 2,000 synsets."""
    r = _norm(root)
    if not ROOT_RE.match(r):
        raise HTTPException(422, "root looks like tree.n.01: a word, n v a or r, and the sense number from /api/senses")
    found = _branch(r, depth)
    if found is None:
        raise HTTPException(404, f"no WordNet sense {r}")
    return found


_CACHE: "OrderedDict[str, dict]" = OrderedDict()


@app.get("/api/define")
async def define(word: str = Word):
    w = word.strip()
    if w in _CACHE:
        _CACHE.move_to_end(w)
        return _CACHE[w]
    html = None
    for candidate in dict.fromkeys([w, w.lower()]):
        path = quote(candidate.replace(" ", "_"), safe="")
        try:
            r = await KIWIX.get(f"/raw/{WIKT_BOOK}/content/{path}")
        except httpx.HTTPError as e:
            raise HTTPException(502, f"kiwix unreachable: {e}") from e
        if r.status_code == 200:
            html, w = r.text, candidate
            break
    if html is None:
        result = {"word": w, "found": False}
    else:
        parsed = await run_in_threadpool(parse_english, html)
        result = {"word": w, "found": parsed is not None, **(parsed or {})}
    _CACHE[w] = result
    if len(_CACHE) > 200:
        _CACHE.popitem(last=False)
    return result


async def _raw(book: str, page: str) -> str | None:
    """HTML of a page, following Kiwix's redirects (they point at /content/<book>/<page>). None if it isn't there."""
    for _ in range(4):
        r = await KIWIX.get(f"/raw/{book}/content/{quote(page, safe='')}")
        if r.status_code == 200:
            return r.text
        prefix = f"/content/{book}/"
        where = urlsplit(r.headers.get("location", "")).path
        if not r.is_redirect or prefix not in where:
            return None
        page = unquote(where.split(prefix, 1)[1])
    return None


async def _suggest(book: str, term: str) -> list[str]:
    r = await KIWIX.get("/suggest", params={"content": book, "term": term, "count": 10})
    if r.status_code != 200:
        return []
    return [x["value"] for x in r.json() if x.get("kind") == "path"]


_TEXTS: "OrderedDict[tuple[str, str], dict]" = OrderedDict()  # small: a long article is 100 KB of text


@app.get("/api/corpus/wiki")
async def corpus_wiki(title: str = Query(..., min_length=1, max_length=200),
                      book: str = Query("wikipedia", pattern="^(wikipedia|wiktionary)$")):
    """Running text of a Wikipedia article, or the English definitions and examples of a Wiktionary entry.

    found=false comes with suggestions (titles). A disambiguation page comes with options (titles).
    """
    name = title.strip()
    if not name:
        raise HTTPException(422, "title is empty")
    key = (book, name)
    if key in _TEXTS:
        _TEXTS.move_to_end(key)
        return _TEXTS[key]
    zim = WIKI_BOOK if book == "wikipedia" else WIKT_BOOK
    result = None
    try:
        pages = spellings(name) if book == "wikipedia" else list(dict.fromkeys([name.replace(" ", "_"), name.lower().replace(" ", "_")]))
        for page in pages:
            html = await _raw(zim, page)
            if html is None:
                continue
            if book == "wikipedia":
                found = await run_in_threadpool(article, html)
            else:
                text = entry(await run_in_threadpool(parse_english, html))
                found = {"title": page.replace("_", " "), "text": text, "words": len(text.split()),
                         "truncated": False, "disambiguation": False, "options": []}
            if found["text"] or found["options"]:
                result = {"book": book, "found": True, "licence": "CC BY-SA 4.0", **found}
                break
        if result is None:
            result = {"book": book, "found": False, "title": name, "suggestions": await _suggest(zim, name)}
    except httpx.HTTPError as e:
        raise HTTPException(502, f"kiwix unreachable: {e}") from e
    _TEXTS[key] = result
    if len(_TEXTS) > 12:
        _TEXTS.popitem(last=False)
    return result


# Pages with their own files. Caddy serves them on the Kiwix host (/books/, /graph/ and /), next to /content/.
class Pages(StaticFiles):
    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"      # ask each time, so a new version shows at once
        return response


for _page in ("home", "books", "graph", "shared"):
    app.mount(f"/{_page}", Pages(directory=STATIC / _page, html=True), name=_page)
