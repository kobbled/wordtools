"""CMUdict → SQLite rhyme index.

The index lives on disk (SQLite), not in Python dicts, so the service stays small on a 1 GB Pi.
It is rebuilt automatically when cmudict.dict is newer than the index.
"""
import os
import re
import sqlite3

SCHEMA = """
CREATE TABLE pron (
    word    TEXT NOT NULL,   -- lower-case headword, variant suffix removed
    variant INTEGER NOT NULL,
    phones  TEXT NOT NULL,   -- ARPAbet, space separated, with stress digits
    rpart   TEXT NOT NULL,   -- rhyming part: last stressed vowel to the end
    syl     INTEGER NOT NULL,
    stress  TEXT NOT NULL    -- one digit per vowel, e.g. '100'
);
CREATE INDEX pron_word ON pron(word);
CREATE INDEX pron_rpart ON pron(rpart);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
"""

_VARIANT = re.compile(r"^(.*?)\((\d+)\)$")


def rhyming_part(phones: list[str]) -> list[str]:
    for i in range(len(phones) - 1, -1, -1):
        if phones[i][-1] in "12":
            return phones[i:]
    return phones


def build(src: str, dst: str) -> int:
    tmp = dst + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    con = sqlite3.connect(tmp)
    con.executescript(SCHEMA)
    rows = []
    with open(src, encoding="utf-8") as f:
        for line in f:
            line = line.split("#", 1)[0].strip()
            if not line:
                continue
            word, *phones = line.split()
            m = _VARIANT.match(word)
            variant = int(m.group(2)) if m else 1
            word = (m.group(1) if m else word).lower()
            vowels = [p[-1] for p in phones if p[-1].isdigit()]
            rows.append((word, variant, " ".join(phones), " ".join(rhyming_part(phones)),
                         len(vowels), "".join(vowels)))
    con.executemany("INSERT INTO pron VALUES (?,?,?,?,?,?)", rows)
    con.execute("INSERT INTO meta VALUES ('source', ?)", (src,))
    con.execute("INSERT INTO meta VALUES ('entries', ?)", (str(len(rows)),))
    con.commit()
    con.close()
    os.replace(tmp, dst)
    return len(rows)


class CMU:
    def __init__(self, src: str, db: str):
        if not os.path.exists(db) or os.path.getmtime(db) < os.path.getmtime(src):
            build(src, db)
        self.con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, check_same_thread=False)
        self.words = self.con.execute("SELECT COUNT(DISTINCT word) FROM pron").fetchone()[0]

    def pronounce(self, word: str) -> list[dict]:
        cur = self.con.execute(
            "SELECT phones, syl, stress FROM pron WHERE word = ? ORDER BY variant", (word,))
        return [{"phones": p, "syllables": s, "stress": st} for p, s, st in cur]

    def rhymes(self, word: str, limit: int = 400) -> dict[int, list[str]]:
        """Perfect rhymes grouped by syllable count."""
        cur = self.con.execute(
            """SELECT p2.word, MIN(p2.syl) FROM pron p1
               JOIN pron p2 ON p2.rpart = p1.rpart
               WHERE p1.word = ? AND p2.word <> p1.word
               GROUP BY p2.word ORDER BY MIN(p2.syl), p2.word LIMIT ?""",
            (word, limit))
        out: dict[int, list[str]] = {}
        for w, syl in cur:
            out.setdefault(syl, []).append(w)
        return out
