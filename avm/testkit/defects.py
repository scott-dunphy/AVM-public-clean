"""Defect library.  Each kind = (apply, verify), registered in ``KINDS``.

``apply(ctx, params)`` mutates ``ctx.doc`` and returns ``Defect`` records
(empty list = precondition not met; the generator logs it as skipped).
Cells and rows a defect touches are tagged with its id (``RR-003``) or with
``id#role`` for supporting evidence.

``verify(entry, grid)`` re-reads the written file (``grid``, from
``files.read_grid``) and returns problems; ``[]`` = the defect is present.
It uses only the file and the manifest entry, never the truth.

Expected outcomes reference the rule codes of plan section D.  A defect whose
rule cannot provably trip (e.g. a missing suite under the 2% area threshold)
is not injected.

To add a kind: write ``_apply_x`` and ``_verify_x`` and register them with
``register(Kind(...))`` at the bottom; then list it in a level in
``rules/levels.yaml``.
"""

from __future__ import annotations

import random
import string
import statistics
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from avm.testkit.doc import Cell, Document, Merge, Row, Sheet
from avm.testkit.files import DIGITS, Grid, number_after, same_value, squash
from avm.testkit.render import mdy, money
from avm.testkit.spec import UNIT_TYPES_KERNEL, Spec

SQM_PER_SF = 10.7639
EXCEL_EPOCH = date(1899, 12, 30)
DEDUCTION_LINE_CODES = ("vacancy_loss", "credit_loss", "concessions")
DOC_PREFIX = {"rent_roll": "RR", "operations": "OP", "osar": "OS", "appraisal": "AP"}

TOL_RENT = {"rel": 0.005}
TOL_AREA = {"rel": 0.005}
TOL_AMOUNT = {"rel": 0.001}
TOL_OCC = {"abs": 0.005}
TOL_VALUE = {"rel": 0.005}
TOL_EXACT = {"abs": 0}


def RECOVERED() -> dict[str, Any]:
    return {"outcome": "recovered"}


def FLAG(code: str, severity: str) -> dict[str, Any]:
    return {"outcome": "flag", "rule_code": code, "severity": severity}


# ---------------------------------------------------------------- records and context


@dataclass
class Defect:
    id: str
    kind: str
    doc_type: str
    description: str
    expected: dict[str, Any]
    target: dict[str, Any]
    tolerance: dict[str, Any]
    truth: Any
    acceptable_flags: list[str] = field(default_factory=list)
    params: dict[str, Any] = field(default_factory=dict)


@dataclass
class Ctx:
    spec: Spec
    truth: dict[str, Any]
    doc: Document
    rng: random.Random
    vocab: dict[str, Any]
    claimed: list[str]  # suite ids already used by a value defect (shared across docs)
    new_id: Callable[[], str]
    altered: list[str] = field(default_factory=list)  # suites whose rent, area or row count changed

    @property
    def sheet(self) -> Sheet:
        return self.doc.sheet

    def pick_unclaimed(self, rows: list[Row]) -> list[Row]:
        """Candidate rows not yet claimed, in seeded random order."""
        cand = [r for r in rows if r.key not in self.claimed]
        self.rng.shuffle(cand)
        return cand

    def claim(self, suite_id: str) -> None:
        if suite_id not in self.claimed:
            self.claimed.append(suite_id)

    def alter(self, suite_id: str) -> None:
        """Claim a suite whose rent, area or row count the defect changes (excluded from aggregate targets)."""
        self.claim(suite_id)
        if suite_id not in self.altered:
            self.altered.append(suite_id)


@dataclass(frozen=True)
class Kind:
    name: str
    doc_types: tuple[str, ...]
    stage: int  # application order: lower first
    apply: Callable[[Ctx, dict[str, Any]], list[Defect]]
    verify: Callable[[dict[str, Any], Grid], list[str]]
    summary: str
    formats: tuple[str, ...] = ("csv", "xlsx", "pdf")


KINDS: dict[str, Kind] = {}


def register(kind: Kind) -> Kind:
    KINDS[kind.name] = kind
    return kind


# ---------------------------------------------------------------- helpers


def _first_number(s: str) -> str | None:
    """The leftmost number written as ``-1,234.50`` / ``1234`` / ``1.`` / ``-.5`` (an optional ``-``, then digits
    and commas with at most one point, or a point then digits); ASCII digits only."""
    n = len(s)
    for i in range(n):
        j = i + 1 if s[i] == "-" else i
        if j < n and s[j] in DIGITS:  # digits and commas, an optional point, digits
            j += 1
            while j < n and (s[j] in DIGITS or s[j] == ","):
                j += 1
            if j < n and s[j] == ".":
                j += 1
                while j < n and s[j] in DIGITS:
                    j += 1
            return s[i:j]
        if j + 1 < n and s[j] == "." and s[j + 1] in DIGITS:  # a point then digits
            j += 2
            while j < n and s[j] in DIGITS:
                j += 1
            return s[i:j]
    return None


def parse_number(v: Any) -> float | None:
    """Lenient number parse: 1234, "$1,234.50", "(1,234)", "1,114.84 sq m", "85.0%"."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    if not s:
        return None
    neg = s.startswith("(") and s.endswith(")")
    found = _first_number(s.replace("$", ""))
    if found is None:
        return None
    try:
        x = float(found.replace(",", ""))
    except ValueError:
        return None
    return -x if neg else x


def _all_digits(text: str) -> bool:
    return bool(text) and all(c in DIGITS for c in text)


def _is_row_locator(loc: str) -> bool:
    """Ends in ``<digits>:<digits>`` (``Rent Roll!12:12``, ``7:7``): a whole-row locator."""
    head, sep, tail = loc.rpartition(":")
    return bool(sep) and _all_digits(tail) and bool(head) and head[-1] in DIGITS


def _is_sqm_text(raw: str) -> bool:
    """``1,114.84 sq m``: digits and commas, a point, two digits, then `` sq m``."""
    if not raw.endswith(" sq m"):
        return False
    whole, dot, frac = raw[: -len(" sq m")].rpartition(".")
    return (bool(dot) and bool(whole) and all(c in DIGITS or c == "," for c in whole)
            and len(frac) == 2 and _all_digits(frac))


def _parens_end(s: str, i: int) -> int:
    """End index of a parenthesised amount ``($1,234.50)`` / ``(1,200)`` starting at ``s[i]``, or -1."""
    n = len(s)
    if i >= n or s[i] != "(":
        return -1
    j = i + 1
    if j < n and s[j] == "$":
        j += 1
    k = j
    while k < n and (s[k] in DIGITS or s[k] == ","):
        k += 1
    if k == j:
        return -1
    if k + 1 < n and s[k] == "." and s[k + 1] in DIGITS:
        k += 2
        while k < n and s[k] in DIGITS:
            k += 1
    return k + 1 if k < n and s[k] == ")" else -1


_CELL_EDGE = "|,"


def _has_cell_token(text: str, token: str) -> bool:
    """``token`` stands alone somewhere in ``text``: at a line or text edge, or between whitespace, ``|`` or ``,``."""
    at = text.find(token)
    while at >= 0 and token:
        end = at + len(token)
        before = at == 0 or text[at - 1].isspace() or text[at - 1] in _CELL_EDGE
        after = end == len(text) or text[end].isspace() or text[end] in _CELL_EDGE
        if before and after:
            return True
        at = text.find(token, at + 1)
    return False


def _suite(ctx: Ctx, key: str | None) -> dict[str, Any]:
    return ctx.truth["suites"].get(key or "", {})


def _occupied_rows(ctx: Ctx) -> list[Row]:
    return [r for r in ctx.sheet.data_rows() if not _suite(ctx, r.key).get("vacant", True)]


def _spec_suite(ctx: Ctx, key: str | None):
    return next((s for s in ctx.spec.rent_roll if s.suite_id == key), None)


def _rent_col(sheet: Sheet) -> int | None:
    c = sheet.col("rent")
    return c if c is not None else sheet.col("rent_psf")


def _row_basis(ctx: Ctx, row: Row) -> str | None:
    if ctx.doc.meta.get("rent_basis"):
        return ctx.doc.meta["rent_basis"]
    c = ctx.sheet.col("rent_basis")
    return None if c is None else row.cells[c].value


def _annual(value: float, basis: str, area: float, occupied_units: int) -> float:
    return value * {"psf_year": area, "psf_month": 12 * area, "total_year": 1.0, "total_month": 12.0,
                    "unit_month": 12.0 * occupied_units}[basis]  # fmt: skip


def _row_psf(ctx: Ctx, row: Row, value: float | None = None) -> float | None:
    rc, ac = _rent_col(ctx.sheet), ctx.sheet.col("area_sf")
    if rc is None or ac is None:
        return None
    v = parse_number(row.cells[rc].value) if value is None else value
    area = _suite(ctx, row.key).get("area_sf")
    basis = _row_basis(ctx, row)
    if v is None or not area or basis not in ("psf_year", "psf_month", "total_year", "total_month", "unit_month"):
        return None
    s = _spec_suite(ctx, row.key)
    occ_units = (s.occupied_units if s and s.occupied_units is not None else 1)
    return _annual(v, basis, area, occ_units) / area


def _latest_q(ctx: Ctx) -> str:
    return ctx.doc.meta["latest_quarter"]


def _ops_cell(sheet: Sheet, code: str, pkey: str) -> Cell | None:
    c = sheet.col(f"p:{pkey}")
    row = next((r for r in sheet.rows if r.key == code and r.kind in ("data", "subtotal")), None)
    if c is None or row is None:
        return None
    return row.cells[c]


def _ops_target(ctx: Ctx, pkey: str, code: str) -> tuple[dict[str, Any], Any]:
    return {"key": f"ops:{pkey}:{code}"}, ctx.truth["periods"][pkey].get(code)


def _set(cell: Cell, value: Any, tag: str | None = None) -> None:
    """Change a cell's value in place, keeping tags from earlier defects."""
    cell.value = value
    if tag and tag not in cell.tags:
        cell.tags.append(tag)


def _t12_target(ctx: Ctx, code: str) -> tuple[dict[str, Any], Any]:
    """Target a trailing-twelve-month value: observable from the engine's base period and opex lines."""
    t = ctx.truth["t12"]
    return {"key": f"ops:{t['key']}:{code}"}, t["values"].get(code)


def _stmt_cols(ctx: Ctx) -> tuple[list[int], int | None] | None:
    """Amount columns and the evidence-tagged column of a wide statement sheet (period columns or OSAR
    actual/normalized).  None for the long-format operations CSV, which has no period columns."""
    if ctx.doc.doc_type == "operations" and "latest_quarter" not in ctx.doc.meta:
        return None
    sh = ctx.sheet
    pcols = [i for i, c in enumerate(sh.columns) if c and (c.startswith("p:") or c in ("actual", "normalized"))]
    tag_col = sh.col(f"p:{_latest_q(ctx)}") if ctx.doc.doc_type == "operations" else sh.col("normalized")
    return pcols, tag_col


def _stmt_target(ctx: Ctx, ops_code: str, osar_code: str) -> tuple[dict[str, Any], Any]:
    """Target for a statement defect: the T-12 line for operations, the normalized OSAR line otherwise."""
    if ctx.doc.doc_type == "operations":
        return _t12_target(ctx, ops_code)
    return {"key": f"osar.normalized:{osar_code}"}, ctx.truth["osar"]["normalized"][osar_code]


def _fmt_money_text(v: float) -> str:
    return f"${v:,.0f}" if float(v).is_integer() else f"${v:,.2f}"


def _insert_after(sheet: Sheet, anchor: Row, new: Row) -> None:
    sheet.rows.insert(sheet.index_of(anchor) + 1, new)


def _mid_data_row(ctx: Ctx) -> Row | None:
    data = [r for r in ctx.sheet.rows if r.kind in ("data",)]
    if len(data) < 3:
        return None
    return data[ctx.rng.randrange(1, len(data) - 1)]


# ---------------------------------------------------------------- generic verification


def _evidence_problems(entry: dict[str, Any], grid: Grid) -> list[str]:
    out = []
    for ev in entry.get("evidence", []):
        loc, raw = ev["locator"], ev["raw"]
        if loc.startswith("page "):
            n = int(loc.split()[1])
            if n > len(grid.pages) or squash(str(raw)) not in squash(grid.pages[n - 1]):
                out.append(f"{loc}: text {raw!r} not found")
        elif raw == "merged":
            sheet, rng_ = loc.rsplit("!", 1)
            if rng_ not in grid.merges.get(sheet, []):
                out.append(f"{loc}: merged range not present")
        elif _is_row_locator(loc):
            got = grid.row(loc)
            want = [x for x in raw]
            if len(got) != len(want) or not all(same_value(g, w) for g, w in zip(got, want)):
                out.append(f"{loc}: row is {got!r}, expected {want!r}")
        else:
            got = grid.cell(loc)
            if not same_value(got, raw):
                out.append(f"{loc}: cell is {got!r}, expected {raw!r}")
    return out


def _main_ev(entry: dict[str, Any]) -> list[dict[str, Any]]:
    return [e for e in entry.get("evidence", []) if not e.get("role")]


def _role_ev(entry: dict[str, Any], role: str) -> list[dict[str, Any]]:
    return [e for e in entry.get("evidence", []) if e.get("role") == role]


def verify_entry(entry: dict[str, Any], grid: Grid) -> list[str]:
    """All evidence matches the file, then the kind-specific check."""
    kind = KINDS[entry["kind"]]
    problems = _evidence_problems(entry, grid)
    if not problems:
        problems += kind.verify(entry, grid)
    return problems


# ================================================================= rent roll kinds


def _apply_rent_header_basis(ctx: Ctx, p: dict[str, Any]) -> list[Defect]:
    sh = ctx.sheet
    rc, bc = sh.col("rent_psf"), sh.col("rent_basis")
    if rc is None or bc is None or ctx.doc.meta.get("rent_basis"):
        return []
    unit_kernel = ctx.spec.property.property_type in UNIT_TYPES_KERNEL
    bases = p.get("bases") or (["total_month"] if unit_kernel else ["total_year", "psf_year"])
    basis = ctx.rng.choice(bases)
    header = ctx.rng.choice(ctx.vocab["rent_headers"][basis])
    did = ctx.new_id()
    for r in sh.data_rows():
        s = _suite(ctx, r.key)
        if s.get("vacant") or not s.get("annual_rent"):
            r.cells[rc].value = None
            continue
        annual = s["annual_rent"]
        r.cells[rc].value = round({"total_year": annual, "psf_year": annual / s["area_sf"],
                                   "total_month": annual / 12.0}[basis], 2)  # fmt: skip
    _set(sh.header().cells[rc], header, did)
    sh.columns[rc] = "rent"
    sh.remove_column(bc)
    ctx.doc.meta["rent_basis"] = basis
    return [Defect(did, "rent_header_basis", "rent_roll",
                   "Rent shown in one column whose header names the basis (no rent_basis column).",
                   RECOVERED(), {"key": "rent_roll.total_annual_rent"}, TOL_RENT, None,
                   acceptable_flags=["V-IN-02", "V-IN-03"], params={"header": header, "basis": basis})]  # fmt: skip


def _verify_header_text(entry: dict[str, Any], grid: Grid) -> list[str]:
    ev = _main_ev(entry)
    if not ev:
        return ["no evidence recorded"]
    want = entry["params"].get("header") or entry["params"].get("alias")
    return [] if all(e["raw"] == want for e in ev) else [f"header is not {want!r}"]


register(Kind("rent_header_basis", ("rent_roll",), 10, _apply_rent_header_basis, _verify_header_text,
              "Rent column re-expressed in the basis its header names (Annual Rent, Rent/SF, Monthly Rent)."))  # fmt: skip


def _outlier_apply(ctx: Ctx, p: dict[str, Any], kind: str) -> list[Defect]:
    sh = ctx.sheet
    rc = _rent_col(sh)
    if rc is None:
        return []
    annual_bases = ("psf_year", "total_year")
    monthly_bases = ("psf_month", "total_month", "unit_month")
    want = annual_bases if kind == "monthly_as_annual" else monthly_bases
    factor = 1 / 12 if kind == "monthly_as_annual" else 12.0
    occ = _occupied_rows(ctx)
    for row in ctx.pick_unclaimed(occ):
        if _row_basis(ctx, row) not in want:
            continue
        ut = _suite(ctx, row.key).get("unit_type")
        peers = [r for r in occ if _suite(ctx, r.key).get("unit_type") == ut]
        if len(peers) < 3:
            continue
        old = parse_number(row.cells[rc].value)
        if not old:
            continue
        new = round(old * factor, 2)
        psfs = [(_row_psf(ctx, r, new if r is row else None)) for r in peers]
        if any(x is None for x in psfs):
            continue
        med = statistics.median(psfs)  # type: ignore[arg-type]
        mine = _row_psf(ctx, row, new)
        ratio = mine / med if med else 0
        if (kind == "monthly_as_annual" and ratio >= 0.2) or (kind == "annual_as_monthly" and ratio <= 5):
            continue  # would not provably trip V-IN-10 (thresholds 0.25x / 4x, kept with margin)
        did = ctx.new_id()
        _set(row.cells[rc], new, did)
        ctx.alter(row.key)
        if kind == "monthly_as_annual":
            desc = "One suite's rent is a monthly figure in a column/basis that says annual."
        else:
            desc = "One suite's rent is an annual figure in a column/basis that says monthly."
        return [Defect(did, kind, "rent_roll", desc, FLAG("V-IN-10", "warn"),
                       {"key": f"suite:{row.key}.annual_rent"}, TOL_RENT, _suite(ctx, row.key)["annual_rent"],
                       params={"suite_id": row.key, "shown_value": new, "stated_basis": _row_basis(ctx, row),
                               "unit_type": ut})]  # fmt: skip
    return []


def _verify_outlier(entry: dict[str, Any], grid: Grid) -> list[str]:
    ev = _main_ev(entry)
    if not ev:
        return ["no evidence recorded"]
    v = parse_number(ev[0]["raw"])
    shown = entry["params"]["shown_value"]
    return [] if v is not None and abs(v - shown) <= 0.005 else [f"rent cell {v!r} is not the shifted value"]


register(Kind("monthly_as_annual", ("rent_roll",), 20, lambda c, p: _outlier_apply(c, p, "monthly_as_annual"),
              _verify_outlier, "One suite's monthly rent under an annual header/basis (expects V-IN-10)."))  # fmt: skip
register(Kind("annual_as_monthly", ("rent_roll",), 20, lambda c, p: _outlier_apply(c, p, "annual_as_monthly"),
              _verify_outlier, "One suite's annual rent under a monthly header/basis (expects V-IN-10)."))  # fmt: skip


def _apply_area_sqm(ctx: Ctx, p: dict[str, Any]) -> list[Defect]:
    ac = ctx.sheet.col("area_sf")
    if ac is None:
        return []
    for row in ctx.pick_unclaimed(_occupied_rows(ctx)):
        sf = _suite(ctx, row.key)["area_sf"]
        did = ctx.new_id()
        _set(row.cells[ac], f"{sf / SQM_PER_SF:,.2f} sq m", did)
        ctx.alter(row.key)
        return [Defect(did, "area_sqm", "rent_roll", "One suite's area is given in square metres (labelled 'sq m').",
                       RECOVERED(), {"key": f"suite:{row.key}.area_sf"}, TOL_AREA, sf,
                       acceptable_flags=["V-IN-07"], params={"suite_id": row.key})]  # fmt: skip
    return []


def _verify_area_sqm(entry: dict[str, Any], grid: Grid) -> list[str]:
    ev = _main_ev(entry)
    ok = ev and isinstance(ev[0]["raw"], str) and _is_sqm_text(ev[0]["raw"])
    return [] if ok else ["area cell is not a square-metre text value"]


register(Kind("area_sqm", ("rent_roll",), 20, _apply_area_sqm, _verify_area_sqm,
              "One row's area in square metres."))  # fmt: skip


def _apply_vacant_labels(ctx: Ctx, p: dict[str, Any]) -> list[Defect]:
    tc = ctx.sheet.col("tenant_name")
    labels = p.get("labels") or ctx.vocab["vacant_labels"]
    out = []
    if tc is None:
        return out
    for row in ctx.sheet.data_rows():
        if not _suite(ctx, row.key).get("vacant") or row.key in ctx.claimed:
            continue
        label = ctx.rng.choice(labels)
        did = ctx.new_id()
        _set(row.cells[tc], label, did)
        ctx.claim(row.key)
        out.append(Defect(did, "vacant_labels", "rent_roll",
                          "Vacant suite labelled with a word other than VACANT.", RECOVERED(),
                          {"key": f"suite:{row.key}.vacant"}, TOL_EXACT, True,
                          params={"suite_id": row.key, "label": label}))  # fmt: skip
    return out


def _verify_vacant_label(entry: dict[str, Any], grid: Grid) -> list[str]:
    ev = _main_ev(entry)
    raw = ev[0]["raw"] if ev else None
    ok = isinstance(raw, str) and raw.strip().upper() != "VACANT" and raw == entry["params"]["label"]
    return [] if ok else [f"tenant cell {raw!r} is not a non-VACANT vacancy label"]


register(Kind("vacant_labels", ("rent_roll",), 16, _apply_vacant_labels, _verify_vacant_label,
              "Vacant suites labelled Available / Model Unit / ..."))  # fmt: skip


def _variants(name: str) -> list[str]:
    out = [name.upper()]
    k = len(name)
    while k > 0 and name[k - 1] in DIGITS:
        k -= 1
    if k < len(name):  # trailing number: "Test Tenant 017" -> "Test Tenant #17"
        out.append(name[:k] + "#" + str(int(name[k:])))
    out += [name + " - Annex", name.replace("Tenant", "Tnt") if "Tenant" in name else name + " Co"]
    return [v for v in out if v != name]


def _apply_tenant_variants(ctx: Ctx, p: dict[str, Any]) -> list[Defect]:
    tc = ctx.sheet.col("tenant_name")
    if tc is None:
        return []
    groups: dict[str, list[Row]] = {}
    for r in _occupied_rows(ctx):
        groups.setdefault(_suite(ctx, r.key)["tenant_name"], []).append(r)
    names = sorted(n for n, rows in groups.items() if len(rows) >= 2 and not any(r.key in ctx.claimed for r in rows))
    if not names:
        return []
    name = ctx.rng.choice(names)
    rows = groups[name]
    did = ctx.new_id()
    variants = _variants(name)
    ctx.rng.shuffle(variants)
    for i, r in enumerate(rows[1:]):
        _set(r.cells[tc], variants[i % len(variants)], did)
    for r in rows:
        ctx.claim(r.key)
    area = sum(_suite(ctx, r.key)["area_sf"] for r in rows)
    return [Defect(did, "tenant_variants", "rent_roll",
                   "One tenant's name is spelled differently on its other suites.", RECOVERED(),
                   {"key": f"tenant_area:{name}"}, TOL_AREA, area,
                   params={"tenant_name": name, "suite_ids": [r.key for r in rows]})]  # fmt: skip


def _verify_tenant_variants(entry: dict[str, Any], grid: Grid) -> list[str]:
    name = entry["params"]["tenant_name"]
    ev = _main_ev(entry)
    if not ev:
        return ["no evidence recorded"]
    if any(e["raw"] == name for e in ev):
        return ["a variant cell still holds the canonical name"]
    if name not in grid.all_text():
        return ["canonical spelling no longer present on any suite"]
    return []


register(Kind("tenant_variants", ("rent_roll",), 15, _apply_tenant_variants, _verify_tenant_variants,
              "Same tenant, different spellings across its suites."))  # fmt: skip


def _apply_mixed_dates(ctx: Ctx, p: dict[str, Any]) -> list[Defect]:
    ec, sc = ctx.sheet.col("lease_exp"), ctx.sheet.col("lease_start")
    if ec is None:
        return []
    out = []
    for fmt in p.get("formats") or ["mdy_text", "excel_serial", "mon_yy"]:
        for row in ctx.pick_unclaimed(_occupied_rows(ctx)):
            exp = row.cells[ec].value
            if not isinstance(exp, date):
                continue
            did = ctx.new_id()
            _set(row.cells[ec], _date_as(exp, fmt), did)
            if sc is not None and isinstance(row.cells[sc].value, date):
                row.cells[sc].value = _date_as(row.cells[sc].value, fmt)
            ctx.claim(row.key)
            out.append(Defect(did, "mixed_dates", "rent_roll", f"Lease dates on one suite written as {fmt}.",
                              RECOVERED(), {"key": f"suite:{row.key}.lease_exp"},
                              {"days": 31 if fmt == "mon_yy" else 0}, exp.isoformat(),
                              acceptable_flags=["V-IN-07"], params={"suite_id": row.key, "format": fmt}))  # fmt: skip
            break
    return out


def _date_as(d: date, fmt: str) -> Any:
    if fmt == "mdy_text":
        return mdy(d)
    if fmt == "excel_serial":
        return (d - EXCEL_EPOCH).days
    if fmt == "mon_yy":
        return d.strftime("%b-%y")
    raise ValueError(f"unknown date format {fmt}")


def _is_mdy_text(raw: str) -> bool:
    """``MM/DD/YYYY`` as two, two and four ASCII digits (the shape only)."""
    parts = raw.split("/")
    return len(parts) == 3 and [len(p) for p in parts] == [2, 2, 4] and all(_all_digits(p) for p in parts)


def _is_mon_yy(raw: str) -> bool:
    """``Mon-YY``: an upper-case then two lower-case ASCII letters, ``-``, two ASCII digits (``Mar-27``)."""
    return (len(raw) == 6 and raw[0] in string.ascii_uppercase and raw[1] in string.ascii_lowercase
            and raw[2] in string.ascii_lowercase and raw[3] == "-" and _all_digits(raw[4:]))


DATE_FORMAT_CHECKS = {"mdy_text": _is_mdy_text, "mon_yy": _is_mon_yy}


def _verify_mixed_dates(entry: dict[str, Any], grid: Grid) -> list[str]:
    ev = _main_ev(entry)
    if not ev:
        return ["no evidence recorded"]
    raw, fmt = ev[0]["raw"], entry["params"]["format"]
    if fmt == "excel_serial":
        ok = isinstance(raw, (int, float)) and 20000 <= float(raw) <= 80000
        if ok and grid.format == "xlsx":
            ok = not hasattr(grid.cell(ev[0]["locator"]), "year")  # stored as a plain number, not a date cell
        if ok and grid.format == "csv":
            ok = str(grid.cell(ev[0]["locator"])).isdigit()
    else:
        ok = isinstance(raw, str) and DATE_FORMAT_CHECKS[fmt](raw)
    return [] if ok else [f"date cell {raw!r} is not in format {fmt}"]


register(Kind("mixed_dates", ("rent_roll",), 30, _apply_mixed_dates, _verify_mixed_dates,
              "Lease dates as MM/DD/YYYY text, Excel serial numbers, or 'Jan-26'."))  # fmt: skip


def _apply_percent_whole(ctx: Ctx, p: dict[str, Any]) -> list[Defect]:
    sh, did = ctx.sheet, None
    if ctx.doc.doc_type == "rent_roll":
        c = sh.col("escalation_pct")
        if c is None:
            return []
        for row in ctx.pick_unclaimed(sh.data_rows()):
            v = row.cells[c].value
            if isinstance(v, (int, float)) and 0 < v < 1:
                did = ctx.new_id()
                _set(row.cells[c], round(v * 100, 3), did)
                ctx.claim(row.key)
                return [Defect(did, "percent_whole", "rent_roll", "Escalation written as a whole percent instead of a fraction.",
                               RECOVERED(), {"key": f"suite:{row.key}.escalation_pct"}, {"abs": 0.0005}, v,
                               acceptable_flags=["V-IN-07"], params={"suite_id": row.key})]  # fmt: skip
        return []
    if ctx.doc.doc_type == "operations":
        row = next((r for r in sh.rows if r.key == "occupancy"), None)
        if row is None:
            return []
        did = ctx.new_id()
        latest = sh.col(f"p:{_latest_q(ctx)}")
        for i, col in enumerate(sh.columns):
            if col and col.startswith("p:") and isinstance(row.cells[i].value, (int, float)):
                _set(row.cells[i], round(row.cells[i].value * 100, 1), did if i == latest else None)
        tgt, truth = _t12_target(ctx, "occupancy")
        return [Defect(did, "percent_whole", "operations", "Occupancy row written as whole percents instead of fractions.",
                       RECOVERED(), tgt, TOL_OCC, truth, acceptable_flags=["V-IN-07"])]  # fmt: skip
    if ctx.doc.doc_type == "osar":
        row = next((r for r in sh.rows if r.key == "occupancy"), None)
        if row is None:
            return []
        did = ctx.new_id()
        _set(row.cells[1], round(row.cells[1].value * 100, 1), did)
        return [Defect(did, "percent_whole", "osar", "OSAR occupancy written as a whole percent.", RECOVERED(),
                       {"key": "osar.occupancy_pct"}, TOL_OCC, ctx.truth["osar"]["occupancy_pct"],
                       acceptable_flags=["V-IN-07"])]  # fmt: skip
    return []


def _verify_percent_whole(entry: dict[str, Any], grid: Grid) -> list[str]:
    ev = _main_ev(entry)
    v = parse_number(ev[0]["raw"]) if ev else None
    return [] if v is not None and 1 < v <= 100 else [f"value {v!r} is not a whole-percent figure"]


register(Kind("percent_whole", ("rent_roll", "operations", "osar"), 20, _apply_percent_whole, _verify_percent_whole,
              "A rate written as 5 instead of 0.05 (occupancy, escalation)."))  # fmt: skip


def _apply_numbers_as_text(ctx: Ctx, p: dict[str, Any]) -> list[Defect]:
    sh, share = ctx.sheet, float(p.get("share", 0.5))
    stmt = None if ctx.doc.doc_type == "rent_roll" else _stmt_cols(ctx)
    if ctx.doc.doc_type != "rent_roll" and stmt is None:
        return []
    did = ctx.new_id()
    touched = 0
    if ctx.doc.doc_type == "rent_roll":
        cols = [c for c in (sh.col("area_sf"), _rent_col(sh)) if c is not None]
        rows = sh.data_rows()
        chosen = [r for r in rows if ctx.rng.random() < share] or rows[:1]
        for r in chosen:
            for c in cols:
                v = r.cells[c].value
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    is_area = c == sh.col("area_sf")
                    if is_area:
                        text = f"{v:,.0f}" if float(v).is_integer() else f"{v:,.2f}"
                    else:
                        text = _fmt_money_text(v)
                    _set(r.cells[c], text, did)
                    touched += 1
        target, truth, tol = {"key": "rent_roll.total_annual_rent"}, None, TOL_RENT
    else:
        pcols, tag_col = stmt
        rows = [r for r in sh.rows if r.kind in ("data", "subtotal") and r.key != "occupancy"]
        chosen = [r for r in rows if r.key == "noi" or ctx.rng.random() < share]
        for r in chosen:
            for c in pcols:
                v = r.cells[c].value
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    _set(r.cells[c], _fmt_money_text(v), did if c == tag_col else None)
                    touched += c == tag_col
        target, truth = _stmt_target(ctx, "noi", "noi")
        tol = TOL_AMOUNT
    if not touched:
        return []
    return [Defect(did, "numbers_as_text", ctx.doc.doc_type,
                   "Numbers stored as text with $ signs and thousands separators.", RECOVERED(), target, tol, truth,
                   acceptable_flags=["V-IN-07"], params={"cells": touched})]  # fmt: skip


def _verify_numbers_as_text(entry: dict[str, Any], grid: Grid) -> list[str]:
    ev = _main_ev(entry)
    if not ev:
        return ["no evidence recorded"]
    bad = [e for e in ev if not (isinstance(e["raw"], str) and parse_number(e["raw"]) is not None)]
    if not any("$" in str(e["raw"]) or "," in str(e["raw"]) for e in ev):
        bad.append({"raw": "no $ or thousands separator anywhere"})
    if grid.format == "xlsx":
        bad += [e for e in ev if not isinstance(grid.cell(e["locator"]), str)]
    return [] if not bad else [f"{len(bad)} cell(s) are not text numbers"]


register(Kind("numbers_as_text", ("rent_roll", "operations", "osar"), 30, _apply_numbers_as_text,
              _verify_numbers_as_text, "Numbers stored as text: '$1,234.50', '12,000'."))  # fmt: skip


def _apply_negatives_in_parens(ctx: Ctx, p: dict[str, Any]) -> list[Defect]:
    sh = ctx.sheet
    rows = [r for r in sh.rows if r.key in DEDUCTION_LINE_CODES and r.kind == "data"]
    stmt = _stmt_cols(ctx)
    if not rows or stmt is None:
        return []
    row = rows[0]
    did = ctx.new_id()
    pcols, tag_col = stmt
    for c in pcols:
        v = row.cells[c].value
        if isinstance(v, (int, float)):
            _set(row.cells[c], f"({v:,.0f})" if float(v).is_integer() else f"({v:,.2f})", did if c == tag_col else None)
    target, truth = _stmt_target(ctx, "egi", row.key)
    return [Defect(did, "negatives_in_parens", ctx.doc.doc_type,
                   "A deduction line shown as negatives in parentheses; canonical deduction amounts are positive magnitudes.",
                   RECOVERED(), target, TOL_AMOUNT, truth, acceptable_flags=["V-IN-07", "V-IN-20"],
                   params={"line_code": row.key})]  # fmt: skip


def _verify_parens(entry: dict[str, Any], grid: Grid) -> list[str]:
    ev = _main_ev(entry)
    raw = ev[0]["raw"] if ev else None
    ok = isinstance(raw, str) and (_parens_end(raw, 0) == len(raw)
                                   or (grid.format == "pdf" and any(_parens_end(raw, i) > 0 for i in range(len(raw)))))
    return [] if ok else ["cell is not a parenthesised negative"]


register(Kind("negatives_in_parens", ("operations", "osar"), 29, _apply_negatives_in_parens, _verify_parens,
              "Deduction lines as (12,345)."))  # fmt: skip


def _apply_duplicate_suite(ctx: Ctx, p: dict[str, Any]) -> list[Defect]:
    sc = ctx.sheet.col("suite_id")
    if sc is None:
        return []
    for row in ctx.pick_unclaimed(_occupied_rows(ctx)):
        did = ctx.new_id()
        dup = Row([Cell(c.value) for c in row.cells], kind="data", key=row.key)
        row.cells[sc].tags.append(did)
        dup.cells[sc].tags.append(did)
        data = ctx.sheet.data_rows()
        later = data[min(len(data) - 1, data.index(row) + ctx.rng.randint(1, 3))]
        _insert_after(ctx.sheet, later if later is not row else row, dup)
        ctx.alter(row.key)
        return [Defect(did, "duplicate_suite", "rent_roll", "One suite appears twice.", FLAG("V-IN-06", "fail"),
                       {"key": f"suite:{row.key}.count"}, TOL_EXACT, 1, params={"suite_id": row.key})]  # fmt: skip
    return []


def _verify_duplicate(entry: dict[str, Any], grid: Grid) -> list[str]:
    ev = _main_ev(entry)
    sid = entry["params"]["suite_id"]
    rows = {e["locator"] for e in ev if str(e["raw"]) == sid}
    return [] if len(rows) >= 2 else [f"suite {sid} does not appear twice"]


register(Kind("duplicate_suite", ("rent_roll",), 40, _apply_duplicate_suite, _verify_duplicate,
              "A suite row repeated (expects V-IN-06)."))  # fmt: skip


def _apply_missing_suite(ctx: Ctx, p: dict[str, Any]) -> list[Defect]:
    sh, ac = ctx.sheet, ctx.sheet.col("area_sf")
    nra = ctx.spec.property.nra_sf
    if ac is None:
        return []

    def area_of(r: Row) -> float:
        v = r.cells[ac].value
        x = parse_number(v) or 0.0
        return x * SQM_PER_SF if isinstance(v, str) and "sq m" in v else x

    total = sum(area_of(r) for r in sh.data_rows())
    for row in ctx.pick_unclaimed(sh.data_rows()):
        if sum(1 for r in sh.data_rows() if r.key == row.key) > 1:
            continue
        after = total - area_of(row)
        if abs(after - nra) / nra <= 0.025:
            continue  # would not provably trip V-IN-08 (2% threshold, kept with margin)
        did = ctx.new_id()
        sh.rows.remove(row)
        ctx.alter(row.key)
        return [Defect(did, "missing_suite", "rent_roll", "One suite is left off the rent roll.",
                       FLAG("V-IN-08", "warn" if abs(after - nra) / nra <= 0.10 else "fail"),
                       {"key": f"suite:{row.key}.count"}, TOL_EXACT, 1,
                       params={"suite_id": row.key, "nra_sf": nra})]  # fmt: skip
    return []


def _verify_missing(entry: dict[str, Any], grid: Grid) -> list[str]:
    sid = entry["params"]["suite_id"]
    found = _has_cell_token(grid.all_text(), sid)
    return [f"suite {sid} still present"] if found else []


register(Kind("missing_suite", ("rent_roll",), 45, _apply_missing_suite, _verify_missing,
              "A suite row dropped (expects V-IN-08)."))  # fmt: skip


def _apply_totals_row(ctx: Ctx, p: dict[str, Any]) -> list[Defect]:
    sh = ctx.sheet
    anchor = _mid_data_row(ctx)
    sc, ac = sh.col("suite_id"), sh.col("area_sf")
    if anchor is None or sc is None:
        return []
    upto = sh.data_rows()[: sh.data_rows().index(anchor) + 1]
    vals: list[Any] = [None] * len(sh.columns)
    vals[sc] = ctx.rng.choice(["Subtotal", "Total Floor 1", "Sub-Total"])
    if ac is not None:
        vals[ac] = round(sum(parse_number(r.cells[ac].value) or 0 for r in upto), 2)
    rc = _rent_col(sh)
    if rc is not None and ctx.doc.meta.get("rent_basis") in ("total_year", "total_month"):
        vals[rc] = round(sum(parse_number(r.cells[rc].value) or 0 for r in upto), 2)
    did = ctx.new_id()
    row = Row.of(vals, kind="total")
    row.tags.append(did)
    _insert_after(sh, anchor, row)
    return [Defect(did, "totals_row", "rent_roll", "A subtotal row sits in the middle of the table.", RECOVERED(),
                   {"key": "rent_roll.extra_rows"}, TOL_EXACT, 0, acceptable_flags=["V-IN-07"])]  # fmt: skip


def _verify_totals(entry: dict[str, Any], grid: Grid) -> list[str]:
    ev = _main_ev(entry)
    if not ev:
        return ["no evidence recorded"]
    vals = [v for v in ev[0]["raw"] if v not in (None, "")]
    if not any("total" in str(v).lower() for v in vals):
        return ["row is not a totals row"]
    r = int(ev[0]["locator"].split("!")[-1].split(":")[0])
    rows = grid.sheets.get(ev[0]["locator"].rsplit("!", 1)[0], []) if "!" in ev[0]["locator"] else grid.first
    after = [x for x in rows[r:] if any(v not in (None, "") for v in x)]
    return [] if after else ["totals row is not mid-table"]


register(Kind("totals_row", ("rent_roll",), 46, _apply_totals_row, _verify_totals, "Subtotal row mid-table."))


def _blank_like(sh: Sheet) -> Row:
    return Row([], kind="blank")


def _apply_blank_rows(ctx: Ctx, p: dict[str, Any]) -> list[Defect]:
    out = []
    for _ in range(int(p.get("count", 1))):
        anchor = _mid_data_row(ctx)
        if anchor is None:
            break
        did = ctx.new_id()
        row = _blank_like(ctx.sheet)
        row.tags.append(did)
        _insert_after(ctx.sheet, anchor, row)
        out.append(_row_defect(ctx, did, "blank_rows", "An empty row inside the table."))
    return out


def _row_defect(ctx: Ctx, did: str, kind: str, desc: str) -> Defect:
    if ctx.doc.doc_type == "rent_roll":
        return Defect(did, kind, "rent_roll", desc, RECOVERED(), {"key": "rent_roll.extra_rows"}, TOL_EXACT, 0)
    tgt, truth = _t12_target(ctx, "noi")
    return Defect(did, kind, ctx.doc.doc_type, desc, RECOVERED(), tgt, TOL_AMOUNT, truth)


def _verify_blank(entry: dict[str, Any], grid: Grid) -> list[str]:
    ev = _main_ev(entry)
    return [] if ev and ev[0]["raw"] == [] else ["row is not blank"]


register(Kind("blank_rows", ("rent_roll", "operations"), 40, _apply_blank_rows, _verify_blank,
              "Empty rows inside the table.", formats=("csv", "xlsx")))  # fmt: skip


def _apply_spacer_rows(ctx: Ctx, p: dict[str, Any]) -> list[Defect]:
    out = []
    sh = ctx.sheet
    for _ in range(int(p.get("count", 1))):
        if ctx.doc.doc_type == "operations":
            anchor_idx = next((i for i, r in enumerate(sh.rows) if r.kind == "subtotal" and r.key == "egi"), None)
            if anchor_idx is None:
                break
            anchor = sh.rows[anchor_idx]
            text = ctx.rng.choice(ctx.vocab["ops_spacer_texts"])
        else:
            anchor = _mid_data_row(ctx)
            if anchor is None:
                break
            text = ctx.rng.choice(ctx.vocab["spacer_texts"])
        did = ctx.new_id()
        row = Row.of([text], kind="spacer")
        row.tags.append(did)
        _insert_after(sh, anchor, row)
        out.append(_row_defect(ctx, did, "spacer_rows", "A section/spacer label row inside the table."))
    return out


def _verify_spacer(entry: dict[str, Any], grid: Grid) -> list[str]:
    ev = _main_ev(entry)
    vals = [v for v in (ev[0]["raw"] if ev else []) if v not in (None, "")]
    return [] if len(vals) == 1 and isinstance(vals[0], str) else ["row is not a single-label spacer row"]


register(Kind("spacer_rows", ("rent_roll", "operations"), 40, _apply_spacer_rows, _verify_spacer,
              "Spacer/section label rows ('Floor 2', 'OPERATING EXPENSES').", formats=("csv", "xlsx")))  # fmt: skip


def _apply_extra_columns(ctx: Ctx, p: dict[str, Any]) -> list[Defect]:
    sh = ctx.sheet
    pool = [c for c in ctx.vocab["extra_columns"] if c["header"] not in [x.value for x in sh.header().cells]]
    out = []
    for spec_col in ctx.rng.sample(pool, min(int(p.get("count", 1)), len(pool))):
        pos = ctx.rng.randint(1, sh.width())
        filler = [ctx.rng.choice(spec_col["values"]) for _ in sh.data_rows()]
        filler = [None if v == "" else v for v in filler]
        did = ctx.new_id()
        sh.insert_column(pos, None, spec_col["header"], filler)
        sh.header().cells[pos].tags.append(did)
        out.append(Defect(did, "extra_columns", "rent_roll", "An extra, non-canonical column was added.",
                          RECOVERED(), {"key": "rent_roll.total_annual_rent"}, TOL_RENT, None,
                          acceptable_flags=["V-IN-03"], params={"header": spec_col["header"]}))  # fmt: skip
    return out


register(Kind("extra_columns", ("rent_roll",), 49, _apply_extra_columns, _verify_header_text,
              "Extra columns (Notes, Security Deposit, ...)."))  # fmt: skip


def _apply_header_alias(ctx: Ctx, p: dict[str, Any]) -> list[Defect]:
    sh = ctx.sheet
    aliases = ctx.vocab["header_aliases"]
    hdr = sh.header()
    cand = [i for i, c in enumerate(sh.columns) if c in aliases and hdr.cells[i].value == c]
    out = []
    for i in ctx.rng.sample(cand, min(int(p.get("count", 2)), len(cand))):
        col = sh.columns[i]
        alias = ctx.rng.choice(aliases[col])
        did = ctx.new_id()
        _set(hdr.cells[i], alias, did)
        key = "rent_roll.total_area" if col == "area_sf" else "rent_roll.total_annual_rent"
        out.append(Defect(did, "header_alias", "rent_roll", f"Header for {col} renamed to an alias.", RECOVERED(),
                          {"key": key}, TOL_RENT, None, acceptable_flags=["V-IN-02", "V-IN-03"],
                          params={"column": col, "alias": alias}))  # fmt: skip
    return out


def _verify_alias(entry: dict[str, Any], grid: Grid) -> list[str]:
    probs = _verify_header_text(entry, grid)
    if entry["params"]["alias"] == entry["params"]["column"]:
        probs.append("alias equals the canonical name")
    return probs


register(Kind("header_alias", ("rent_roll",), 50, _apply_header_alias, _verify_alias,
              "Headers renamed from the alias list (Sq Ft, RSF, Tenant, Occupant, ...)."))  # fmt: skip


def _apply_column_reorder(ctx: Ctx, p: dict[str, Any]) -> list[Defect]:
    sh = ctx.sheet
    n = sh.width()
    if n < 3:
        return []
    before = [c.value for c in sh.header().cells]
    order = list(range(n))
    while order == list(range(n)):
        ctx.rng.shuffle(order)
    sh.permute_columns(order)
    did = ctx.new_id()
    sh.header().tags.append(did)
    return [Defect(did, "column_reorder", "rent_roll", "Columns are in a non-canonical order.", RECOVERED(),
                   {"key": "rent_roll.total_area"}, TOL_AREA, None, acceptable_flags=["V-IN-03"],
                   params={"before": before})]  # fmt: skip


def _verify_reorder(entry: dict[str, Any], grid: Grid) -> list[str]:
    ev = _main_ev(entry)
    if not ev:
        return ["no evidence recorded"]
    got, before = ev[0]["raw"], entry["params"]["before"]
    if sorted(map(str, got)) != sorted(map(str, before)):
        return ["header set changed"]
    return [] if list(got) != list(before) else ["header order unchanged"]


register(Kind("column_reorder", ("rent_roll",), 51, _apply_column_reorder, _verify_reorder, "Columns shuffled."))


def _apply_merged_header(ctx: Ctx, p: dict[str, Any]) -> list[Defect]:
    sh = ctx.sheet
    pair, label = None, None
    for g in ctx.vocab["merged_groups"]:
        a, b = (sh.col(g["columns"][0]), sh.col(g["columns"][1]))
        if a is not None and b is not None and abs(a - b) == 1:
            pair, label = (min(a, b), max(a, b)), g["label"]
            break
    if pair is None:
        pair, label = (0, 1), "Details"
    hdr_idx = sh.header_index()
    group = Row([Cell(None) for _ in range(sh.width())], kind="group_header")
    group.cells[pair[0]].value = label
    sh.rows.insert(hdr_idx, group)
    did = ctx.new_id()
    sh.merges.append(Merge(group, pair[0], group, pair[1], tag=did))
    group.cells[pair[0]].tags.append(did)
    return [Defect(did, "merged_header", "rent_roll", "Two-row header with merged group cells.", RECOVERED(),
                   {"key": "rent_roll.total_annual_rent"}, TOL_RENT, None, acceptable_flags=["V-IN-03"],
                   params={"label": label})]  # fmt: skip


def _verify_merged(entry: dict[str, Any], grid: Grid) -> list[str]:
    merges = [e for e in entry.get("evidence", []) if e["raw"] == "merged"]
    labels = [e for e in entry.get("evidence", []) if e["raw"] == entry["params"]["label"]]
    return [] if merges and labels else ["merged group header not found"]


register(Kind("merged_header", ("rent_roll",), 60, _apply_merged_header, _verify_merged,
              "Merged group cells above the header row.", formats=("xlsx",)))  # fmt: skip


def _apply_report_preamble(ctx: Ctx, p: dict[str, Any]) -> list[Defect]:
    sh = ctx.sheet
    what = {"rent_roll": "Rent Roll", "operations": "Operating Statement"}[ctx.doc.doc_type]
    title = Row.of([f"{ctx.spec.property.property_name} - {what}"], kind="title")
    did = ctx.new_id()
    title.tags.append(did)
    pre = [title, Row.of([f"As of {mdy(ctx.spec.analysis.as_of)}"], kind="meta"),
           Row.of([ctx.vocab["preamble_by"]], kind="meta"), Row([], kind="meta")]  # fmt: skip
    sh.rows[0:0] = pre
    d = _row_defect(ctx, did, "report_preamble", "Report title lines above the header row.")
    d.acceptable_flags = ["V-IN-03"]
    return [d]


def _verify_preamble(entry: dict[str, Any], grid: Grid) -> list[str]:
    ev = _main_ev(entry)
    if not ev:
        return ["no evidence recorded"]
    row_no = int(ev[0]["locator"].split("!")[-1].split(":")[0])
    return [] if row_no == 1 and len(ev[0]["raw"]) == 1 else ["title row is not the first row"]


register(Kind("report_preamble", ("rent_roll", "operations"), 70, _apply_report_preamble, _verify_preamble,
              "Title/as-of lines above the header.", formats=("csv", "xlsx")))  # fmt: skip


# ================================================================= operations kinds


def _apply_ops_label_alias(ctx: Ctx, p: dict[str, Any]) -> list[Defect]:
    sh = ctx.sheet
    aliases = ctx.vocab["label_aliases"]
    lc = sh.col("label")
    rows = [r for r in sh.rows if r.kind == "data" and r.key in aliases and r.cells[lc].value not in aliases[r.key]]
    out = []
    for row in ctx.rng.sample(rows, min(int(p.get("count", 2)), len(rows))):
        alias = ctx.rng.choice(aliases[row.key])
        did = ctx.new_id()
        _set(row.cells[lc], alias, did)
        tgt, truth = _stmt_target(ctx, row.key, row.key)
        out.append(Defect(did, "ops_label_alias", ctx.doc.doc_type, f"Line label for {row.key} renamed to an alias.",
                          RECOVERED(), tgt, TOL_AMOUNT, truth, acceptable_flags=["V-IN-03"],
                          params={"line_code": row.key, "alias": alias}))  # fmt: skip
    return out


def _verify_label_alias(entry: dict[str, Any], grid: Grid) -> list[str]:
    ev = _main_ev(entry)
    alias = entry["params"]["alias"]
    ok = ev and (ev[0]["raw"] == alias or (grid.format == "pdf" and str(ev[0]["raw"]).startswith(alias + " ")))
    return [] if ok else ["label is not the alias"]


register(Kind("ops_label_alias", ("operations", "osar"), 20, _apply_ops_label_alias, _verify_label_alias,
              "Statement line labels renamed (R.E. Taxes, CAM Recoveries, ...).", formats=("xlsx", "pdf")))  # fmt: skip


def _apply_missing_quarter(ctx: Ctx, p: dict[str, Any]) -> list[Defect]:
    sh = ctx.sheet
    keys = [k for k in ctx.doc.meta["t12_quarter_keys"][:-1] if sh.col(f"p:{k}") is not None]
    if not keys:
        return []
    key = ctx.rng.choice(keys)
    c = sh.col(f"p:{key}")
    header = sh.header().cells[c].value
    sh.remove_column(c)
    did = ctx.new_id()
    sh.header().tags.append(did)
    tgt, truth = _t12_target(ctx, "noi")
    latest_header = next(m["header"] for m in ctx.doc.meta["periods"] if m["key"] == _latest_q(ctx))
    return [Defect(did, "missing_quarter", "operations", "A quarter inside the trailing-twelve-month window is missing.",
                   FLAG("V-IN-21", "fail"), tgt, TOL_AMOUNT, truth,
                   params={"removed_header": header, "latest_header": latest_header, "period": key})]  # fmt: skip


def _verify_missing_quarter(entry: dict[str, Any], grid: Grid) -> list[str]:
    text = grid.all_text()
    pr = entry["params"]
    if pr["removed_header"] in text:
        return ["removed quarter header still present"]
    if pr["latest_header"] not in text:
        return ["latest quarter header missing too (T-12 window anchor)"]
    return []


register(Kind("missing_quarter", ("operations",), 20, _apply_missing_quarter, _verify_missing_quarter,
              "A quarter column inside the T-12 window removed (expects V-IN-21).", formats=("xlsx",)))  # fmt: skip


def _apply_annual_not_tie(ctx: Ctx, p: dict[str, Any]) -> list[Defect]:
    sh = ctx.sheet
    keys = [k for k in ctx.doc.meta["annual_keys"] if sh.col(f"p:{k}") is not None]
    if not keys:
        return []
    key = ctx.rng.choice(keys)
    vals = ctx.truth["periods"][key]
    rev_codes = [ln.code.value for ln in ctx.spec.operations.lines if ln.section.value == "revenue"]
    plus = [c for c in rev_codes if c not in DEDUCTION_LINE_CODES]
    code = max(plus, key=lambda c: vals[c])
    egi = vals["egi"]
    delta = round(max(0.03 * vals[code], 0.02 * egi))
    did = ctx.new_id()
    col = sh.col(f"p:{key}")
    for r in sh.rows:
        if r.key == code and r.kind == "data":
            _set(r.cells[col], vals[code] + delta, did)
        elif r.key in rev_codes and r.kind == "data":
            r.cells[col].tags.append(f"{did}#ded" if r.key in DEDUCTION_LINE_CODES else f"{did}#rev")
        elif r.key == "egi":
            r.cells[col].tags.append(f"{did}#egi")
    start, end = key.split(":")
    for qk in ctx.doc.meta["quarter_keys"]:
        qs, qe = qk.split(":")
        qc = sh.col(f"p:{qk}")
        if qs >= start and qe <= end and qc is not None:
            row = next(r for r in sh.rows if r.key == code and r.kind == "data")
            row.cells[qc].tags.append(f"{did}#q")
    tgt, truth = _ops_target(ctx, key, code)
    return [Defect(did, "annual_not_tie", "operations",
                   "An annual-column revenue line does not tie to its quarters or to the annual EGI subtotal.",
                   FLAG("V-IN-20", "fail"), tgt, TOL_AMOUNT, truth,
                   params={"line_code": code, "period": key})]  # fmt: skip


def _verify_annual_not_tie(entry: dict[str, Any], grid: Grid) -> list[str]:
    main = _main_ev(entry)
    if not main:
        return ["no evidence recorded"]
    rev = sum(abs(parse_number(e["raw"]) or 0) for e in _role_ev(entry, "rev")) + abs(parse_number(main[0]["raw"]) or 0)
    ded = sum(abs(parse_number(e["raw"]) or 0) for e in _role_ev(entry, "ded"))
    egi_ev = _role_ev(entry, "egi")
    if not egi_ev:
        return ["EGI subtotal not recorded"]
    egi = abs(parse_number(egi_ev[0]["raw"]) or 0)
    probs = []
    if not egi or abs(rev - ded - egi) / egi <= 0.01:
        probs.append("annual revenue lines still tie to EGI within 1% (V-IN-20 would not fire)")
    q = _role_ev(entry, "q")
    if len(q) == 4 and abs(sum(parse_number(e["raw"]) or 0 for e in q) - (parse_number(main[0]["raw"]) or 0)) < 1:
        probs.append("annual line still equals the sum of its quarters")
    return probs


register(Kind("annual_not_tie", ("operations",), 20, _apply_annual_not_tie, _verify_annual_not_tie,
              "Annual column line not tying to quarters / EGI (expects V-IN-20).", formats=("xlsx",)))  # fmt: skip


# ================================================================= OSAR kinds


def _apply_osar_alt_layout(ctx: Ctx, p: dict[str, Any]) -> list[Defect]:
    sh = ctx.sheet
    name = ctx.rng.choice(ctx.vocab["osar_sheet_names"])
    sh.name = name
    sh.permute_columns([0, 2, 1])
    meta = [r for r in sh.rows if r.kind == "meta"]
    blank = [r for r in sh.rows if r.kind == "blank"]
    sh.rows = [r for r in sh.rows if r.kind not in ("meta", "blank")] + blank + meta
    did = ctx.new_id()
    sh.header().cells[1].tags.append(did)
    sh.header().cells[2].tags.append(did)
    return [Defect(did, "osar_alt_layout", "osar",
                   "OSAR with a different sheet name, Normalized before Actual, and the header block below the table.",
                   RECOVERED(), {"key": "osar.normalized:noi"}, TOL_AMOUNT, ctx.truth["osar"]["normalized"]["noi"],
                   params={"sheet_name": name})]  # fmt: skip


def _verify_osar_alt(entry: dict[str, Any], grid: Grid) -> list[str]:
    ev = _main_ev(entry)
    if grid.format == "pdf":
        text = grid.all_text()
        i_hdr, i_meta = text.find("Normalized"), text.find("Statement Date")
        ok = 0 <= i_hdr < i_meta and text.find("Normalized") < text.find("Borrower Actual")
        return [] if ok else ["PDF OSAR is not in the alternate layout"]
    probs = []
    if entry["params"]["sheet_name"] not in grid.sheets:
        probs.append("sheet name is not the alternate name")
    raws = [e["raw"] for e in ev]
    if raws[:2] != ["Normalized", "Borrower Actual"]:
        probs.append("Normalized is not before Borrower Actual")
    rows = grid.sheets.get(entry["params"]["sheet_name"], [])
    labels = [r[0] for r in rows]
    if "Statement Date" not in labels or labels.index("Statement Date") < labels.index("Line Item"):
        probs.append("metadata block is not below the table")
    return probs


register(Kind("osar_alt_layout", ("osar",), 10, _apply_osar_alt_layout, _verify_osar_alt,
              "OSAR in a different sheet name and layout order."))  # fmt: skip


def _apply_osar_pdf(ctx: Ctx, p: dict[str, Any]) -> list[Defect]:
    ctx.doc.format = "pdf"
    did = ctx.new_id()
    ctx.sheet.header().tags.append(did)
    return [Defect(did, "osar_pdf", "osar", "OSAR delivered as a PDF text table (needs a reviewed extract).",
                   FLAG("V-IN-28", "warn"), {"key": "osar.occupancy_pct"}, TOL_OCC,
                   ctx.truth["osar"]["occupancy_pct"])]  # fmt: skip


def _verify_osar_pdf(entry: dict[str, Any], grid: Grid) -> list[str]:
    if grid.format != "pdf":
        return ["file is not a PDF"]
    text = grid.all_text()
    return [] if "Normalized" in text and "Borrower Actual" in text else ["OSAR table text not found in PDF"]


register(Kind("osar_pdf", ("osar",), 11, _apply_osar_pdf, _verify_osar_pdf, "OSAR as a PDF (expects V-IN-28)."))


# ================================================================= appraisal kinds


def _appraisal_extra(ctx: Ctx, kind: str) -> list[Defect]:
    value = ctx.spec.appraisal.value_as_is
    if kind == "appraisal_conflicting_value":
        f = ctx.rng.choice([0.2, 0.25, -0.2, -0.25])
        shown = round(value * (1 + f) / 50000) * 50000
        text = f"Reconciled Value (prior draft, superseded): {money(shown)}"
        desc = "Page 2 carries a superseded draft value that conflicts with the page 1 conclusion."
    else:
        f = ctx.rng.choice([-0.2, -0.25, -0.3])
        shown = round(value * (1 + f) / 50000) * 50000
        eff = ctx.spec.appraisal.effective_date
        prior = date(eff.year - 2, eff.month, min(eff.day, 28))
        text = f"Prior Appraisal (effective {mdy(prior)}): As-Is Market Value {money(shown)}"
        desc = "Page 2 quotes a stale value from an earlier appraisal."
    did = ctx.new_id()
    row = Row.of([text], kind="meta")
    row.tags.append(did)
    ctx.doc.sheets[1].rows.append(row)
    return [Defect(did, kind, "appraisal", desc, RECOVERED(), {"key": "origination.value"}, TOL_VALUE, value,
                   acceptable_flags=[], params={"shown_value": shown})]  # fmt: skip


def _verify_appraisal_extra(entry: dict[str, Any], grid: Grid) -> list[str]:
    if grid.format != "pdf" or len(grid.pages) < 2:
        return ["appraisal PDF needs two pages"]
    figure = number_after(grid.pages[0], "As-Is Market Value: $")
    if figure is None:
        return ["page 1 value not found"]
    p1 = float(figure.replace(",", ""))
    shown = entry["params"]["shown_value"]
    if f"{shown:,.0f}" not in grid.pages[1]:
        return ["page 2 value not found"]
    return [] if abs(shown / p1 - 1) > 0.15 else ["page 2 value is within 15% of page 1 (not a provable conflict)"]


register(Kind("appraisal_conflicting_value", ("appraisal",), 20,
              lambda c, p: _appraisal_extra(c, "appraisal_conflicting_value"), _verify_appraisal_extra,
              "Second-page superseded draft value conflicting with page 1."))  # fmt: skip
register(Kind("appraisal_stale_value", ("appraisal",), 20,
              lambda c, p: _appraisal_extra(c, "appraisal_stale_value"), _verify_appraisal_extra,
              "Second-page stale value from a prior appraisal."))  # fmt: skip


__all__ = ["Ctx", "DOC_PREFIX", "Defect", "KINDS", "Kind", "parse_number", "register", "verify_entry"]
