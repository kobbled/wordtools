"""Collections of Project Gutenberg books as text files: the raw material for author models and concordances.

    python -m app.corpus            build what's new or changed (minutes on the Pi, one book at a time)
    python -m app.corpus keats poe-poems      only these
    python -m app.corpus --force    build everything again

collections.json lists them: name, kind, and the books' numbers from /api/gutenberg/search. Options:
  kind     "verse" keeps only poems, so prefaces and editors' notes go; "prose" keeps everything from the first real paragraph
  wrapped  the page breaks long lines of verse: join the pieces
  remove   a pattern to take out, such as a Bible's verse numbers

Writes CORPUS_DIR/<collection>/<number>.txt and CORPUS_DIR/index.json. Nothing here needs a backup: it can be rebuilt.
"""
import argparse
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

import httpx

from . import gutenberg

SPEC = Path(__file__).parent / "collections.json"
DIR = Path(os.environ.get("CORPUS_DIR", "/srv/data/corpus"))
LIMIT = 12_000_000          # more than any single book here: the King James Bible is 4 million characters
_ID = re.compile(r"^[a-z0-9-]{1,40}$")
_CAPITAL = re.compile(r"^[^\w]*[A-ZÀ-Þ]")
_NOTE = re.compile(r"\b(edition|manuscript|editor|variant|footnote|transcriber|ms\.|published in)\b|^_?\d+|^line \d+|^\{|—ed\.| :$", re.I | re.M)


# Words of the people who typed the book in, not of the author. Around these, everything out to the edge of the book goes
_TYPIST = re.compile(r"transcriber|redactor|\be-?texts?\b|\be-?books?\b|proof-?read|\bascii\b|\S@\S+\.\w|typographical|grosset|"
                     r"(following|minor) (changes|corrections|errors)", re.I)
# printers' lines, which go by themselves
_PRINTER = re.compile(r"^entered,? according to act of|\ball rights reserved\b|^(harper|macmillan|scribner)\b.*\b(new york|london)\b", re.I | re.S)
_END = re.compile(r"[.!?;,:—-][\"'”’)\]]*$")


def trim(blocks: list[str]) -> list[str]:
    """Without the typists' notes: up to the last one in the first 20 paragraphs, and from the first one in the last 60."""
    near = min(20, len(blocks) // 5)
    head = max((i + 1 for i in range(near) if _TYPIST.search(blocks[i])), default=0)
    near = min(60, len(blocks) // 5)
    tail = next((i for i in range(len(blocks) - near, len(blocks)) if _TYPIST.search(blocks[i])), len(blocks))
    return [b for b in blocks[head:tail] if not (len(b) < 300 and _PRINTER.search(b))]


def is_list(block: str) -> bool:
    """A contents page set as verse: hardly a line of it ends like a line of a poem."""
    lines = block.split("\n")
    return len(lines) > 2 and sum(bool(_END.search(x)) for x in lines) <= 0.2 * len(lines)


def unwrap(block: str) -> str:
    """A line of verse starts with a capital, so one that doesn't belongs to the line before."""
    out: list[str] = []
    for line in block.split("\n"):
        if out and not _CAPITAL.match(line):
            out[-1] += " " + line
        else:
            out.append(line)
    return "\n".join(out)


# "nor voice, nor shout, 10", "against my heart.560", "without avail;— _85": line numbers. Years stay
_LINE_NUMBER = re.compile(r"(?<=[^\d\s_])(\d{1,4}|[ \t]*_\d{1,4}|[ \t]+(?!1[5-9]\d\d$)\d{0,3}[05])$", re.M)


def is_verse(block: str) -> bool:
    lines = block.split("\n")
    return len(lines) > 1 and sum(bool(_CAPITAL.match(x)) for x in lines) >= 0.6 * len(lines) and (
        len(lines) > 7 or not _NOTE.search(block)) and 2 * len(re.findall(r" :$", block, re.M)) < len(lines)     # an index of first lines


def shape(text: str, spec: dict, seen: set | None = None) -> str:
    """The text of a book for its collection. seen: passages of the collection's other books, which aren't repeated."""
    if spec.get("remove"):
        text = re.sub(spec["remove"], "", text)
    blocks = trim([b.strip() for b in text.split("\n\n") if b.strip()])
    if spec.get("wrapped"):
        blocks = [unwrap(b) for b in blocks]
    if spec["kind"] == "verse":
        blocks = [_LINE_NUMBER.sub("", b) for b in blocks]
        blocks = [b for i, b in enumerate(blocks) if is_verse(b) and not (i < 4 and is_list(b))]
    else:                   # past the title page
        first = next((i for i, b in enumerate(blocks) if len(b.split()) >= 20), 0)
        while first and len(blocks[first - 1].split()) > 4 and _END.search(blocks[first - 1]):
            first -= 1      # In the beginning God created the heaven and the earth.
        blocks = blocks[first:]
    if seen is not None:
        keys = {b: gutenberg.fold(b) for b in blocks if len(b) > 100}
        blocks = [b for b in blocks if keys.get(b) not in seen]
        seen.update(keys.values())
    return "\n\n".join(blocks)


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def load(path: Path = SPEC) -> dict:
    specs = json.loads(path.read_text(encoding="utf-8"))
    for cid, s in specs.items():
        if not _ID.match(cid) or s.get("kind") not in ("verse", "prose") or not s.get("name") or not s.get("books"):
            raise ValueError(f"{path.name}: {cid} needs a name, a kind (verse or prose) and books")
        if len(set(s["books"])) != len(s["books"]):
            raise ValueError(f"{path.name}: {cid} lists a book twice")
        re.compile(s.get("remove") or "")
    return specs


def _index() -> dict:
    try:
        return {c["id"]: c for c in json.loads((DIR / "index.json").read_text(encoding="utf-8"))["collections"]}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.corpus", description="Save collections of Project Gutenberg books as text files.")
    ap.add_argument("collections", nargs="*", help="only these (default: all in collections.json)")
    ap.add_argument("--force", action="store_true", help="build again even if nothing changed")
    args = ap.parse_args(argv)
    specs, done, problems = load(), _index(), []
    unknown = [c for c in args.collections if c not in specs]
    if unknown:
        ap.error(f"no such collection: {', '.join(unknown)} (there are {', '.join(specs)})")
    # a file is built again when the way it's made changes
    code = hashlib.sha1(b"".join(Path(f).read_bytes() for f in (__file__, gutenberg.__file__))).hexdigest()
    con = gutenberg.catalogue()
    date = con.execute("SELECT value FROM meta WHERE key='date'").fetchone()[0]

    for cid, spec in specs.items():
        if args.collections and cid not in args.collections:
            continue
        options = {k: v for k, v in spec.items() if k != "name"}
        stamp = hashlib.sha1(json.dumps([code, date, options], sort_keys=True).encode()).hexdigest()[:12]
        old = {b["id"]: b for b in done.get(cid, {}).get("books", [])}
        books, made, start, seen = [], 0, time.monotonic(), set()
        # one new book means building the whole collection: what counts as repeated depends on the others
        same = not args.force and len(old) == len(spec["books"]) and all(
            old.get(n, {}).get("stamp") == stamp and (DIR / cid / f"{n}.txt").exists() for n in spec["books"])
        for number in spec["books"]:
            path = DIR / cid / f"{number}.txt"
            if same:
                books.append(old[number])
                continue
            row = con.execute("SELECT * FROM book WHERE id = ?", (number,)).fetchone()
            why = "not in the library"
            if row is not None:
                try:
                    reader = gutenberg.read(row, LIMIT)
                    if reader and "public domain" not in reader.rights.lower():
                        raise ValueError(f"not in the public domain: {reader.rights or 'no word about its rights'}")
                    text = shape(reader.result(), spec, seen) if reader else ""
                    words = len(text.split())
                    if words >= 200:
                        write(path, text + "\n")
                        books.append({"id": number, "title": gutenberg.neat(row["title"]), "author": row["author"], "words": words,
                                      "rights": reader.rights, "file": f"{cid}/{number}.txt", "stamp": stamp})
                        made += 1
                        continue
                    why = f"only {words} words"
                except httpx.HTTPError as e:
                    why = f"kiwix: {e}"
                except ValueError as e:
                    why = str(e)
            problems.append(f"{cid}: {number} {gutenberg.neat(row['title'])[:50] if row else ''}: {why}")
            if number in old and path.exists():     # an older copy is better than none
                books.append(old[number])
        done[cid] = {"id": cid, "name": spec["name"], "kind": spec["kind"], "words": sum(b["words"] for b in books), "books": books}
        keep = {f"{b['id']}.txt" for b in books}
        for f in (DIR / cid).glob("*.txt"):         # books taken off the list
            if f.stem.isdigit() and f.name not in keep:
                f.unlink()
        # saved after each collection, so a build that's stopped can carry on
        write(DIR / "index.json", json.dumps({"date": date, "collections": [done[c] for c in specs if c in done]}, ensure_ascii=False, indent=1))
        print(f"{cid}: {len(books)} books, {done[cid]['words']:,} words{f' ({made} built in {time.monotonic() - start:.0f} s)' if made else ' (no change)'}", flush=True)
    con.close()
    for p in problems:
        print(f"! {p}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
