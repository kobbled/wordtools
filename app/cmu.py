"""CMUdict → SQLite rhyme index.

The index lives on disk (SQLite), not in Python dicts, so the service stays small on a 1 GB Pi.
It is rebuilt automatically when cmudict.dict is newer than the index or SCHEMA_VERSION changes.
"""
import os
import re
import sqlite3

from . import near

SCHEMA_VERSION = 2   # bump when SCHEMA changes: an index built by older code is then rebuilt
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
CREATE TABLE rparts (       -- distinct rhyming parts, for near-rhyme search
    rpart TEXT PRIMARY KEY,
    nv    INTEGER NOT NULL, -- vowels in the rhyming part
    v1    TEXT NOT NULL     -- its first (stressed) vowel, no digit
) WITHOUT ROWID;
CREATE INDEX rparts_shape ON rparts(nv, v1);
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
    shapes = []
    for rpart in {r[3] for r in rows}:
        vowels, _ = near.split(rpart)
        if vowels:
            shapes.append((rpart, len(vowels), vowels[0]))
    con.executemany("INSERT INTO rparts VALUES (?,?,?)", shapes)
    con.execute("INSERT INTO meta VALUES ('source', ?)", (src,))
    con.execute("INSERT INTO meta VALUES ('entries', ?)", (str(len(rows)),))
    con.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    con.commit()
    con.close()
    os.replace(tmp, dst)
    return len(rows)


def is_current(src: str, db: str) -> bool:
    if not os.path.exists(db) or os.path.getmtime(db) < os.path.getmtime(src):
        return False
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return con.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    except sqlite3.DatabaseError:
        return False
    finally:
        con.close()


class CMU:
    def __init__(self, src: str, db: str):
        if not is_current(src, db):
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

    def near_rhymes(self, word: str, limit: int = 300) -> list[dict]:
        """Near rhymes, best first: {word, syllables, stress, score, kind} (see near.py).

        Words whose sounds match exactly but whose stress level differs (light / candlelight)
        are included with score 100 and kind "stress"; perfect rhymes are left out.
        """
        own = [r for (r,) in self.con.execute("SELECT DISTINCT rpart FROM pron WHERE word = ?", (word,))]
        parts: dict[str, tuple[int, str]] = {}
        for rpart in own:
            target = near.split(rpart)
            if not target[0]:
                continue
            vowels = near.close_vowels(target[0][0])
            cur = self.con.execute(
                f"SELECT rpart FROM rparts WHERE nv = ? AND v1 IN ({','.join('?' * len(vowels))})",
                (len(target[0]), *vowels))
            for (other,) in cur:
                if other in own:
                    continue
                cand = near.split(other)
                sc = near.score(near.distance(target, cand))
                if sc >= near.MIN_SCORE and sc > parts.get(other, (0, ""))[0]:
                    parts[other] = (sc, near.kind(target, cand))
        # best rhyming parts first, until there are enough words
        perfect = {w for r in own for (w,) in self.con.execute("SELECT word FROM pron WHERE rpart = ?", (r,))}
        best: dict[str, dict] = {}
        last = None
        for rpart, (sc, kd) in sorted(parts.items(), key=lambda kv: (-kv[1][0], kv[0])):
            if len(best) >= limit and sc != last:
                break
            last = sc
            for w, syl, stress in self.con.execute("SELECT word, syl, stress FROM pron WHERE rpart = ?", (rpart,)):
                if w not in perfect and w not in best:
                    best[w] = {"word": w, "syllables": syl, "stress": stress, "score": sc, "kind": kd}
        return sorted(best.values(), key=lambda d: (-d["score"], d["syllables"], d["word"]))[:limit]
