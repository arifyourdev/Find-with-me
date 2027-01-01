"""Helpers for the words in requests and names."""
from __future__ import annotations

import unicodedata

# Letters that Unicode does not split into a plain letter and a mark
_PLAIN = str.maketrans({"ß": "ss", "ø": "o", "Ø": "O", "ł": "l", "Ł": "L", "đ": "d", "Đ": "D", "æ": "ae", "Æ": "Ae",
                        "œ": "oe", "Œ": "Oe", "ı": "i", "ð": "d", "þ": "th", "Þ": "Th", "ə": "a", "Ə": "A"})


def fold(text: str) -> str:
    """'São Paulo' -> 'Sao Paulo'. Only Latin letters lose their marks; other scripts keep them."""
    if text.isascii():
        return text
    letters: list[str] = []
    for ch in unicodedata.normalize("NFKD", text.translate(_PLAIN)):
        if not (unicodedata.combining(ch) and letters and letters[-1].isascii()):
            letters.append(ch)
    return unicodedata.normalize("NFC", "".join(letters))


def singular(word: str) -> str:
    """Rough singular form. Applied to both sides of a comparison, so it only has to be consistent."""
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith(("ches", "shes", "sses", "xes")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def split_words(text: str) -> tuple[list[str], set[int]]:
    """The words of a text, and the positions of those that follow a comma or a similar mark."""
    text = unicodedata.normalize("NFKC", text).replace("&", " and ").replace("\u2019", "'").replace("'s", "")
    # Letters, digits and combining marks (needed for Hindi and other Indian scripts) form words.
    text = "".join(ch if unicodedata.category(ch)[0] in "LNM" else " , " if ch in ",;/|" else " " for ch in text)
    words: list[str] = []
    after_comma: set[int] = set()
    for part in text.split():
        if part == ",":
            after_comma.add(len(words))
        else:
            words.append(part)
    return words, after_comma


def tokenize(text: str) -> list[str]:
    return split_words(text)[0]


def phrase_key(text: str) -> tuple[str, ...]:
    return tuple(singular(word.lower()) for word in tokenize(text))
