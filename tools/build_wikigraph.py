#!/usr/bin/env python3
"""Build graph.db, the neighbours of every Wikipedia article, from Wikipedia's public clickstream:
how many times readers went from one article to another in a month (pairs with 10 or more).

  https://dumps.wikimedia.org/other/clickstream/   (CC0; use the month of your ZIM, so the titles match)
  python tools/build_wikigraph.py data/raw/clickstream-enwiki-2026-08.tsv.gz data/graph.db

Each article is one row with its best neighbours inside it, so the Pi's hard disk is read once per article.
Standard library only (and app/gutenberg.py). Takes a few minutes and about 6 GB of memory on a desktop.
"""
import gzip
import os
import random
import re
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.gutenberg import fold  # noqa: E402

SCHEMA_VERSION = 1      # app/wikigraph.py checks it
KEEP = 40               # neighbours for each article
SCHEMA = """
PRAGMA page_size = 8192;    -- a row has to fit inside a page to be a single read
CREATE TABLE article (
    title TEXT PRIMARY KEY,     -- as in the address: Baroque_music
    views INTEGER NOT NULL,     -- visits that month
    near TEXT NOT NULL          -- best first, one per line: title, tab, readers who went either way
) WITHOUT ROWID;
CREATE TABLE start (n INTEGER PRIMARY KEY, title TEXT NOT NULL);     -- well-read articles, for Random
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
"""
FIND = """
CREATE TABLE find (             -- well-read articles by what someone would type, for suggestions
    key TEXT NOT NULL,          -- fold(title), and for the best-read also from each later word: "einstein"
    whole INTEGER NOT NULL,     -- 1 for the whole title
    title TEXT NOT NULL,
    views INTEGER NOT NULL,
    PRIMARY KEY (key, title)
) WITHOUT ROWID;
"""
SKIP = {"Main_Page", "Hyphen-minus", "Undefined"}
# pages that link to everything, and pages about the news of the month
DULL = re.compile(r"^(Lists?_of_|Deaths_in_|Index_of_|Outline_of_|\d{4}$|\d{4}_in_)|_\(disambiguation\)$|_(discography|filmography)$")


def findable(con: sqlite3.Connection, least: int = 1000, by_word: int = 20_000) -> None:
    con.executescript(FIND)

    def keys():
        for title, views in rows:
            if title.endswith("_(disambiguation)"):
                continue
            words = fold(title.replace("_", " ")).split()
            yield " ".join(words), 1, title, views
            if views >= by_word:
                for i in range(1, len(words)):
                    yield " ".join(words[i:]), 0, title, views

    rows = con.execute("SELECT title, views FROM article WHERE views >= ?", (least,)).fetchall()
    con.executemany("INSERT OR IGNORE INTO find VALUES (?,?,?,?)", sorted(keys(), key=lambda k: (k[0], k[2], -k[1])))


def score(n: int, views: int, title: str) -> float:
    """How much two articles have to do with each other. Dividing by the neighbour's own traffic keeps
    pages everybody visits from being next to everything."""
    s = n / (views + 200) ** 0.45
    return s * 0.35 if DULL.search(title) else s


def read(lines) -> tuple[list[str], list[int], list[dict[int, int]]]:
    """titles, visits, and for each article {neighbour: readers, both ways together}."""
    ids: dict[str, int] = {}
    titles: list[str] = []
    views: list[int] = []
    near: list[dict[int, int]] = []

    def number(title: str) -> int:
        i = ids.get(title)
        if i is None:
            i = ids[title] = len(titles)
            titles.append(title)
            views.append(0)
            near.append({})
        return i

    for line in lines:
        part = line.rstrip("\n").split("\t")
        if len(part) != 4 or part[1] in SKIP:
            continue
        came, to, kind, n = part
        n = int(n)
        b = number(to)
        views[b] += n
        if kind != "link" or came == to or came in SKIP:
            continue
        a = number(came)
        near[a][b] = near[a].get(b, 0) + n
        near[b][a] = near[b].get(a, 0) + n
    return titles, views, near


def candidates(near: dict[int, int], titles: list[str], views: list[int], most: int = 60) -> dict[int, float]:
    ranked = sorted(((score(n, views[i], titles[i]), i) for i, n in near.items()), reverse=True)[:most]
    return {i: s for s, i in ranked}


def best(a: int, tops: list, titles: list[str], near: dict[int, int], keep: int = KEEP) -> list[tuple[str, int]]:
    """An article's neighbours, best first. Articles about the same thing also share neighbours: one that shares none is
    often noise (a joke, a robot), so it goes down."""
    mine = tops[a]
    ranked = []
    for i, s in mine.items():
        shared = len(mine.keys() & tops[i].keys())
        if shared:
            s *= 1 + 0.08 * min(shared, 6)
        elif min(len(mine), len(tops[i])) >= 10:
            s *= 0.25
        ranked.append((s, i))
    ranked.sort(reverse=True)
    return [(titles[i], near[i]) for _, i in ranked[:keep]]


def build(lines, dst: str, month: str = "") -> dict:
    titles, views, near = read(lines)
    tmp = dst + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    con = sqlite3.connect(tmp)
    con.executescript(SCHEMA)
    # in key order, the table is packed as it's written. Articles without neighbours fall back to the links in their text
    order = sorted((i for i in range(len(titles)) if near[i]), key=titles.__getitem__)

    tops = [candidates(x, titles, views) for x in near]

    def rows():
        for i in order:
            yield titles[i], views[i], "\n".join(f"{t}\t{n}" for t, n in best(i, tops, titles, near[i]))

    con.executemany("INSERT INTO article VALUES (?,?,?)", rows())
    findable(con)
    popular = sorted(order, key=lambda i: -views[i])[:60_000]
    known = [i for i in popular if len(near[i]) >= 12 and not DULL.search(titles[i]) and not re.match(r"\d{4}", titles[i])]
    random.Random(1).shuffle(known)
    con.executemany("INSERT INTO start VALUES (?,?)", enumerate(titles[i] for i in known))
    con.executemany("INSERT INTO meta VALUES (?,?)", (("month", month), ("articles", str(len(order)))))
    con.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    con.commit()
    con.close()
    os.replace(tmp, dst)
    return {"articles": len(titles), "with neighbours": len(order), "pairs": sum(map(len, near)) // 2}


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    src, dst = sys.argv[1:]
    start = time.time()
    month = re.search(r"\d{4}-\d{2}", os.path.basename(src))
    with gzip.open(src, "rt", encoding="utf-8", errors="replace", newline="\n") as lines:
        stats = build(lines, dst, month.group(0) if month else "")
    for k, v in stats.items():
        print(f"{v:>12,}  {k}")
    print(f"{dst}: {os.path.getsize(dst) / 1e6:.0f} MB in {time.time() - start:.0f} s")


if __name__ == "__main__":
    main()
