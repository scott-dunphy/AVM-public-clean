"""Plain string helpers for lookup keys and safe cells (2026-11-21, user: "We should not be using any regular
expressions").  Mechanical formatting only: what a text means is MetIQ's call, never these helpers'."""

from __future__ import annotations

import string

_ALNUM = frozenset(string.ascii_lowercase + string.digits)


def squash(text: object) -> str:
    """Runs of whitespace as one space, stripped."""
    return " ".join(str(text or "").split())


def alnum_words(text: object) -> str:
    """Casefolded ASCII letters and digits; every other run of characters is one space (a lookup key)."""
    t = str(text or "").casefold()
    return " ".join("".join(c if c in _ALNUM else " " for c in t).split())


def alnum_only(text: object) -> str:
    """Casefolded ASCII letters and digits only."""
    return "".join(c for c in str(text or "").casefold() if c in _ALNUM)


def is_lower_hex(text: str, length: int) -> bool:
    """``length`` characters of 0-9 / a-f (a sha256 is 64)."""
    return len(text) == length and all(c in "0123456789abcdef" for c in text)


_NUMERIC_CHARS = frozenset("0123456789+-.eE")


def is_numeric_text(text: str) -> bool:
    """A plain decimal number as written in a cell (``-12``, ``3.5``, ``1e6``): sign, digits, point, exponent only."""
    if not text or not set(text) <= _NUMERIC_CHARS or not any(c.isdigit() for c in text):
        return False
    try:
        float(text)
    except ValueError:
        return False
    return True


__all__ = ["alnum_only", "alnum_words", "is_lower_hex", "is_numeric_text", "squash"]
