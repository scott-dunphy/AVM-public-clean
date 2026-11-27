"""Tiny formula DSL: one expression renders to an Excel formula *and* evaluates in Python.

Every live cell of the workbook (F) is an ``Expr``.  ``xl()`` gives the A1
formula text (without the leading ``=``) and ``ev(env)`` evaluates it with
Excel semantics, so the writer can store a cached value for every formula
cell and tests can recalculate a workbook model without LibreOffice.

Only the functions in ``ALLOWED_FUNCTIONS`` (F: identical in Excel and
LibreOffice) can be built.  References are lazy: ``Ref``/``Rng`` hold an
*anchor key* resolved through the book at render/eval time, so tabs can refer
to each other regardless of construction order.
"""

from __future__ import annotations

import calendar
import math
import statistics
from collections.abc import Callable, Iterable, Sequence
from datetime import date, datetime, timedelta
from typing import Any

from avm.contracts import add_months, excel_round  # excel_round: the one Excel ROUND (15 significant digits)

ALLOWED_FUNCTIONS: frozenset[str] = frozenset(
    {"SUM", "SUMPRODUCT", "MAX", "MIN", "IF", "INT", "ROUND", "ABS", "INDEX", "MATCH", "AND", "OR", "POWER",
     "EDATE", "EOMONTH", "YEAR", "MONTH", "DAY", "DATE", "LN", "EXP", "SQRT", "NORM.S.DIST"}
)
"""Formula vocabulary (F).  LN, EXP, SQRT and NORM.S.DIST (cumulative only) are for the value benchmark block; LibreOffice
recalculates each to the Python value (tests/reporting/test_formula.py); NORM.S.DIST is written as ``_xlfn.NORM.S.DIST``."""

XL_NAMES: dict[str, str] = {"NORM.S.DIST": "_xlfn.NORM.S.DIST"}
"""Names as Excel stores them in the file, where they differ from the formula name (Excel 2010 functions)."""

SENTINEL = -999999.0
"""Cached value written into every formula cell when ``cached_values=False`` (F recalc procedure)."""


EXCEL_EPOCH = date(1899, 12, 30)


def _to_date(serial: Any) -> date:
    """Serial to date for serials from 1 March 1900 (61); earlier serials hit Excel's 1900 leap-year bug."""
    n = int(_num(serial))
    if n < 61:
        raise FormulaError(f"#NUM! (date serial {n} before 1 March 1900)")
    return EXCEL_EPOCH + timedelta(days=n)


def date_serial(d: date) -> float:
    """Excel 1900-system serial of a date."""
    if isinstance(d, datetime):
        d = d.date()
    return float((d - EXCEL_EPOCH).days)


class FormulaError(Exception):
    """Evaluation error (Excel would show #VALUE!, #DIV/0!, #REF!...)."""


# ---------------------------------------------------------------- column letters


def col_letter(col: int) -> str:
    """0-based column index -> letters (0 -> A)."""
    s = ""
    n = col + 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def a1(row: int, col: int, absolute: bool = True) -> str:
    """0-based (row, col) -> ``$C$5`` (or ``C5``)."""
    if absolute:
        return f"${col_letter(col)}${row + 1}"
    return f"{col_letter(col)}{row + 1}"


def sheet_ref(sheet: str, row: int, col: int) -> str:
    """Qualified absolute reference ``Sheet!$C$5`` (sheet names never need quotes here)."""
    return f"{sheet}!{a1(row, col)}"


def sheet_range(sheet: str, r0: int, c0: int, r1: int, c1: int) -> str:
    """Qualified absolute range ``Sheet!$C$5:$F$5``."""
    return f"{sheet}!{a1(r0, c0)}:{a1(r1, c1)}"


# ---------------------------------------------------------------- environment


class Env:
    """What an expression needs to resolve and evaluate references."""

    def resolve(self, key: str) -> tuple[str, int, int]:  # pragma: no cover - interface
        """Anchor key -> (sheet, row, col)."""
        raise NotImplementedError

    def value(self, sheet: str, row: int, col: int) -> Any:  # pragma: no cover - interface
        """Current value of a cell (None for blank)."""
        raise NotImplementedError


# ---------------------------------------------------------------- value helpers


def _num(v: Any) -> float:
    """Excel arithmetic coercion: blank -> 0, bool -> 1/0; text raises (#VALUE!)."""
    if v is None:
        return 0.0
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, (int, float)):
        return float(v)
    raise FormulaError(f"#VALUE! (text {v!r} in arithmetic)")


def _truthy(v: Any) -> bool:
    if isinstance(v, list):
        raise FormulaError("array used as a condition")
    if v is None:
        return False
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    raise FormulaError(f"#VALUE! (text {v!r} as condition)")


def _flatten(vals: Iterable[Any]) -> list[Any]:
    out: list[Any] = []
    for v in vals:
        if isinstance(v, list):
            out.extend(_flatten(v))
        else:
            out.append(v)
    return out


def _numeric_only(vals: Iterable[Any]) -> list[float]:
    """Range semantics of SUM/MAX/MIN: text, blanks and booleans inside ranges are ignored."""
    return [float(v) for v in _flatten(vals) if isinstance(v, (int, float)) and not isinstance(v, bool)]


def _cmp_key(v: Any) -> tuple[int, Any]:
    if v is None:
        return (0, 0.0)
    if isinstance(v, bool):
        return (2, v)
    if isinstance(v, (int, float)):
        return (0, float(v))
    return (1, str(v).lower())


def _compare(op: str, a: Any, b: Any) -> bool:
    if a is None and isinstance(b, str):
        a = ""
    if b is None and isinstance(a, str):
        b = ""
    ka, kb = _cmp_key(a), _cmp_key(b)
    if op == "=":
        return ka == kb
    if op == "<>":
        return ka != kb
    if ka[0] != kb[0]:
        # Excel orders numbers < text < booleans
        ka, kb = (ka[0], 0), (kb[0], 0)
    return {"<": ka < kb, ">": ka > kb, "<=": ka <= kb, ">=": ka >= kb}[op]


# ---------------------------------------------------------------- expression nodes


class Expr:
    """Base expression. Arithmetic operators build ``Bin`` nodes."""

    def xl(self, env: Env) -> str:  # pragma: no cover - interface
        raise NotImplementedError

    def ev(self, env: Env) -> Any:  # pragma: no cover - interface
        raise NotImplementedError

    def functions(self) -> set[str]:
        """Function names used (for vocabulary checks)."""
        return set()

    # arithmetic
    def __add__(self, o: Any) -> "Expr":
        return Bin("+", self, lit(o))

    def __radd__(self, o: Any) -> "Expr":
        return Bin("+", lit(o), self)

    def __sub__(self, o: Any) -> "Expr":
        return Bin("-", self, lit(o))

    def __rsub__(self, o: Any) -> "Expr":
        return Bin("-", lit(o), self)

    def __mul__(self, o: Any) -> "Expr":
        return Bin("*", self, lit(o))

    def __rmul__(self, o: Any) -> "Expr":
        return Bin("*", lit(o), self)

    def __truediv__(self, o: Any) -> "Expr":
        return Bin("/", self, lit(o))

    def __rtruediv__(self, o: Any) -> "Expr":
        return Bin("/", lit(o), self)

    def __neg__(self) -> "Expr":
        return Neg(self)

    # comparisons (named, so == keeps identity semantics)
    def eq(self, o: Any) -> "Expr":
        return Bin("=", self, lit(o))

    def ne(self, o: Any) -> "Expr":
        return Bin("<>", self, lit(o))

    def lt(self, o: Any) -> "Expr":
        return Bin("<", self, lit(o))

    def le(self, o: Any) -> "Expr":
        return Bin("<=", self, lit(o))

    def gt(self, o: Any) -> "Expr":
        return Bin(">", self, lit(o))

    def ge(self, o: Any) -> "Expr":
        return Bin(">=", self, lit(o))


def lit(v: Any) -> Expr:
    """Wrap a Python constant (or pass an ``Expr`` through)."""
    if isinstance(v, Expr):
        return v
    if isinstance(v, bool):
        return Bool(v)
    if isinstance(v, (int, float)):
        return Num(float(v))
    if isinstance(v, str):
        return Str(v)
    raise TypeError(f"cannot use {v!r} in a formula")


class Num(Expr):
    def __init__(self, v: float) -> None:
        if not math.isfinite(v):
            raise ValueError("non-finite literal")
        self.v = float(v)

    def xl(self, env: Env) -> str:
        v = self.v
        if v == int(v) and abs(v) < 1e15:
            s = str(int(v))
        else:
            s = repr(v)
        return f"({s})" if v < 0 else s

    def ev(self, env: Env) -> Any:
        return self.v


class Str(Expr):
    def __init__(self, s: str) -> None:
        self.s = s

    def xl(self, env: Env) -> str:
        return '"' + self.s.replace('"', '""') + '"'

    def ev(self, env: Env) -> Any:
        return self.s


class Bool(Expr):
    def __init__(self, b: bool) -> None:
        self.b = b

    def xl(self, env: Env) -> str:
        return "TRUE" if self.b else "FALSE"

    def ev(self, env: Env) -> Any:
        return self.b


class Ref(Expr):
    """Single cell. ``key`` is an anchor; ``dc``/``dr`` offset columns/rows from it."""

    def __init__(self, key: str, dc: int = 0, dr: int = 0) -> None:
        self.key, self.dc, self.dr = key, dc, dr

    def loc(self, env: Env) -> tuple[str, int, int]:
        sheet, r, c = env.resolve(self.key)
        return sheet, r + self.dr, c + self.dc

    def xl(self, env: Env) -> str:
        return sheet_ref(*self.loc(env))

    def ev(self, env: Env) -> Any:
        return env.value(*self.loc(env))


class Rng(Expr):
    """Rectangular range between two anchored cells (inclusive). Evaluates to a flat list."""

    def __init__(self, start: Ref, end: Ref) -> None:
        self.start, self.end = start, end

    def bounds(self, env: Env) -> tuple[str, int, int, int, int]:
        s0, r0, c0 = self.start.loc(env)
        s1, r1, c1 = self.end.loc(env)
        if s0 != s1:
            raise FormulaError("range spans sheets")
        return s0, min(r0, r1), min(c0, c1), max(r0, r1), max(c0, c1)

    def xl(self, env: Env) -> str:
        return sheet_range(*self.bounds(env))

    def ev(self, env: Env) -> Any:
        s, r0, c0, r1, c1 = self.bounds(env)
        return [env.value(s, r, c) for r in range(r0, r1 + 1) for c in range(c0, c1 + 1)]


def _elementwise(op: Callable[[Any, Any], Any], a: Any, b: Any) -> Any:
    if isinstance(a, list) or isinstance(b, list):
        la = a if isinstance(a, list) else None
        lb = b if isinstance(b, list) else None
        n = len(la) if la is not None else len(lb)  # type: ignore[arg-type]
        if la is not None and lb is not None and len(la) != len(lb):
            raise FormulaError("array size mismatch")
        return [op(la[i] if la is not None else a, lb[i] if lb is not None else b) for i in range(n)]
    return op(a, b)


def _arith(op: str) -> Callable[[Any, Any], Any]:
    def f(x: Any, y: Any) -> Any:
        x, y = _num(x), _num(y)
        if op == "+":
            return x + y
        if op == "-":
            return x - y
        if op == "*":
            return x * y
        if op == "/":
            if y == 0:
                raise FormulaError("#DIV/0!")
            return x / y
        if op == "^":
            return _power(x, y)
        raise AssertionError(op)

    return f


def _power(x: float, y: float) -> float:
    if x == 0 and y < 0:
        raise FormulaError("#DIV/0!")
    try:
        r = x**y
    except (OverflowError, ZeroDivisionError) as e:  # pragma: no cover
        raise FormulaError("#NUM!") from e
    if isinstance(r, complex):
        raise FormulaError("#NUM!")
    return float(r)


class Bin(Expr):
    def __init__(self, op: str, a: Expr, b: Expr) -> None:
        self.op, self.a, self.b = op, a, b

    def functions(self) -> set[str]:
        return self.a.functions() | self.b.functions()

    def xl(self, env: Env) -> str:
        return f"({self.a.xl(env)}{self.op}{self.b.xl(env)})"

    def ev(self, env: Env) -> Any:
        a, b = self.a.ev(env), self.b.ev(env)
        if self.op in ("=", "<>", "<", ">", "<=", ">="):
            return _elementwise(lambda x, y: _compare(self.op, x, y), a, b)
        return _elementwise(_arith(self.op), a, b)


class Neg(Expr):
    def __init__(self, a: Expr) -> None:
        self.a = a

    def functions(self) -> set[str]:
        return self.a.functions()

    def xl(self, env: Env) -> str:
        return f"(-{self.a.xl(env)})"

    def ev(self, env: Env) -> Any:
        v = self.a.ev(env)
        if isinstance(v, list):
            return [-_num(x) for x in v]
        return -_num(v)


class Fn(Expr):
    def __init__(self, name: str, *args: Any) -> None:
        if name not in ALLOWED_FUNCTIONS:
            raise ValueError(f"function {name} not in the allowed vocabulary (F)")
        self.name = name
        self.args = [lit(a) for a in args]

    def functions(self) -> set[str]:
        out = {self.name}
        for a in self.args:
            out |= a.functions()
        return out

    def xl(self, env: Env) -> str:
        return f"{XL_NAMES.get(self.name, self.name)}({','.join(a.xl(env) for a in self.args)})"

    def ev(self, env: Env) -> Any:  # noqa: C901 - one dispatch table
        n = self.name
        if n == "IF":
            cond = _truthy(self.args[0].ev(env))
            if cond:
                return self.args[1].ev(env)
            return self.args[2].ev(env) if len(self.args) > 2 else False
        vals = [a.ev(env) for a in self.args]
        if n == "SUM":
            out = 0.0
            for a, v in zip(self.args, vals):
                if isinstance(v, list):
                    out += sum(_numeric_only(v))
                else:
                    out += _num(v)
            return out
        if n == "SUMPRODUCT":
            arrays = [v if isinstance(v, list) else [v] for v in vals]
            size = len(arrays[0])
            if any(len(x) != size for x in arrays):
                raise FormulaError("SUMPRODUCT size mismatch")
            total = 0.0
            for i in range(size):
                p = 1.0
                for arr in arrays:
                    x = arr[i]
                    p *= float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else 0.0
                total += p
            return total
        if n in ("MAX", "MIN"):
            nums: list[float] = []
            for v in vals:
                if isinstance(v, list):
                    nums.extend(_numeric_only(v))
                else:
                    nums.append(_num(v))
            if not nums:
                return 0.0
            return max(nums) if n == "MAX" else min(nums)
        if n == "INT":
            return float(math.floor(_num(vals[0])))
        if n == "ROUND":
            return excel_round(_num(vals[0]), int(_num(vals[1])))
        if n == "ABS":
            v = vals[0]
            if isinstance(v, list):
                return [abs(_num(x)) for x in v]
            return abs(_num(v))
        if n == "POWER":
            return _elementwise(_arith("^"), vals[0], vals[1])
        if n == "LN":
            x = _num(vals[0])
            if x <= 0:
                raise FormulaError("#NUM! (LN of a non-positive number)")
            return math.log(x)
        if n == "EXP":
            try:
                return math.exp(_num(vals[0]))
            except OverflowError:
                raise FormulaError("#NUM! (EXP overflow)") from None
        if n == "SQRT":
            x = _num(vals[0])
            if x < 0:
                raise FormulaError("#NUM! (SQRT of a negative number)")
            return math.sqrt(x)
        if n == "NORM.S.DIST":  # cumulative only: the benchmark percentile (plan 4.2)
            if not _truthy(vals[1]):
                raise FormulaError("#NUM! (NORM.S.DIST density is not used)")
            return statistics.NormalDist().cdf(_num(vals[0]))
        if n == "INDEX":
            arr = vals[0] if isinstance(vals[0], list) else [vals[0]]
            i = int(_num(vals[1]))
            if len(vals) > 2:  # 2-D: only used on single rows/cols here
                j = int(_num(vals[2]))
                i = max(i, j) if min(i, j) == 1 else i
            if not 1 <= i <= len(arr):
                raise FormulaError("#REF! (INDEX out of range)")
            return arr[i - 1]
        if n == "MATCH":
            arr = vals[1] if isinstance(vals[1], list) else [vals[1]]
            for i, x in enumerate(arr, start=1):
                if _compare("=", x, vals[0]):
                    return float(i)
            raise FormulaError("#N/A (MATCH)")
        if n in ("AND", "OR"):
            flags: list[bool] = []
            for v in vals:
                if isinstance(v, list):
                    flags.extend(bool(x) for x in v if isinstance(x, (bool, int, float)) and x is not None)
                else:
                    flags.append(_truthy(v))
            return all(flags) if n == "AND" else any(flags)
        if n == "EDATE":  # same day n months later, clamped to the month end (periods.add_months)
            return date_serial(add_months(_to_date(vals[0]), int(_num(vals[1]))))
        if n == "EOMONTH":
            d = add_months(_to_date(vals[0]).replace(day=1), int(_num(vals[1])))
            return date_serial(d.replace(day=calendar.monthrange(d.year, d.month)[1]))
        if n == "YEAR":
            return float(_to_date(vals[0]).year)
        if n == "MONTH":
            return float(_to_date(vals[0]).month)
        if n == "DAY":
            return float(_to_date(vals[0]).day)
        if n == "DATE":  # Excel DATE: month and day overflow carry into the next year / month
            y, mo, dd = int(_num(vals[0])), int(_num(vals[1])), int(_num(vals[2]))
            base = date(y + (mo - 1) // 12, (mo - 1) % 12 + 1, 1)
            return date_serial(base + timedelta(days=dd - 1))
        raise AssertionError(n)  # pragma: no cover


# ---------------------------------------------------------------- constructors


def SUM(*a: Any) -> Expr:
    return Fn("SUM", *a)


def SUMPRODUCT(*a: Any) -> Expr:
    return Fn("SUMPRODUCT", *a)


def MAX(*a: Any) -> Expr:
    return Fn("MAX", *a)


def MIN(*a: Any) -> Expr:
    return Fn("MIN", *a)


def IF(c: Any, a: Any, b: Any) -> Expr:
    return Fn("IF", c, a, b)


def LN(a: Any) -> Expr:
    return Fn("LN", a)


def EXP(a: Any) -> Expr:
    return Fn("EXP", a)


def SQRT(a: Any) -> Expr:
    return Fn("SQRT", a)


def NORM_S_DIST(z: Any, cumulative: Any = True) -> Expr:
    """``NORM.S.DIST(z, TRUE)``: the standard normal cumulative distribution (written as ``_xlfn.NORM.S.DIST``)."""
    return Fn("NORM.S.DIST", z, cumulative)


def INT(a: Any) -> Expr:
    return Fn("INT", a)


def ROUND(a: Any, d: Any) -> Expr:
    return Fn("ROUND", a, d)


def ABS(a: Any) -> Expr:
    return Fn("ABS", a)


def POWER(a: Any, b: Any) -> Expr:
    return Fn("POWER", a, b)


def INDEX(rng: Any, i: Any) -> Expr:
    return Fn("INDEX", rng, i)


def MATCH(x: Any, rng: Any) -> Expr:
    return Fn("MATCH", x, rng, 0)


def AND(*a: Any) -> Expr:
    return Fn("AND", *a)


def OR(*a: Any) -> Expr:
    return Fn("OR", *a)


def EDATE(d: Any, n: Any) -> Expr:
    return Fn("EDATE", d, n)


def EOMONTH(d: Any, n: Any) -> Expr:
    return Fn("EOMONTH", d, n)


def YEAR(d: Any) -> Expr:
    return Fn("YEAR", d)


def MONTH(d: Any) -> Expr:
    return Fn("MONTH", d)


def DAY(d: Any) -> Expr:
    return Fn("DAY", d)


def DATE(y: Any, m: Any, d: Any) -> Expr:
    return Fn("DATE", y, m, d)


def months_between_expr(a: Any, b: Any) -> Expr:
    """``periods.months_between(a, b)`` for b >= a: whole months by EDATE, then days / the next month-long span."""
    a, b = lit(a), lit(b)
    n0 = (YEAR(b) - YEAR(a)) * 12 + MONTH(b) - MONTH(a)
    n = n0 - IF(EDATE(a, n0).gt(b), 1, 0)
    return n + (b - EDATE(a, n)) / (EDATE(a, n + 1) - EDATE(a, n))


def CEIL(a: Any) -> Expr:
    """``ceil(a)`` written with the allowed vocabulary: ``-INT(-a)``."""
    return -INT(-lit(a))


def overlap(a: Any, b: Any, t: Any, m: Any) -> Expr:
    """B.1 ``overlap(a, b, t) = MAX(0, MIN(b, t*m) - MAX(a, (t-1)*m))`` (F Rollover tab)."""
    t, m = lit(t), lit(m)
    return MAX(0, MIN(b, t * m) - MAX(a, (t - 1) * m))


def total(exprs: Sequence[Expr]) -> Expr:
    """Sum of expressions as a chain of ``+`` (0 when empty)."""
    if not exprs:
        return Num(0.0)
    out = exprs[0]
    for e in exprs[1:]:
        out = out + e
    return out


__all__ = [
    "ABS",
    "ALLOWED_FUNCTIONS",
    "AND",
    "Bin",
    "Bool",
    "CEIL",
    "EDATE",
    "EOMONTH",
    "EXCEL_EPOCH",
    "MONTH",
    "YEAR",
    "DAY",
    "DATE",
    "months_between_expr",
    "Env",
    "date_serial",
    "Expr",
    "Fn",
    "FormulaError",
    "IF",
    "INDEX",
    "INT",
    "MATCH",
    "MAX",
    "MIN",
    "Neg",
    "Num",
    "OR",
    "POWER",
    "ROUND",
    "Ref",
    "Rng",
    "SENTINEL",
    "SUM",
    "SUMPRODUCT",
    "Str",
    "a1",
    "col_letter",
    "excel_round",
    "lit",
    "overlap",
    "sheet_range",
    "sheet_ref",
    "total",
]
