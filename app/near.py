"""Near-rhyme scoring: how far apart two rhyming parts sound, from phoneme features.

A rhyming part runs from the last stressed vowel to the end of the word (light -> AY T).
Two parts with the same number of vowels are compared piece by piece:
  - vowels by position in the mouth (height, backness), at the start and end of the vowel,
    so diphthongs count as movements; r-coloured ER is set apart
  - consonant clusters by weighted edit distance: manner, place and voicing
The stressed vowel counts most. score() is 100 for the same sounds and falls to 0.

RiTa Lab has the same model in site/js/lib/sound.js, for when wordtools is offline.
Keep the numbers in step.
"""
from functools import lru_cache

# start height, start backness, end height, end backness (0 = high/front, 1 = low/back)
VOWELS = {
    "IY": (0, 0, 0, 0), "IH": (.2, .15, .2, .15), "EY": (.35, 0, .1, 0), "EH": (.6, .1, .6, .1),
    "AE": (.85, .15, .85, .15), "AA": (1, .7, 1, .7), "AO": (.75, .95, .75, .95), "AH": (.6, .55, .6, .55),
    "OW": (.4, 1, .15, .95), "UH": (.2, .85, .2, .85), "UW": (0, .95, 0, .95), "AY": (1, .5, .15, .1),
    "AW": (1, .5, .15, .9), "OY": (.7, .95, .15, .1), "ER": (.5, .5, .5, .5),
}
# manner, place (0 = lips, 1 = throat), voiced
CONSONANTS = {
    "P": ("stop", 0, 0), "B": ("stop", 0, 1), "T": ("stop", .4, 0), "D": ("stop", .4, 1),
    "K": ("stop", .9, 0), "G": ("stop", .9, 1), "CH": ("affr", .55, 0), "JH": ("affr", .55, 1),
    "F": ("fric", .1, 0), "V": ("fric", .1, 1), "TH": ("fric", .3, 0), "DH": ("fric", .3, 1),
    "S": ("fric", .4, 0), "Z": ("fric", .4, 1), "SH": ("fric", .55, 0), "ZH": ("fric", .55, 1),
    "HH": ("fric", 1, 0), "M": ("nasal", 0, 1), "N": ("nasal", .4, 1), "NG": ("nasal", .9, 1),
    "L": ("liquid", .4, 1), "R": ("liquid", .5, 1), "W": ("glide", 0, 1), "Y": ("glide", .7, 1),
}
MANNER = {
    frozenset(p): d for p, d in (
        (("stop", "affr"), .4), (("affr", "fric"), .4), (("stop", "fric"), .7),
        (("nasal", "liquid"), .6), (("liquid", "glide"), .4), (("nasal", "stop"), .8))
}
STRESSED_WEIGHT = 1.3
UNSTRESSED_WEIGHT = .6
WEAK_AH_IH = .2            # unstressed AH and IH are nearly the same murmur (orange / hinge)
GAP = .5
LIGHT_GAP = .35            # adding or dropping T D S Z, as inflections do (light / lights)
H_GAP = .15                # a dropped H is barely heard (orange / door hinge)
RANGE = 1.5                # total distance at which the score reaches 0


@lru_cache(maxsize=None)
def vowel_distance(a: str, b: str) -> float:
    if a == b:
        return 0.0
    x, y = VOWELS[a], VOWELS[b]
    start = ((x[0] - y[0]) ** 2 + (x[1] - y[1]) ** 2) ** .5
    end = ((x[2] - y[2]) ** 2 + (x[3] - y[3]) ** 2) ** .5
    return min(1.0, .65 * start + .45 * end + (.35 if "ER" in (a, b) else 0))


@lru_cache(maxsize=None)
def consonant_distance(a: str, b: str) -> float:
    if a == b:
        return 0.0
    (m1, p1, v1), (m2, p2, v2) = CONSONANTS[a], CONSONANTS[b]
    manner = 0 if m1 == m2 else MANNER.get(frozenset((m1, m2)), 1)
    return min(1.0, .5 * manner + .5 * abs(p1 - p2) + (.15 if v1 != v2 else 0))


def _gap(c: str) -> float:
    if c == "HH":
        return H_GAP
    return LIGHT_GAP if c in ("T", "D", "S", "Z") else GAP


@lru_cache(maxsize=20000)
def cluster_distance(a: tuple, b: tuple) -> float:
    """Weighted edit distance between two consonant clusters."""
    if a == b:
        return 0.0
    prev = [0.0]
    for c in b:
        prev.append(prev[-1] + _gap(c))
    for x in a:
        row = [prev[0] + _gap(x)]
        for j, y in enumerate(b, 1):
            row.append(min(prev[j] + _gap(x), row[j - 1] + _gap(y), prev[j - 1] + consonant_distance(x, y)))
        prev = row
    return prev[-1]


def split(rpart: str) -> tuple[tuple, tuple]:
    """'AY1 T' -> (('AY',), (('T',),)): the vowels, and the cluster after each vowel."""
    vowels, clusters = [], []
    for p in rpart.split():
        if p[-1].isdigit():
            vowels.append(p[:-1])
            clusters.append([])
        elif clusters:
            clusters[-1].append(p)
    return tuple(vowels), tuple(tuple(c) for c in clusters)


def distance(a: tuple[tuple, tuple], b: tuple[tuple, tuple], stop: float = RANGE) -> float:
    """Distance between two split() rhyming parts with the same number of vowels."""
    total = 0.0
    for i, (x, y) in enumerate(zip(a[0], b[0])):
        if i == 0:
            total += STRESSED_WEIGHT * vowel_distance(x, y)
        else:                  # everything after the last stressed vowel is unstressed
            total += UNSTRESSED_WEIGHT * (WEAK_AH_IH if {x, y} == {"AH", "IH"} else vowel_distance(x, y))
        if total >= stop:
            return total
        total += cluster_distance(a[1][i], b[1][i])
        if total >= stop:
            return total
    return total


def score(dist: float) -> int:
    return max(0, int(100 * (1 - dist / RANGE) + .5))


def kind(a: tuple[tuple, tuple], b: tuple[tuple, tuple]) -> str:
    if a == b:
        return "stress"        # same sounds, only primary/secondary stress differs
    if a[0] == b[0]:
        return "assonance"     # same vowels, different consonants
    if a[1] == b[1]:
        return "consonance"    # same consonants, different vowels
    return "near"


def close_vowels(v: str) -> list[str]:
    """Stressed vowels near enough to v that the score can still reach MIN_SCORE."""
    limit = RANGE * (1 - MIN_SCORE / 100) / STRESSED_WEIGHT
    return [u for u in VOWELS if vowel_distance(v, u) <= limit]


MIN_SCORE = 45
