"""Statement shapes for the recovery source chain, run through the real ingest path.

The office golden (base_year, NRA 50,000 SF, rent roll 80% occupied) with its
operations CSV replaced by one statement shape, standardized and assembled
exactly as a batch would.  Used by the shape tests and the workbook parity
cases.  Golden statement: recoveries 192,000; recoverable lines 600,000;
G&A 40,000 (not recoverable); management fee 43,560; occupancy 80%.
"""

from __future__ import annotations

import calendar
import csv
import json
from pathlib import Path

import yaml

from avm.contracts import AppraisalExtract, Config, EngineInput, PropertyYaml, ReviewStatus, ValidationFlag, quarter_of
from avm.engine.types import registry
from avm.ingest import build_engine_input, standardize
from avm.ingest.assemble import property_facts
from avm.reference.library import resolve_with_flags
from avm.reference.ncreif import resolve_series
from tests.ingest.helpers import GOLDEN, LABEL, catalog, loan_row, make_data_root, manifest
from tests.integration.pipeline import _library, _store

LOAN = "office_001"
HDR = "period_start,period_end,period_type,line_code,line_label,section,amount,recoverable,occupancy_pct"
P1 = ("2025-10-01", "2026-09-30")
P0 = ("2024-10-01", "2025-09-30")
LINES = (("real_estate_taxes", "Real Estate Taxes", 300000, "true"), ("insurance", "Insurance", 50000, "true"),
         ("utilities", "Utilities", 150000, "true"), ("repairs_maintenance", "Repairs & Maintenance", 100000, "true"),
         ("general_admin", "General & Administrative", 40000, "false"), ("management_fee", "Management Fee", 43560, "false"))
LUMP = (("other_opex", "Operating Expenses", 683560, ""),)  # one line; the statement's fee is inside it


def period(p: tuple[str, str], *, reimb: float | None = 192000, opex=LINES, occ: str = "0.80", flag: str | None = None,
           ptype: str = "actual") -> list[str]:
    s, e = p
    out = [f"{s},{e},{ptype},base_rent,Base Rental Revenue,revenue,1200000,,{occ}"]
    if reimb is not None:
        out.append(f"{s},{e},{ptype},expense_reimbursement,Operating Expense Recoveries,revenue,{reimb},,{occ}")
    out.append(f"{s},{e},{ptype},parking,Parking Income,revenue,60000,,{occ}")
    for code, label, amt, rf in opex:
        out.append(f"{s},{e},{ptype},{code},{label},opex,{amt},{rf if flag is None else flag},{occ}")
    return out


def _monthly() -> list[str]:
    out = []
    for i in range(12):
        y, m = (2025, 10 + i) if i < 3 else (2026, i - 2)
        p = (f"{y}-{m:02d}-01", f"{y}-{m:02d}-{calendar.monthrange(y, m)[1]}")
        out += period(p, reimb=16000, opex=tuple((c, lb, round(a / 12, 2), f) for c, lb, a, f in LINES))
    return out


def _ytd(opex) -> list[str]:
    return [r.replace(P1[0], "2026-04-01") for r in period(P1, reimb=96000, opex=tuple((c, lb, a / 2, f) for c, lb, a, f in opex))]


SHAPES: dict[str, list[str] | None] = {
    "golden": None,
    "a_lump_sum": period(P1, opex=LUMP) + period(P0, reimb=186000, opex=LUMP),
    "a2_total_opex_subtotal_only": period(P1, opex=()) + [f"{P1[0]},{P1[1]},actual,total_opex,Total Operating Expenses,subtotal,683560,,0.80"],
    "b1_flags_blank_defaults": period(P1, flag="") + period(P0, reimb=186000, flag=""),
    "b2_flags_all_false": period(P1, flag="false") + period(P0, reimb=186000, flag="false"),
    "b3_no_default_codes": period(P1, opex=(("general_admin", "Operating Expenses", 640000, ""), ("management_fee", "Mgmt Fee", 43560, ""))),
    "c1_recoveries_missing": period(P1, reimb=None) + period(P0, reimb=None),
    "c2_recoveries_zero": period(P1, reimb=0) + period(P0, reimb=0),
    "c3_recoveries_negative": period(P1, reimb=-50000) + period(P0, reimb=-40000),
    "c4_lump_sum_recoveries_missing": period(P1, reimb=None, opex=LUMP),
    "c5_lump_sum_recoveries_negative": period(P1, reimb=-50000, opex=LUMP),
    "d_recoveries_above_expenses": period(P1, reimb=900000) + period(P0, reimb=880000),
    "d2_lump_sum_recoveries_above_expenses": period(P1, reimb=900000, opex=LUMP),
    "e_occupancy_blank": period(P1, occ="") + period(P0, reimb=186000, occ=""),
    "e2_lump_sum_occupancy_blank": period(P1, occ="", opex=LUMP),
    "e3_lump_sum_occupancy_zero": period(P1, occ="0", opex=LUMP),
    "f1_monthly_only": _monthly(),
    "f2_partial_year": _ytd(LINES),
    "f3_lump_sum_partial_year": _ytd((("other_opex", "Operating Expenses", 683560, ""),)),
    "g_no_statement": [],
}


def flags_false(loan: str) -> list[str]:
    """A golden loan's own statement with every recoverable flag set to false (not broken out)."""
    return [r.replace(",true,", ",false,") for r in (GOLDEN / loan / "operations.csv").read_text().splitlines()[1:]]


def rent_roll_90() -> str:
    """The office rent roll at 90% occupancy: 5,000 of the 10,000 SF vacant suite leased (statement stays at 80%)."""
    rows = (GOLDEN / LOAN / "rent_roll.csv").read_text().splitlines()
    out = [r for r in rows if not r.startswith("S400,")]
    out.append("S400,Delta Design LLC,5000,32.00,psf_year,2025-01-01,2036-12-31,office,,,,,base_year,,,")
    out.append("S410,VACANT,5000,,psf_year,,,office,,,32.00,,,,,")
    return "\n".join(out) + "\n"


def build(tmp: Path, shape: str | None, *, extract: str = "reviewed", osar: list[str] | None = None,
          gross_up: float | None = None, loan: str = LOAN, rows: list[str] | None = None,
          overrides: list[dict] | None = None, rent_roll: str | None = None) -> tuple[EngineInput, list[ValidationFlag]]:
    """Assemble a golden loan (office by default) with ``SHAPES[shape]`` (or ``rows``) as its operations statement.

    ``extract``: ``reviewed`` (golden), ``draft`` or ``none``; ``osar``: rows of an OSAR CSV;
    ``gross_up``: an appraisal-stated gross-up occupancy on the reviewed extract; ``overrides``: override entries;
    ``rent_roll``: replacement rent-roll CSV text.
    """
    root = make_data_root(tmp, loan)
    b = root / "batches" / LABEL
    if rent_roll is not None:
        (b / "rent_roll" / f"{loan}.csv").write_text(rent_roll)
    ops = b / "operations" / f"{loan}.csv"
    body = rows if rows is not None else SHAPES[shape]
    if body is not None:
        ops.write_text(HDR + "\n" + "".join(r + "\n" for r in body))
    src = GOLDEN / loan
    py = PropertyYaml.model_validate(yaml.safe_load((src / "property.yaml").read_text()))
    ex = AppraisalExtract.model_validate(json.loads((src / "appraisal_extract.json").read_text()))
    if gross_up is not None:
        ex = ex.model_copy(update={"gross_up_occupancy": ex.occupancy.model_copy(update={"value": gross_up})})
    man = manifest()
    module = registry.get(py.property_type)
    with (src / "rent_roll.csv").open(newline="") as f:  # as tests/integration/pipeline.build_input
        uts = sorted({r["unit_type"] for r in csv.DictReader(f) if r.get("unit_type")}) or None
    lib = resolve_with_flags(property_facts(py), module, man.as_of, library=_library(), unit_types=uts,
                             assumptions_as_of=man.assumptions_as_of)  # fmt: skip
    sr = resolve_series(module, py.cbsa_code, quarter_of(ex.effective_date.value), quarter_of(man.as_of), man.ncreif_vintage, Config(),
                        store=_store(), geo=None, subtype=module.ncreif_subtype)  # fmt: skip
    tables = {
        "rent_roll": standardize(b / "rent_roll" / f"{loan}.csv", "rent_roll", data_root=root, loan_id=loan),
        "operations": standardize(ops, "operations", data_root=root, loan_id=loan),
    }
    if osar is not None:
        (b / "osar").mkdir(exist_ok=True)
        f = b / "osar" / f"{loan}.csv"
        f.write_text(HDR + "\n" + "".join(r + "\n" for r in osar))
        tables["osar"] = standardize(f, "osar", data_root=root, loan_id=loan)
    exo = {"reviewed": ex, "draft": ex.model_copy(update={"status": ReviewStatus.DRAFT}), "none": None}[extract]
    return build_engine_input(loan_row(loan), tables, py, exo, lib.assumptions, sr.series, overrides, Config(), manifest=man,
                              catalog=catalog())  # fmt: skip


def normalized(rows: list[str]) -> list[str]:
    """The same rows as OSAR ``normalized`` periods."""
    return [r.replace(",actual,", ",normalized,") for r in rows]


__all__ = ["LINES", "LUMP", "P0", "P1", "SHAPES", "build", "flags_false", "rent_roll_90", "normalized", "period"]
