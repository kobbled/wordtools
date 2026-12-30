"""The Wikipedia graph: tools/build_wikigraph.py and app/wikigraph.py, on a made-up clickstream and a pretend Kiwix."""
import sqlite3
import threading
import time
from urllib.parse import unquote

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import wikigraph
from tools.build_wikigraph import build


def pair(a, b, n, kind="link"):
    return f"{a}\t{b}\t{kind}\t{n}\n"


POEMS = ["Sonnet", "Haiku", "Ode", "Villanelle", "Rhyme", "Metre", "Couplet", "Stanza", "Elegy", "Ballad", "Limerick"]
STREAM = [pair("other-search", p, 4000 - 100 * i, "external") for i, p in enumerate(POEMS)] \
    + [pair(a, b, 60 - abs(i - j)) for i, a in enumerate(POEMS) for j, b in enumerate(POEMS) if i != j] \
    + [pair("other-search", "Celebrity", 9_000_000, "external"), pair("Sonnet", "Celebrity", 70),
       pair("Sonnet", "Joke_robot", 65), *[pair("Joke_robot", f"Gag_{i}", 50) for i in range(12)],
       pair("other-search", "Albert_Einstein", 90_000, "external"), pair("Albert_Einstein", "Physics", 500),
       pair("other-search", "Sonnet_(disambiguation)", 3000, "external"), pair("Sonnet_(disambiguation)", "Sonnet", 90),
       pair("Hamletville", "Physics", 12), pair("Main_Page", "Sonnet", 99999), pair("Sonnet", "Sonnet", 500), "a broken line\n"]

ARTICLES = {
    "Hamletville": '<html><head><title>Hamletville</title></head><body><div class="mw-parser-output"><p>It is a <a href="Village">village</a> '
                   'by the <a href="Quiet_Sea">sea</a>, where they like <a href="Haiku">haiku</a>.</p></div></body></html>',
    "Tiny_place": '<html><head><title>Tiny place</title></head><body><div class="mw-parser-output"><p>A place with <a href="Village">one</a> '
                  'and <a href="Haiku">two</a> links.</p></div></body></html>',
}


def kiwix(request: httpx.Request) -> httpx.Response:
    path = unquote(request.url.raw_path.decode().split("?")[0])
    if path == "/suggest":
        q = request.url.params["term"]
        return httpx.Response(200, json=[
            {"value": "Category:Sonnets", "path": "Category:Sonnets", "kind": "path"},
            {"value": f"{q} from Kiwix", "path": f"{q}_from_Kiwix", "kind": "path"},
            {"value": "WWII", "path": "WWII", "kind": "path"}, {"value": f"containing '{q}'", "kind": "pattern"}])
    name = path.rsplit("/", 1)[-1]
    if name == "The_sonnet":
        return httpx.Response(302, headers={"location": f"/content/{wikigraph.BOOK}/Sonnet"})
    return httpx.Response(200, text=ARTICLES[name]) if name in ARTICLES else httpx.Response(
        200, text="<p>A poem.</p>") if name == "Sonnet" else httpx.Response(404)


def served(db, monkeypatch, answer=kiwix):
    for f in vars(wikigraph).values():
        if hasattr(f, "cache_clear"):
            f.cache_clear()
    monkeypatch.setattr(wikigraph, "DB", db)
    monkeypatch.setattr(wikigraph, "_HTTP", httpx.Client(transport=httpx.MockTransport(answer), base_url="http://kiwix"))
    app = FastAPI()
    app.include_router(wikigraph.router)
    return TestClient(app)


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "graph.db")
    build(iter(STREAM), path, "2026-08")
    return path


@pytest.fixture
def client(db, monkeypatch):
    return served(db, monkeypatch)


def near(db, title):
    with sqlite3.connect(db) as con:
        return dict(x.rsplit("\t", 1) for x in con.execute("SELECT near FROM article WHERE title = ?", (title,)).fetchone()[0].split("\n"))


def test_both_directions_are_counted(db):
    assert near(db, "Haiku")["Sonnet"] == "118"                 # 59 each way
    assert "Sonnet" not in near(db, "Sonnet") and "Main_Page" not in near(db, "Sonnet")


def test_pages_about_the_same_thing_come_first(db):
    order = list(near(db, "Sonnet"))
    assert order[0] in POEMS
    assert order.index("Celebrity") >= 10                       # everybody goes there
    assert order.index("Joke_robot") >= 10                      # shares no neighbours


def test_graph(client):
    g = client.get("/api/wiki/graph", params={"title": "sonnet", "depth": 1, "limit": 5}).json()
    assert (g["title"], g["source"]) == ("Sonnet", "readers")
    assert g["page"] == f"/content/{wikigraph.BOOK}/Sonnet"
    assert [n["depth"] for n in g["nodes"]] == [0, 1, 1, 1, 1, 1] and len(g["links"]) == 5
    assert not any("disambiguation" in n["id"] for n in g["nodes"])


def test_wider_graph(client):
    g = client.get("/api/wiki/graph", params={"title": "Sonnet", "depth": 2, "limit": 4, "branch": 2}).json()
    names = [n["id"] for n in g["nodes"]]
    assert len(names) == len(set(names)) and {n["depth"] for n in g["nodes"]} == {0, 1, 2}
    assert all(a in names and b in names and a != b for a, b, _ in g["links"])
    pairs = [frozenset(x[:2]) for x in g["links"]]
    assert len(pairs) == len(set(pairs))


def test_few_readers_are_helped_by_the_articles_links(client):
    g = client.get("/api/wiki/graph", params={"title": "Hamletville", "depth": 1}).json()
    names = [n["id"] for n in g["nodes"]]
    assert g["source"] == "both" and names[:2] == ["Hamletville", "Physics"] and {"Village", "Quiet_Sea", "Haiku"} <= set(names)


def test_no_readers_at_all(client):
    g = client.get("/api/wiki/graph", params={"title": "Tiny place"}).json()
    assert g["source"] == "links" and {"Village", "Haiku"} <= {n["id"] for n in g["nodes"]}


def test_redirects_and_unknown_titles(client):
    assert client.get("/api/wiki/graph", params={"title": "The sonnet"}).json()["title"] == "Sonnet"
    r = client.get("/api/wiki/graph", params={"title": "Nowhere at all"})
    assert r.status_code == 404 and "Nowhere at all" in r.json()["detail"]


def names(client, q, **more):
    return [x["name"] for x in client.get("/api/wiki/suggest", params={"q": q, **more}).json()]


def test_suggestions(client):
    assert names(client, "sonn")[0] == "Sonnet"
    assert "Category:Sonnets" not in names(client, "sonn") and "sonn from Kiwix" in names(client, "sonn")
    assert names(client, "einst")[0] == "Albert Einstein"       # from a later word
    assert names(client, "wwii")[0] == "WWII"                   # a redirect only Kiwix knows
    assert names(client, "???") == ["??? from Kiwix", "WWII"]


def test_suggestions_when_kiwix_is_slow(db, monkeypatch):
    def slow(request):
        raise httpx.ReadTimeout("slow")
    client = served(db, monkeypatch, slow)
    assert names(client, "sonn") == ["Sonnet"]
    assert client.get("/api/wiki/suggest", params={"q": "zzz"}).status_code == 502


def test_only_the_newest_search_waits_for_kiwix(db, monkeypatch):
    asked, go = [], threading.Event()

    def busy(request):
        asked.append(request.url.params["term"])
        go.wait(5)
        return httpx.Response(200, json=[{"value": "Late", "path": "Late", "kind": "path"}])
    served(db, monkeypatch, busy)
    assert wikigraph._titles("one", 5, 0.05) == ()              # Kiwix is still on it
    got = {}
    waiting = [threading.Thread(target=lambda q=q: got.update({q: wikigraph._titles(q, 5, 5)})) for q in ("two", "three")]
    for t in waiting:
        t.start()
        time.sleep(0.05)
    go.set()
    for t in waiting:
        t.join()
    assert asked == ["one", "three"] and got == {"two": (), "three": (("Late", "Late"),)}


def test_without_a_database(tmp_path, monkeypatch):
    client = served(str(tmp_path / "missing.db"), monkeypatch)
    assert wikigraph.ready() is None
    assert client.get("/api/wiki/start").json()["month"] is None
    assert client.get("/api/wiki/random").json()["title"]
    g = client.get("/api/wiki/graph", params={"title": "Hamletville"}).json()
    assert g["source"] == "links" and len(g["nodes"]) == 4
