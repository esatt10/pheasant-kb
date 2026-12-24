from __future__ import annotations

import re

_WORD = re.compile(r"[a-z0-9][a-z0-9'’.:/_-]*", re.I)
STOP = frozenset(
    "a an the and or but if then than so of to in on at by for from with without into onto over "
    "under as is are was were be been being am do does did done have has had having it its this "
    "that these those there here which who whom whose what when where why how can could may might "
    "must shall should will would we you they he she i me my your our their his her them us also "
    "very more most much many some any all each every both either neither such only own same other "
    "another about after before between during through per via up down out off again once just "
    "let lets".split()
)
NEGATIONS = frozenset(
    "no not never none without cannot can't won't don't doesn't isn't aren't wasn't "
    "didn't couldn't shouldn't wouldn't nor neither".split()
)
_NUMBER_WORDS = {
    word: str(value)
    for value, word in enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve".split()
    )
} | {"twice": "2", "once": "1", "half": "0.5"}
_DIGITS = re.compile(r"\d[\d,]*(?:[.:]\d+)*%?")


def stem(word: str) -> str:
    word = word.lower().replace("’", "'").strip("'.:/-_")
    if word.endswith("'s"):
        word = word[:-2]
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    for tail in ("ing", "ed"):
        if word.endswith(tail) and len(word) - len(tail) >= 3:
            root = word[: -len(tail)]
            doubled = len(root) > 3 and root[-1] == root[-2] and root[-1] not in "lsz"
            root = root[:-1] if doubled else root
            return root[:-1] if root.endswith("e") else root
    if word.endswith("s") and not word.endswith("ss") and len(word) > 3:
        word = word[:-1]
    if word.endswith("e") and len(word) > 3:
        word = word[:-1]
    return word


def words(text: str) -> list[str]:
    return [match.group(0) for match in _WORD.finditer(str(text or ""))]


def content_words(text: str) -> set[str]:
    return {
        stem(word)
        for word in words(text)
        if word.lower().replace("’", "'") not in STOP
        and word.lower().replace("’", "'") not in NEGATIONS
        and stem(word)
    }


def negated(text: str) -> bool:
    return any(word.lower().replace("’", "'") in NEGATIONS for word in words(text))


def numbers(text: str) -> set[str]:
    found = {
        match.group(0).replace(",", "").rstrip(".:").lstrip("0") or "0"
        for match in _DIGITS.finditer(str(text or ""))
    }
    return found | {
        _NUMBER_WORDS[word.lower()] for word in words(text) if word.lower() in _NUMBER_WORDS
    }


def digits(text: str) -> set[str]:
    return {
        match.group(0).replace(",", "").rstrip(".:").lstrip("0") or "0"
        for match in _DIGITS.finditer(str(text or ""))
    }
