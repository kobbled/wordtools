# wordtools

An offline rhyming dictionary, thesaurus and dictionary for a home server. It's a small FastAPI app with a single-page web UI, built for a Raspberry Pi 5 (1 GB) homelab with no internet access.

| Panel | Data source | How it's read |
|---|---|---|
| **Pronunciation and rhymes** | [CMUdict](https://github.com/cmusphinx/cmudict) | `cmudict.dict` is indexed into SQLite (`data/cmu.db`), rebuilt automatically when the source file or the index schema changes |
| **Thesaurus** | [Open English WordNet](https://en-word.net/) 2025 (`oewn:2025`) | The [`wn`](https://github.com/goodmami/wn) package's SQLite database, mounted read-only |
| **Dictionary** | English [Wiktionary](https://en.wiktionary.org/) ZIM | Fetched from a [kiwix-serve](https://github.com/kiwix/kiwix-tools) instance over HTTP (`/raw/...`), and the English section is parsed with Beautiful Soup |

Open `/#word` to look up a word. Every word in the results links to its own lookup.

It also has three pages for the Kiwix server next to it, which Caddy puts on Kiwix's own address (see `deploy/Caddyfile.snippet`):

| Page | What it is |
|---|---|
| `/` | A front page: one search box, and a card for each part of the server |
| `/graph/` | Wikipedia as a graph beside the article. The neighbours are the articles readers went to and came from, and the graph follows the links you click. Right-click or long-press centres it on an article without opening it |
| `/books/` | Every Project Gutenberg book in the ZIM on shelves by category, with covers. Sort by popularity, title, author, date, or how easy they are to read; filter by category, subject, author, era and reading level |

Nothing on them comes from the internet. They read two databases that are built on a desktop: see "Databases for the graph and the bookshelf".

## API

| Endpoint | Returns |
|---|---|
| `GET /api/pronounce?word=` | CMUdict phones, syllable count and stress digits for each pronunciation variant |
| `GET /api/rhymes?word=` | Perfect rhymes (matching from the last stressed vowel), grouped by syllable count |
| `GET /api/rhymes?word=&type=near&limit=` | Near rhymes, best first: `{word, syllables, stress, score, kind}`. `score` is 0–100 from phoneme features (`near.py`), cut off at 45. `kind` is `assonance` (same vowels), `consonance` (same consonants), `near`, or `stress` (same sounds, but primary vs secondary stress: *light* / *candlelight*). `limit` up to 1000, default 300 |
| `GET /api/thesaurus?word=` | WordNet senses (part of speech, definition, synonyms, antonyms, broader/narrower terms, examples) plus `groups`: synonyms, antonyms, related forms, broader and narrower words, each with the relation, sense, definition, examples and topic. Adjective synonyms follow WordNet `similar` and `also` links; satellite adjectives inherit antonyms from their head adjective (last 256 lookups cached) |
| `GET /api/define?word=` | Wiktionary English section: IPA, senses `{pos, def, example}`, etymology (last 200 lookups cached) |
| `GET /api/related?word=&rel=` | One thesaurus group (`synonyms`, `antonyms`, `related`, `broader`, `narrower`) as a flat `[{word, pos}]` list. Inflected words fall back to their WordNet base form (`drifted` → `drift`). Used by RiTa Lab's `.syn()` / `.ant()` transforms. `depth=2`–`4` follows the relation further out and adds each word's `depth`; `rel=sisters` gives words that share a broader term. Both stop after 400 synsets (`truncated: true`) |
| `GET /api/senses?word=` | Each WordNet sense of a word: `{root, pos, definition, words, narrower}`. The root (`tree.n.01`) is the word, `n v a r`, and the sense's number in this list, which can differ from Princeton WordNet's |
| `GET /api/branch?root=tree.n.01&depth=` | Every word under one sense, nearest first: `{word, depth, main}`. `main` means it's the word's first sense. Adjectives follow `similar` links. Stops after 2,000 synsets (`truncated: true`). Used by RiTa Lab's pool builder |
| `GET /api/library?kind=` · `GET/PUT/DELETE /api/library/{id}` | RiTa Lab's shared library: JSON documents (saved grammars, word pools and dice tables) stored as files in `LIBRARY_DIR`. Ids are `[a-z0-9-]`, 512 KB and 2,000 documents max, atomic writes. No authentication: LAN only |
| `GET /api/corpus/wiki?title=&book=` | A Wikipedia article as plain text, or with `book=wiktionary` a word's definitions, examples and etymology: `{found, title, text, words, truncated, disambiguation, options, licence}`. If there's no such page, `{found: false, suggestions}`. A cold article can take most of a minute on the Pi (last 12 cached) |
| `GET /api/gutenberg/search?q=&author=&title=&subject=&shelf=&limit=&offset=` | Project Gutenberg books: `{total, books: [{id, title, author, shelf}], date}`, most read first. `q` looks in titles and authors. `subject` looks inside the books with Kiwix's full-text index: best match first, among the top 60 (140 with other filters), and 3 to 10 seconds on the Pi (last 64 cached). `shelf` is a Library of Congress class (`PR`, `PS`, `Q`…): the library has no finer subjects |
| `GET /api/gutenberg/text?id=` | A book as plain text: `{found, id, title, author, shelf, text, words, truncated, verse, rights}`. The licence, contents, headings, notes, tables and page numbers are left out. Lines of verse stay lines, and a blank line ends a stanza or paragraph. Stops at 3.5 million characters (last 2 cached) |
| `GET /api/books?q=&category=&shelf=&subject=&author=&era=&level=&sort=&limit=&offset=` | The bookshelf: `{total, books, sort, facets}`. `category` can be repeated. `sort` is `popular`, `title`, `author`, `new`, `oldest`, `latest`, `easy`, `hard`, `relevance` or `random` (with `seed`). `year` is the one the summary gives (`dated: true`), or an estimate from the author's life |
| `GET /api/books/{id}` · `/shelves` · `/names?kind=&q=` | A book with its summary, tags, similar books and more by the author · the front page's rows · authors, subjects or shelves by name |
| `GET /api/wiki/graph?title=&depth=&limit=&branch=` | The articles around an article: `{title, page, source, nodes, links}`. `source` is `readers` (where people went), `links` (the article's own links, when few people read it) or `both` |
| `GET /api/wiki/summary?title=` · `/suggest?q=` · `/random` · `/start` | First paragraph and picture · titles as you type, most read first · a well-read article · where to begin |
| `GET /api/health` | Dataset status |
| `GET /api/docs` | OpenAPI / Swagger UI |

## Layout

```
app/
  main.py          FastAPI app and endpoints
  cmu.py           CMUdict -> SQLite rhyme index
  near.py          near-rhyme scoring from phoneme features (same model as RiTa Lab's sound.js)
  spread.py        /api/related with depth or rel=sisters: walks WordNet further out
  branch.py        /api/senses and /api/branch: everything under one WordNet sense
  wikt.py          Wiktionary (Kiwix HTML) English-section parser
  wiki.py          Wikipedia (Kiwix HTML) article -> plain text
  gutenberg.py     /api/gutenberg: catalogue in SQLite, full-text search, book page -> plain text
  corpus.py        collections of Gutenberg books -> text files (run by hand, see "Collections")
  collections.json the collections: Keats, Austen, Gothic novels...
  thes.py          WordNet thesaurus: grouped synonyms/antonyms/related/broader/narrower
  library.py       /api/library: RiTa Lab saved grammars as JSON files
  books.py         /api/books: the bookshelf
  wikigraph.py     /api/wiki: the graph, summaries and suggestions
  static/index.html  web UI (no external assets; light/dark)
  static/home/, books/, graph/, shared/   the pages for the Kiwix host. graph.js is built from web/graph
web/graph/         source of the graph page. Its drawing code (vs/) is from wiki-graph
tools/             build_books.py, build_wikigraph.py, and dev.py, which runs everything on one port like Caddy does
tests/             pytest, on made-up data
deploy/
  compose.snippet.yml   service block for docker-compose.yml
  Caddyfile.snippet     reverse-proxy routes (words.lab and /words/)
Dockerfile, requirements.txt (pinned)
deploy.sh           make wikipi pull, rebuild and restart (see "Deploy to wikipi")
```

## Data it expects

The data isn't in this repo. Mount it into the container:

| Env var | Default | What |
|---|---|---|
| `CMUDICT` | `/datasets/cmudict/cmudict.dict` | CMUdict source (tested with commit `74790861f6`) |
| `CMU_DB` | `/srv/data/cmu.db` | Where to write the derived rhyme index (needs a writable volume) |
| `WN_DATA` | `/datasets/wordnet/wn_data` | `wn` data directory containing `wn.db` |
| `WN_LEXICON` | `oewn:2025` | WordNet lexicon id |
| `KIWIX_URL` | `http://kiwix:8080` | kiwix-serve base URL |
| `WIKT_BOOK` | `wiktionary_en_all_nopic` | Wiktionary book name (kiwix-serve with `--nodatealiases`) |
| `WIKI_BOOK` | `wikipedia_en_all_maxi` | Wikipedia book name |
| `GUTENBERG_BOOK` | `gutenberg_en_all` | Project Gutenberg book name. Optional: without it, `/api/gutenberg` answers 404 |
| `GUTENBERG_DB` | `/srv/data/gutenberg.db` | Where to write the book catalogue (9 MB, rebuilt from the library when its date changes) |
| `CORPUS_DIR` | `/srv/data/corpus` | Where `app.corpus` writes its text files (53 MB; can be rebuilt) |
| `BOOKS_DB` | `/datasets/gutenberg/books.db` | The bookshelf. Without it, `/books/` says it's missing and the rest works |
| `WIKIGRAPH_DB` | `/datasets/wikigraph/graph.db` | Readers' paths between articles. Without it, the graph uses the links in each article |
| `LIBRARY_DIR` | `/srv/library` | Where `/api/library` stores documents (needs a writable volume; back it up) |

Build the WordNet database once with the **same `wn` version** as `requirements.txt` (the schema is version-specific):

```bash
pip install wn==1.1.1
python -c "import wn; wn.config.data_directory='/srv/datasets/wordnet/wn_data'; wn.add('english-wordnet-2025.xml.gz')"
```

## Databases for the graph and the bookshelf

Build them on a desktop and copy them to the Pi. Build them again when you update the ZIMs.

```bash
mkdir -p data/raw && cd data/raw
curl -O http://wikipi.local/raw/gutenberg_en_all/content/full_by_popularity.js       # the ZIM's own list
curl -O https://www.gutenberg.org/cache/epub/feeds/rdf-files.tar.bz2                 # 127 MB
curl -O https://dumps.wikimedia.org/other/clickstream/2026-08/clickstream-enwiki-2026-08.tsv.gz    # 507 MB, the ZIM's month
cd ../..
python tools/build_books.py data/raw/full_by_popularity.js data/raw/rdf-files.tar.bz2 data/books.db           # 1 minute, 234 MB
python tools/build_wikigraph.py data/raw/clickstream-enwiki-2026-08.tsv.gz data/graph.db                      # 3 minutes, 867 MB, 6 GB of memory
```

- Popularity is Project Gutenberg's downloads over 30 days, on the catalogue's date. Its summaries are written by a program, and the page says so.
- The clickstream only has pairs that 10 or more readers took in the month: 3.4 million of the 7.2 million articles. The rest get the links in their own text.

## Collections

`app/collections.json` lists authors' books by Project Gutenberg number (find them with `/api/gutenberg/search`). This saves them as text files, for author models and concordances:

```bash
cd /srv/compose && docker compose exec wordtools python -m app.corpus
```

It writes `CORPUS_DIR/<collection>/<number>.txt` and an `index.json` with titles and word counts. Run it again after changing the list: only the collections that changed are built (all of them after a change to the code). Name some to build only those, and use `--force` to build again.

- `kind: verse` keeps only the poems, so prefaces and editors' notes go. Verse line numbers go too.
- `kind: prose` starts at the first real paragraph.
- Passages that are in more than one book of a collection are kept once.
- Books that aren't in the public domain are refused. That's Project Gutenberg's "Public domain in the USA": check the author's dates for other countries.

## Run

With Docker Compose, next to Kiwix (see `deploy/`):

```bash
docker compose build wordtools && docker compose up -d wordtools
```

Locally, for development:

```bash
python -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
CMUDICT=/path/cmudict.dict CMU_DB=./data/cmu.db WN_DATA=/path/wn_data KIWIX_URL=http://wikipi.local \
  uvicorn app.main:app --reload --port 8000
```

The graph, bookshelf and front page need Kiwix on the same address. `tools/dev.py` does what Caddy does on the Pi, with the pages from a real Kiwix:

```bash
CMUDICT=... CMU_DB=./data/cmu.db WN_DATA=... KIWIX_URL=http://wikipi.local BOOKS_DB=data/books.db WIKIGRAPH_DB=data/graph.db \
  python tools/dev.py        # http://localhost:8765
cd web/graph && npm install && npm run build      # after changing the graph page: writes app/static/graph/graph.js
pip install pytest && python -m pytest tests
```

## Deploy to wikipi

The GitHub repo (`github.com/kobbled/wordtools`) is the source of truth. The Pi isn't signed in to GitHub, so changes go one way:

1. Edit and commit on the desktop (`~/Documents/git/wordtools`), then `git push`.
2. Run `./deploy.sh`. It refuses if you have uncommitted or unpushed work. Then, over SSH, it runs `git pull --ff-only` in the Pi's clone at `/srv/apps/wordtools` (public repo, HTTPS, no credentials), rebuilds the `wordtools` image, restarts it and waits for `/api/health`.

```bash
DRY_RUN=1 ./deploy.sh   # show what the Pi would pull
./deploy.sh             # pull, rebuild, restart
```

Don't edit files on the Pi: its clone only fast-forwards. `data/` (derived CMUdict index) and `library/` (RiTa Lab saved grammars) sit next to the code there and are git-ignored. `library/` is user data and is backed up nightly.

## Licences of the data it reads

CMUdict: BSD-2-Clause · Open English WordNet: CC BY 4.0 · Wiktionary and Wikipedia: CC BY-SA · Wikipedia clickstream: CC0 · Project Gutenberg catalogue: public domain.

The graph page reuses the layout and drawing code of [wiki-graph](https://github.com/blinpete/wiki-graph) and [anvaka/vs](https://github.com/anvaka/vs) (both MIT; notices in `web/graph/vs/` and `app/static/graph/THIRD-PARTY.txt`). The bookshelf takes ideas, but no code, from [Gutenberg-Book-Finder](https://github.com/TMFNK/Gutenberg-Book-Finder).

This repository doesn't include a licence for the code yet.

## Notes

WordNet access is serialized with a lock: the `wn` package shares one SQLite connection, and concurrent lookups from FastAPI's threadpool failed with `sqlite3.InterfaceError: bad parameter or other API misuse`.
