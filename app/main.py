"""wordtools: offline rhymes, thesaurus and definitions for the homelab.

  /api/pronounce?word=  CMUdict phones, syllables, stress
  /api/rhymes?word=     CMUdict perfect rhymes grouped by syllable count
  /api/thesaurus?word=  WordNet (OEWN) senses + grouped synonyms/antonyms/related/broader/narrower
  /api/define?word=     Wiktionary (English section) via kiwix-serve
  /api/health           dataset status
  /                     web UI (static/index.html)
"""
import os
from functools import lru_cache
from collections import OrderedDict
from pathlib import Path
from urllib.parse import quote

import httpx
import wn
from fastapi import FastAPI, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse

from .cmu import CMU
from .thes import thesaurus as thesaurus_lookup
from .wikt import parse_english

KIWIX_URL = os.environ.get("KIWIX_URL", "http://kiwix:8080")
WIKT_BOOK = os.environ.get("WIKT_BOOK", "wiktionary_en_all_nopic")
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

Word = Query(..., min_length=1, max_length=64)


def _norm(word: str) -> str:
    return word.strip().lower()


@app.get("/", include_in_schema=False)
async def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/health")
async def health():
    return {"cmudict_words": CMUD.words, "wordnet": WN_LEXICON, "kiwix": KIWIX_URL, "wiktionary": WIKT_BOOK}


@app.get("/api/pronounce")
async def pronounce(word: str = Word):
    w = _norm(word)
    return {"word": w, "pronunciations": CMUD.pronounce(w)}


@app.get("/api/rhymes")
async def rhymes(word: str = Word):
    w = _norm(word)
    groups = CMUD.rhymes(w)
    return {"word": w, "in_cmudict": bool(CMUD.pronounce(w)),
            "by_syllables": [{"syllables": k, "words": v} for k, v in sorted(groups.items())]}


@lru_cache(maxsize=256)
def _thesaurus(w: str) -> dict:
    return thesaurus_lookup(EN, w)


@app.get("/api/thesaurus")
async def thesaurus(word: str = Word):
    return await run_in_threadpool(_thesaurus, _norm(word))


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
