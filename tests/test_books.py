"""The bookshelf: tools/build_books.py and app/books.py, on a handful of made-up books."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import books
from tools.build_books import build, parse, person, title_key, written

RDF = """<rdf:RDF><pgterms:ebook rdf:about="ebooks/1">
<dcterms:issued rdf:datatype="x">1998-03-01</dcterms:issued><pgterms:downloads rdf:datatype="x">900</pgterms:downloads>
<pgterms:marc520>"The Glass Whale" is a novel published in 1871. A &amp; B. (This is an automatically generated summary.)</pgterms:marc520>
<pgterms:marc908>Reading ease score: 82.5 (6th grade). Easy to read.</pgterms:marc908>
<dcterms:creator><pgterms:agent><pgterms:name>Fernley, A. B. (Ada Bell), Baroness</pgterms:name>
<pgterms:birthdate rdf:datatype="x">1830</pgterms:birthdate><pgterms:deathdate rdf:datatype="x">1899</pgterms:deathdate>
<pgterms:webpage rdf:resource="https://en.wikipedia.org/wiki/Ada_Fernley"/></pgterms:agent></dcterms:creator>
<dcterms:subject><rdf:Description><dcam:memberOf rdf:resource="http://purl.org/dc/terms/LCSH"/>
<rdf:value>Whales -- Fiction</rdf:value></rdf:Description></dcterms:subject>
<pgterms:bookshelf><rdf:Description><rdf:value>Category: Novels</rdf:value></rdf:Description></pgterms:bookshelf>
<pgterms:bookshelf><rdf:Description><rdf:value>Sea Stories</rdf:value></rdf:Description></pgterms:bookshelf>
</pgterms:ebook></rdf:RDF>"""


def record(**more) -> dict:
    return {"name": None, "birth": None, "death": None, "downloads": 0, "summary": "", "auto": False, "issued": None, "ease": None,
            "categories": [], "shelves": [], "subjects": [], **more}


ROWS = [  # title, author, formats (page, EPUB, PDF), number, class: as in the ZIM
    ["The Glass Whale", "Baroness A. B. (Ada Bell) Fernley", "110", 1, "PR"],
    ["An Atlas of Émigré Birds", "Hugo Marsh", "110", 2, "QL"],
    ["Zebra Songs", "Hugo Marsh", "010", 3, "PR"],
    ["1001 Knots", "Anonymous", "110", 4, "TT"],
    ["Hard Whale Lore", "Lena Okoro", "110", 5, "QL"],
]
FOUND = {
    1: parse(RDF),
    2: record(name="Marsh, Hugo", birth=1700, death=1760, downloads=50, issued="2020-01-01", ease=40.0, categories=["Science"]),
    3: record(name="Marsh, Hugo", birth=1700, death=1760, downloads=70, issued="2005-01-01", ease=90.0, categories=["Novels", "Poetry"],
              subjects=["Whales -- Fiction"]),
    4: record(downloads=10, issued="2001-01-01"),
    5: record(name="Okoro, Lena", birth=1880, downloads=5, issued="2010-01-01", ease=50.0, categories=["Science"]),
}


@pytest.fixture
def client(tmp_path, monkeypatch):
    db = str(tmp_path / "books.db")
    build([list(r) for r in ROWS], FOUND, db, "2026-01-02")
    return served(db, monkeypatch)


def served(db, monkeypatch):
    for f in vars(books).values():
        if hasattr(f, "cache_clear"):
            f.cache_clear()
    monkeypatch.setattr(books, "DB", db)
    app = FastAPI()
    app.include_router(books.router)
    return TestClient(app)


def ids(client, **params):
    r = client.get("/api/books", params=params)
    assert r.status_code == 200, r.text
    return [b["id"] for b in r.json()["books"]]


def test_a_record_is_parsed():
    r = FOUND[1]
    assert (r["issued"], r["downloads"], r["ease"], r["birth"], r["death"]) == ("1998-03-01", 900, 82.5, 1830, 1899)
    assert r["summary"] == '"The Glass Whale" is a novel published in 1871. A & B.' and r["auto"]
    assert (r["categories"], r["shelves"], r["subjects"]) == (["Novels"], ["Sea Stories"], ["Whales -- Fiction"])
    assert r["author_wiki"] == "Ada_Fernley"


@pytest.mark.parametrize("name, shown", [
    ("Wells, H. G. (Herbert George)", "H. G. Wells"),
    ("Byron, George Gordon Byron, Baron", "George Gordon Byron"),
    ("Chesterfield, Philip Dormer Stanhope, Earl of", "Philip Dormer Stanhope, Earl of Chesterfield"),
    ("Burton, Richard Francis, Sir", "Sir Richard Francis Burton"),
    ("Alger, Horatio, Jr.", "Horatio Alger Jr."),
    ("Oliphant, Mrs. (Margaret)", "Mrs. Margaret Oliphant"),
    ("Lucian, of Samosata", "Lucian of Samosata"),
    ("Augustine, of Hippo, Saint", "Augustine of Hippo"),
    ("Thomas, Aquinas, Saint", "Thomas Aquinas"),
    ("More, Thomas, Saint", "Thomas More"),
    ("James I, King of England", "James I, King of England"),
    ("Trinity College (Randolph County, N.C.)", "as listed"),
    ("Plato", "as listed"), (None, "as listed"),
])
def test_author_names(name, shown):
    assert person(name, "as listed") == shown


def test_two_people_with_one_short_name_stay_apart(tmp_path, monkeypatch):
    rows = [["One", "J. B. (John) Smith", "110", 1, ""], ["Two", "J. B. (Jane) Smith", "110", 2, ""]]
    db = str(tmp_path / "b.db")
    build(rows, {1: record(name="Smith, J. B. (John)"), 2: record(name="Smith, J. B. (Jane)")}, db)
    got = served(db, monkeypatch).get("/api/books").json()["books"]
    assert {b["author"] for b in got} == {"J. B. (John) Smith", "J. B. (Jane) Smith"}


def test_year_written():
    assert written("A novel published in 1871 in London.", 1830, 1899) == (1871, True)
    assert written("A novel published in 1995 in a new edition.", 1830, 1899) == (1868, False)      # long after the author
    assert written("Written in the early 18th century.", None, None) == (1715, False)
    assert written("", None, None) == (None, False)


def test_sorting(client):
    assert title_key("The Glass Whale") == "glass whale"
    assert ids(client) == [1, 3, 2, 4, 5]
    assert ids(client, sort="title") == [2, 1, 5, 3, 4]         # "An" and "The" don't count, numbers come last
    assert ids(client, sort="author") == [1, 2, 3, 5, 4]        # by surname, nobody's last
    assert ids(client, sort="new") == [2, 5, 3, 4, 1]
    assert ids(client, sort="oldest")[-1] == 4 and ids(client, sort="latest")[-1] == 4      # no year: always last
    assert ids(client, sort="easy") == [3, 1, 5, 2, 4]
    assert ids(client, sort="hard") == [2, 5, 1, 3, 4]
    assert client.get("/api/books", params={"sort": "sideways"}).status_code in (400, 422)


def test_random_is_the_same_for_one_seed(client):
    assert sorted(ids(client, sort="random", seed=3)) == [1, 2, 3, 4, 5]
    assert ids(client, sort="random", seed=3) == ids(client, sort="random", seed=3)
    pages = [ids(client, sort="random", seed=3, limit=2, offset=o) for o in (0, 2, 4)]
    assert sum(pages, []) == ids(client, sort="random", seed=3)
    assert len({tuple(ids(client, sort="random", seed=s)) for s in range(1, 9)}) > 1


def test_search(client):
    assert ids(client, q="whale")[0] in (1, 5) and set(ids(client, q="whale")) == {1, 3, 5}     # title or subject
    assert ids(client, q="emigre bird") == [2]                  # no accents, unfinished word
    assert ids(client, q="fernley glass") == [1]
    assert ids(client, q="ada bell") == [1]                     # the long form of the name still finds it
    assert ids(client, q='"; DROP TABLE book') == []
    assert ids(client, q="whale", sort="hard")[0] == 5


def test_filters_and_counts(client):
    assert ids(client, category="Novels") == [1, 3]
    assert ids(client, category=["Novels", "Poetry"]) == [3]
    assert ids(client, shelf="Sea Stories") == [1]
    assert ids(client, subject="Whales -- Fiction") == [1, 3]
    assert ids(client, author="Hugo Marsh") == [3, 2]
    assert ids(client, era="1700–1799") == [3, 2]
    assert ids(client, level="Easy") == [1, 3]
    assert ids(client, category="Novels", level="Easy", author="A. B. Fernley") == [1]
    r = client.get("/api/books", params={"category": "Novels"}).json()
    assert r["total"] == 2 and ["Novels", 2] in r["facets"]["category"] and ["Easy", 2] in r["facets"]["level"]


def test_paging(client):
    assert ids(client, limit=2) + ids(client, limit=2, offset=2) + ids(client, limit=2, offset=4) == ids(client)
    assert client.get("/api/books", params={"limit": 2, "offset": 2}).json()["total"] == 5


def test_a_book(client):
    b = client.get("/api/books/1").json()
    assert (b["author"], b["year"], b["dated"], b["place"], b["level"], b["auto"]) == ("A. B. Fernley", 1871, True, 1, "Easy", True)
    assert b["page"].endswith("/The%20Glass%20Whale.1") and b["epub"].endswith(".1.epub")
    assert b["categories"] == [{"name": "Novels", "n": 2}]
    assert 3 in [x["id"] for x in b["similar"]]
    three = client.get("/api/books/3").json()
    assert three["page"] is None and three["epub"]              # only an EPUB
    assert [x["id"] for x in three["more"]] == [2]
    assert client.get("/api/books/99").status_code == 404


def test_shelves_and_names(client):
    shelves = client.get("/api/books/shelves").json()["shelves"]
    assert shelves[0]["total"] == 5 and [b["id"] for b in shelves[0]["books"]] == [1, 3, 2, 4, 5]
    assert client.get("/api/books/names", params={"kind": "author", "q": "mar"}).json() == [{"name": "Hugo Marsh", "n": 2}]
    assert client.get("/api/books/names", params={"kind": "subject", "q": "whal"}).json() == [{"name": "Whales -- Fiction", "n": 2}]


def test_warming_up(client):
    books.warm()
    assert books._shelves.cache_info().currsize == 1


def test_without_a_database(tmp_path, monkeypatch):
    client = served(str(tmp_path / "missing.db"), monkeypatch)
    books.warm()                                                # does nothing, quietly
    assert books.ready() is None
    for path in ("", "/shelves", "/1", "/names?kind=author&q=a"):
        r = client.get("/api/books" + path)
        assert r.status_code == 503 and "isn't installed" in r.json()["detail"]
