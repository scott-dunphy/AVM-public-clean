"""Shape checks for ids, codes and file names, without regular expressions (2026-11-21, user: "We should not be
using any regular expressions").

ASCII allowlists only: every check says which characters may appear where and how many.  These check the *form*
of keys the system makes or the user types (loan ids, batch labels, ZIP and CBSA codes, rule codes, file names);
what a document's text means is MetIQ's call, never these helpers'.

``LoanId``, ``Digits5``, ... are ``Annotated`` string types for contract fields (in place of pydantic
``Field(pattern=...)``); the ``is_*`` functions serve the same checks to plain code (CLI, web, store).
"""

from __future__ import annotations

import string
from collections.abc import Callable
from typing import Annotated

from pydantic import AfterValidator, WithJsonSchema

DIGITS = frozenset(string.digits)
LETTERS = frozenset(string.ascii_letters)
UPPER = frozenset(string.ascii_uppercase)
ALNUM = LETTERS | DIGITS
ID_CHARS = ALNUM | frozenset("_-")
"""Loan ids and batch labels: ASCII letters, digits, ``_`` and ``-``."""
SNAKE_CHARS = frozenset(string.ascii_lowercase + string.digits + "_")
FILENAME_FIRST = ID_CHARS
FILENAME_CHARS = ID_CHARS | frozenset(" .")
MAX_FILENAME_CHARS = 120
RULE_GROUPS = ("IN", "EN", "APP", "AI", "LN")


def only(text: object, chars: frozenset[str], *, first: frozenset[str] | None = None, min_len: int = 1,
         max_len: int | None = None) -> bool:
    """``text`` is a ``str`` of ``min_len``..``max_len`` characters, all in ``chars`` (the first in ``first``)."""
    if not isinstance(text, str) or len(text) < min_len or (max_len is not None and len(text) > max_len):
        return False
    if first is not None and text and text[0] not in first:
        return False
    return all(c in chars for c in text)


def is_digits(text: object, length: int | None = None) -> bool:
    """ASCII digits only; exactly ``length`` of them when given."""
    return only(text, DIGITS, min_len=length or 1, max_len=length)


def is_loan_id(text: object) -> bool:
    """Letters, digits, ``_`` and ``-``; at least one character."""
    return only(text, ID_CHARS)


def is_batch_label(text: object) -> bool:
    """A loan-id-shaped label that starts with a letter or digit."""
    return only(text, ID_CHARS, first=ALNUM)


def is_quarter(text: object) -> bool:
    """``YYYYQn`` with n 1-4 (``2026Q3``)."""
    return isinstance(text, str) and len(text) == 6 and is_digits(text[:4]) and text[4] == "Q" and text[5] in "1234"


def is_state_code(text: object) -> bool:
    """Two upper-case ASCII letters."""
    return only(text, UPPER, min_len=2, max_len=2)


def is_snake_code(text: object) -> bool:
    """Lower-case ASCII letters, digits and ``_``."""
    return only(text, SNAKE_CHARS)


def is_rule_code(text: object) -> bool:
    """``V-{IN|EN|APP|AI|LN}-NN`` with an optional lower-case letter (``V-IN-03``, ``V-AI-01``, ``V-EN-12b``)."""
    if not isinstance(text, str) or not text.startswith("V-"):
        return False
    group, sep, tail = text[2:].partition("-")
    if not sep or group not in RULE_GROUPS:
        return False
    if len(tail) == 3 and tail[2] in string.ascii_lowercase:
        tail = tail[:2]
    return is_digits(tail, 2)


def is_file_name(text: object) -> bool:
    """A plain file name: starts with a letter, digit, ``_`` or ``-``; then also spaces and dots; at most 120."""
    return only(text, FILENAME_CHARS, first=FILENAME_FIRST, max_len=MAX_FILENAME_CHARS)


def is_run_folder(text: object) -> bool:
    """A single-loan run folder ``YYYY-MM-DD_YYYYMMDDTHHMMSSZ``, with ``_n`` (1-3 digits) when two runs share a second."""
    if not isinstance(text, str) or len(text) < 27:
        return False
    h, tail = text[:27], text[27:]
    ok = (is_digits(h[0:4], 4) and h[4] == "-" and is_digits(h[5:7], 2) and h[7] == "-" and is_digits(h[8:10], 2)
          and h[10] == "_" and is_digits(h[11:19], 8) and h[19] == "T" and is_digits(h[20:26], 6) and h[26] == "Z")
    return ok and (tail == "" or (tail[0] == "_" and 1 <= len(tail) - 1 <= 3 and is_digits(tail[1:])))


ASSET_STEM_CHARS = frozenset(string.ascii_lowercase + string.digits + "_-")


def is_static_asset(name: object) -> bool:
    """``name.css`` / ``name.js`` with a stem of lower-case letters, digits, ``_`` and ``-``."""
    if not isinstance(name, str):
        return False
    stem, dot, ext = name.rpartition(".")
    return bool(dot) and ext in ("css", "js") and only(stem, ASSET_STEM_CHARS)


def _checked(check: Callable[[object], bool], what: str) -> Callable[[str], str]:
    def validate(v: str) -> str:
        if not check(v):
            raise ValueError(f"not a valid {what}: {v!r}")
        return v

    return validate


def _shape(check: Callable[[object], bool], what: str, description: str) -> object:
    """``Annotated`` string type checked by ``check``; its JSON Schema says the shape in words."""
    return Annotated[str, AfterValidator(_checked(check, what)),
                     WithJsonSchema({"type": "string", "description": description})]


LoanId = _shape(is_loan_id, "loan id", "letters, digits, '_' and '-' only")
BatchLabel = _shape(is_batch_label, "batch label", "letters, digits, '_' and '-'; starts with a letter or digit")
Digits5 = _shape(lambda v: is_digits(v, 5), "5-digit code", "exactly 5 digits (as text)")
Quarter = _shape(is_quarter, "quarter", "YYYYQn, n 1-4 (for example 2026Q3)")
StateCode = _shape(is_state_code, "state code", "two upper-case letters (for example TX)")
SnakeCode = _shape(is_snake_code, "code", "lower-case letters, digits and '_'")
RuleCode = _shape(is_rule_code, "rule code", "V-IN-NN, V-EN-NN, V-APP-NN, V-AI-NN or V-LN-NN, optional lower-case letter")

__all__ = [
    "BatchLabel", "Digits5", "ID_CHARS", "LoanId", "MAX_FILENAME_CHARS", "Quarter", "RuleCode", "SnakeCode",
    "StateCode", "is_batch_label", "is_digits", "is_file_name", "is_loan_id", "is_quarter", "is_rule_code",
    "is_run_folder", "is_snake_code", "is_state_code", "is_static_asset", "only",
]
