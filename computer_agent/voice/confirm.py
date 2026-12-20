"""Spoken approval: the agent says a random two-digit code; only that code,
said back, approves. "Yes" or "confirm" does not: the agent's own voice and
any other audio in the room say those words too."""

from __future__ import annotations

import random
import re

ONES = {"zero": 0, "oh": 0, "one": 1, "two": 2, "to": 2, "too": 2, "three": 3, "four": 4, "for": 4, "five": 5,
        "six": 6, "seven": 7, "eight": 8, "ate": 8, "nine": 9}
TEENS = {"ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
         "seventeen": 17, "eighteen": 18, "nineteen": 19}
TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80,
        "ninety": 90}
FILLER = {"ok", "okay", "yes", "its", "it", "is", "the", "code", "uh", "um", "and"}
WORDS = {v: k for k, v in ONES.items() if k in ("zero", "one", "two", "three", "four", "five", "six", "seven",
                                                "eight", "nine")}


def new_code(rng: random.Random | None = None) -> str:
    """Two different digits, never starting with 0 (\"oh\" is too easy to mishear)."""
    r = rng or random.SystemRandom()
    first = r.randint(1, 9)
    return f"{first}{r.choice([d for d in range(10) if d != first])}"


def spoken(code: str) -> str:
    return " ".join(WORDS[int(d)] for d in code)


def heard_code(text: str) -> str | None:
    """The digits in what was heard, or None if anything else was said
    (a word that is neither a number nor a filler)."""
    words = re.sub(r"[^a-z0-9 ]", " ", text.lower().replace("'", "").replace("-", " ")).split()
    digits, i = "", 0
    while i < len(words):
        w = words[i]
        if w.isdigit():
            digits += w
        elif w in TENS:
            n = TENS[w]
            if i + 1 < len(words) and words[i + 1] in ONES and ONES[words[i + 1]] > 0:
                n += ONES[words[i + 1]]
                i += 1
            digits += str(n)
        elif w in TEENS:
            digits += str(TEENS[w])
        elif w in ONES:
            digits += str(ONES[w])
        elif w not in FILLER:
            return None
        i += 1
    return digits or None


def matches(code: str, text: str) -> bool:
    return heard_code(text) == code
