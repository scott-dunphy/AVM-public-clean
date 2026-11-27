"""Synthetic collateral documents and a fake AI backend for the prepare-step tests. No network, no API key.

Every name and figure is invented.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from avm.ai.provider import FileExtractStore, MetIQProvider
from avm.contracts import AiSettings


def make_pdf(pages: list[list[str]]) -> bytes:
    """Minimal text PDF (Helvetica, one line per entry) that pdfplumber reads back line by line."""
    objs: list[bytes] = []

    def esc(s: str) -> str:
        return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    n_pages = len(pages)
    page_ids = [4 + 2 * i for i in range(n_pages)]
    objs.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objs.append(f"<< /Type /Pages /Kids [{' '.join(f'{p} 0 R' for p in page_ids)}] /Count {n_pages} >>".encode())
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    for i, lines in enumerate(pages):
        body = "BT /F1 10 Tf 14 TL 40 760 Td " + " ".join(f"({esc(t)}) Tj T*" for t in lines) + " ET"
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> "
                    f"/Contents {page_ids[i] + 1} 0 R >>".encode())
        data = body.encode("latin-1")
        objs.append(b"<< /Length " + str(len(data)).encode() + b" >>\nstream\n" + data + b"\nendstream")
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for k, o in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{k} 0 obj\n".encode() + o + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


# ---------------------------------------------------------------- office fixture (ties everywhere)

APPRAISAL_LINES = [
    "Synthetic Appraisal Summary - Quillfield Office Park (invented)",
    "Property name Quillfield Office Park",
    "Address 10 Fake Road, Faketown, ZZ 99999",
    "Property type Office (test)",
    "Rentable area (SF) 10,000",
    "Occupancy 0.80",
    "Valuation date 2026-06-30",
    "Concluded market value 2,000,000",
    "Going-in cap rate 0.07",
    "Effective gross income 210,000",
    "Net operating income 140,000",
    "Prepared by Fake Appraiser",
]

STATEMENT_LINES = [
    "Synthetic Operating Statement (invented)",
    "Line Recoverable FY2024 FY2025",
    "Base rent 190,000 200,000",
    "Expense recoveries 20,000 20,000",
    "Less: vacancy and credit loss (10,000) (10,000)",
    "Effective gross income 200,000 210,000",
    "Real estate taxes Y 40,000 40,000",
    "Insurance Y 10,000 10,000",
    "Management fee N 20,000 20,000",
    "Total operating expenses 70,000 70,000",
    "NET OPERATING INCOME 130,000 140,000",
]

STATEMENT_LINES_BAD = [ln.replace("Effective gross income 200,000 210,000", "Effective gross income 200,000 215,000")
                       .replace("NET OPERATING INCOME 130,000 140,000", "NET OPERATING INCOME 130,000 145,000")
                       for ln in STATEMENT_LINES]


def write_office_rent_roll(path: Path, *, total_area: int = 8000, total_rent: int = 200000) -> None:
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Rent Roll"
    ws.append(["Synthetic rent roll (invented)"])
    ws.append([])
    ws.append(["Suite", "Tenant", "Area (SF)", "Rent ($/SF/yr)", "Annual Rent ($)", "Lease Start", "Lease Expiry",
               "Recovery Type"])
    ws.append(["100", "Fakeco Alpha LLC", 5000, 25, 125000, "2025-01-01", "2030-12-31", "Net"])
    ws.append(["200", "Fakeco Beta Inc", 3000, 25, 75000, "2025-06-01", "2029-05-31", "Total-Expense Ratio"])
    ws.append([None, "Total", total_area, 25, total_rent])
    wb.save(path)


def write_mf_rent_roll(path: Path, *, gpr: int = 63000) -> None:
    """Six units: 1BR x4 (one vacant), 2BR x2.  Market total 5,250/mo; GPR 63,000/yr; LTL 100/mo; vacancy 750/mo."""
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Rent Roll"
    ws.append(["Synthetic MF rent roll (invented)"])
    ws.append(["Unit", "Resident", "Unit Type", "SF", "Market Rent ($/mo)", "In-Place Rent ($/mo)", "Status", None,
               "Item", "Value"])
    rows = [("101", "Res 1", "1BR", 700, 750, 700, "Occupied"), ("102", "Res 2", "1BR", 700, 750, 750, "Occupied"),
            ("103", "Res 3", "1BR", 700, 750, 750, "Occupied"), ("104", "- vacant -", "1BR", 700, 750, 0, "Vacant"),
            ("201", "Res 5", "2BR", 1000, 1125, 1100, "Occupied"), ("202", "Res 6", "2BR", 1000, 1125, 1100, "Occupied")]
    for r in rows:
        ws.append(list(r))
    ws.append([None, "Total", None, 4800, 5250, 4400, "5 occupied"])
    ws["I3"] = "Gross potential rent ($/yr)"
    ws["J3"] = gpr
    ws["I4"] = "Loss to lease ($/yr)"
    ws["J4"] = 1200
    ws["I5"] = "Physical vacancy ($/yr)"
    ws["J5"] = 9000
    wb.save(path)


def write_office_docs(cdir: Path, *, bad_statement: bool = False) -> None:
    cdir.mkdir(parents=True, exist_ok=True)
    (cdir / "fake_appraisal_summary.pdf").write_bytes(make_pdf([APPRAISAL_LINES]))
    (cdir / "fake_operating_statement.pdf").write_bytes(make_pdf([STATEMENT_LINES_BAD if bad_statement else STATEMENT_LINES]))
    write_office_rent_roll(cdir / "fake_rent_roll.xlsx")
    (cdir / "notes.txt").write_text("free text, not used")


# ---------------------------------------------------------------- canned model answers


def _field(name, value, unit, quote, page=1, conf=0.9):
    return {"name": name, "value": str(value), "unit": unit, "page": page, "quote": quote, "confidence": conf}


def tie(check, stated, recomputed, ties, period="", note=""):
    return {"check": check, "period": period, "stated_in_document": stated is not None, "stated": stated or 0,
            "recomputed": recomputed, "difference": (stated or 0) - recomputed, "ties": ties, "note": note}


def appraisal_answer() -> dict:
    from avm.ai.provider import appraisal_target_schema

    found = [
        _field("property_name", "Quillfield Office Park", "text", "Property name Quillfield Office Park"),
        _field("address", "10 Fake Road, Faketown, ZZ 99999", "text", "Address 10 Fake Road, Faketown, ZZ 99999"),
        _field("property_type_text", "Office (test)", "text", "Property type Office (test)"),
        _field("nra_sf", 10000, "sf", "Rentable area (SF) 10,000"),
        _field("occupancy", 0.8, "rate", "Occupancy 0.80"),
        _field("effective_date", "2026-06-30", "date", "Valuation date 2026-06-30"),
        _field("value_as_is", 2000000, "usd", "Concluded market value 2,000,000"),
        _field("cap_rate", 0.07, "rate", "Going-in cap rate 0.07"),
        _field("egi", 210000, "usd", "Effective gross income 210,000"),
        _field("noi", 140000, "usd", "Net operating income 140,000"),
        _field("appraiser", "Fake Appraiser", "text", "Prepared by Fake Appraiser"),
    ]
    names = {f["name"] for f in found}
    targets = [t.name for t in appraisal_target_schema()] + ["property_name", "address", "property_type_text", "unit_count"]
    return {"fields": found, "not_found": [n for n in targets if n not in names],
            "tie_out": [tie("value_from_noi_over_cap", 2000000, 2000000, True, note="NOI / 0.07")]}


def _line(label, code, amounts, quote, rec="unknown", note=""):
    return {"label": label, "line_code": code, "page": 1, "quote": quote, "amounts": amounts, "recoverable": rec,
            "mapping_note": note}


def statement_answer(*, bad: bool = False, model_claims_ties: bool = True) -> dict:
    lines = STATEMENT_LINES_BAD if bad else STATEMENT_LINES
    egi = "215,000" if bad else "210,000"
    noi = "145,000" if bad else "140,000"
    out = [
        _line("Base rent", "base_rent", ["190,000", "200,000"], lines[2]),
        _line("Expense recoveries", "expense_reimbursement", ["20,000", "20,000"], lines[3]),
        _line("Less: vacancy and credit loss", "vacancy_loss", ["(10,000)", "(10,000)"], lines[4]),
        _line("Effective gross income", "egi", ["200,000", egi], lines[5]),
        _line("Real estate taxes", "real_estate_taxes", ["40,000", "40,000"], lines[6], "true"),
        _line("Insurance", "insurance", ["10,000", "10,000"], lines[7], "true"),
        _line("Management fee", "management_fee", ["20,000", "20,000"], lines[8], "false"),
        _line("Total operating expenses", "total_opex", ["70,000", "70,000"], lines[9]),
        _line("NET OPERATING INCOME", "noi", ["130,000", noi], lines[10]),
    ]
    st_egi = 215000 if bad else 210000
    return {"scale": "1", "scale_quote": "",
            "periods": [{"label": "FY2024", "end_date": "2024-12-31", "months": 12},
                        {"label": "FY2025", "end_date": "2025-12-31", "months": 12}],
            "lines": out,
            "tie_out": [tie("egi", st_egi, st_egi if model_claims_ties else 210000, model_claims_ties or not bad, "FY2025"),
                        tie("total_opex", 70000, 70000, True, "FY2025"),
                        tie("noi", st_egi - 70000 if bad else 140000, st_egi - 70000 if bad else 140000, True, "FY2025")]}


class FakeBackend:
    """Returns a canned JSON answer per task; records every request body.  Never opens a socket."""

    name = "fake"
    model_version = "fake-1"
    network = False

    def __init__(self, answers: dict[str, dict | Callable[[dict], dict]]):
        self.answers = answers
        self.requests: list[dict] = []
        self.root: Path | None = None  # set by fake_factory: lets the default rent-roll answer find the uploaded file

    def complete(self, body: bytes, attachments: tuple = ()) -> str:
        req = json.loads(body)
        if attachments:  # the fake "reads" an attached PDF through its text, as the model reads the file
            import base64
            import io

            import pypdfium2 as pdfium

            doc = pdfium.PdfDocument(io.BytesIO(base64.standard_b64decode(attachments[0].data_b64)))
            req["attached_text"] = "\n".join(doc[i].get_textpage().get_text_range() for i in range(len(doc)))
            body = json.dumps(req).encode()
        self.requests.append(req)
        if req["task"] == "classify_document" and req["task"] not in self.answers:
            return json.dumps(fake_classification(req))
        if req["task"] == "extract_appraisal_mla" and req["task"] not in self.answers:
            return json.dumps({"found": False, "note": "no leasing assumptions in this fake appraisal", "profiles": [],
                               "terms": [], "assignments": []})
        if req["task"] == "locate_appraisal_mla" and req["task"] not in self.answers:
            return json.dumps({"found": False, "note": "", "pages": []})
        if req["task"] == "match_mla_profiles" and req["task"] not in self.answers:
            return json.dumps({"note": "", "matches": []})
        if req["task"] == "extract_rent_schedule" and req["task"] not in self.answers:
            return json.dumps({"found": False, "note": "no rent schedule in this fake rent roll", "charges": [],
                               "lease_through": []})
        if req["task"] == "extract_rent_roll" and req["task"] not in self.answers:
            return json.dumps(faithful_rent_roll(self.root, body))
        ans = self.answers[req["task"]]
        return json.dumps(ans(req) if callable(ans) else ans)


def fake_classification(req: dict) -> dict:
    """The fake model's document classification: the kind the test fixtures' names and first pages show (test double
    only; the product never classifies by code)."""
    payload = json.loads(req["user"].split("\n\n", 1)[1])
    name = payload["file_name"].lower()
    text = " ".join(pg["text"] for pg in payload["pages"]).lower()
    kind = "other"
    for k, words in (("final_transaction_memo", ("final transaction", "ftm_memo", "_ftm")),
                     ("appraisal", ("apprais", "market value")), ("rent_roll", ("rent_roll", "rent roll", "tenant",
                     "resident", "unit mix")), ("operating_statement", ("operat", "income", "t12", "t-12"))):
        if any(w in name for w in words):
            kind = k
            break
    else:
        for k, words in (("appraisal", ("appraisal", "market value")), ("operating_statement", ("operating statement",
                         "net operating income")), ("rent_roll", ("rent roll", "tenant", "resident"))):
            if any(w in text for w in words):
                kind = k
                break
    ptype = next((t for t, words in (("multifamily", ("apartment", "resident", "multifamily")),
                                     ("office", ("office",))) if any(w in name or w in text for w in words)),
                 "office" if kind != "other" else "")  # the fixtures are office unless they say otherwise
    as_of = name.split("asof_", 1)[1][:10] if "asof_" in name else ""  # fixtures name their date: x_asof_2025-12-31
    return {"doc_type": kind, "reason": "fake", "as_of_date": as_of, "as_of_quote": "", "property_type": ptype,
            "property_subtype": "", "periods": []}


_FIXTURE_COLUMNS = {
    # the fixture rent rolls' printed headers -> RentRollEntry fields (the fake model "reads" only these layouts)
    "suite": "suite_id", "unit": "suite_id", "tenant": "tenant_name", "resident": "tenant_name",
    "unit type": "unit_type", "area (sf)": "area_sf", "sf": "area_sf", "rent ($/sf/yr)": "rent_psf_year",
    "annual rent ($)": "rent_annual", "market rent ($/mo)": "market_rent_monthly",
    "in-place rent ($/mo)": "rent_monthly", "lease start": "lease_start", "lease expiry": "lease_exp",
    "recovery type": "recovery_type", "status": "status",
}


def fixture_rent_roll_entries(raw) -> list:
    """The fake model's transcription of a fixture rent roll (``write_office_rent_roll`` / ``write_mf_rent_roll``
    layouts): one entry per unit row, totals and side blocks left out.  Test-only: production has no code parse
    (MetIQ reads every rent roll)."""
    from datetime import date

    from avm.contracts.prepare import RentRollEntry

    for sheet in raw.sheets:
        hdr_i = next((i for i, r in enumerate(sheet.rows[:10])
                      if sum((c or "").strip().casefold() in _FIXTURE_COLUMNS for c in r) >= 4), None)
        if hdr_i is None:
            continue
        cols = {}
        for j, c in enumerate(sheet.rows[hdr_i]):
            f = _FIXTURE_COLUMNS.get((c or "").strip().casefold())
            if f is not None:
                cols.setdefault(f, j)
        out = []
        for i in range(hdr_i + 1, len(sheet.rows)):
            r = sheet.rows[i]
            get = lambda f: (r[cols[f]] if f in cols and cols[f] < len(r) else None)  # noqa: E731
            suite, tenant = get("suite_id"), get("tenant_name")
            if not suite and not tenant:
                continue
            if (tenant or "").strip().casefold() == "total":
                continue
            st = (get("status") or "").casefold()
            vacant = "vacant" in st or "vacant" in (tenant or "").casefold()
            num = lambda f: None if get(f) in (None, "") else abs(float(get(f)))  # noqa: E731
            dt = lambda f: date.fromisoformat(get(f)[:10]) if get(f) else None  # noqa: E731
            out.append(RentRollEntry(
                row_no=i + 1, status="vacant" if vacant else "occupied", suite_id=suite or f"R{i + 1}",
                tenant_name="VACANT" if vacant else (tenant or ""), unit_type=get("unit_type") or "",
                recovery_type=get("recovery_type") or "",
                # the fake model's classification of the fixture wording (test double; the product never maps text)
                recovery_structure={"nnn": "net", "net": "net", "total-expense ratio": "net", "base year": "base_year", "gross": "gross",
                                    "full service": "gross"}.get((get("recovery_type") or "").strip().casefold(), ""),
                space_type=(get("unit_type") or "").strip().casefold().replace(" ", "_")
                if (get("unit_type") or "").strip().casefold().replace(" ", "_") in (
                    "office", "retail", "inline", "anchor", "junior_anchor", "warehouse", "flex") else "",
                area_sf=num("area_sf"), rent_monthly=num("rent_monthly"),
                rent_annual=num("rent_annual"), rent_psf_year=num("rent_psf_year"),
                market_rent_monthly=num("market_rent_monthly"), lease_start=dt("lease_start"),
                lease_exp=dt("lease_exp")))
        if out:
            return out
    return []


def office_rent_roll_parsed(path: Path, *, total_area: int = 8000, total_rent: int = 200000):
    """``ParsedRentRoll`` for ``write_office_rent_roll`` as MetIQ reads it: the rows and the printed totals."""
    from avm.ingest.collateral import ParsedRentRoll
    from avm.ingest.readers import read_file

    write_office_rent_roll(path, total_area=total_area, total_rent=total_rent)
    return ParsedRentRoll(fixture_rent_roll_entries(read_file(path)),
                          {"total_sf": float(total_area), "inplace_rent_annual": float(total_rent)}, "ai", None)


def mf_rent_roll_parsed(path: Path, *, gpr: int = 63000):
    """``ParsedRentRoll`` for ``write_mf_rent_roll`` as MetIQ reads it: the rows and the printed totals."""
    from avm.ingest.collateral import ParsedRentRoll
    from avm.ingest.readers import read_file

    write_mf_rent_roll(path, gpr=gpr)
    stated = {"total_sf": 4800.0, "market_rent_monthly": 5250.0, "inplace_rent_monthly": 4400.0,
              "occupied_count": 5.0, "gross_potential_rent_annual": float(gpr), "loss_to_lease_annual": 1200.0,
              "vacancy_at_market_annual": 9000.0}
    return ParsedRentRoll(fixture_rent_roll_entries(read_file(path)), stated, "ai", None)


def faithful_rent_roll(root: Path | None, body: bytes) -> dict:
    """Default model answer for a rent roll: an exact transcription of the uploaded fixture rent roll whose suite ids
    appear in the request, so tests that are not about the rent roll see a correct read."""
    from avm.ingest.readers import read_file

    text = body.decode()
    best = None
    for f in sorted((root / "collateral").rglob("*")) if root else ():
        if not f.is_file() or f.suffix.lower() not in (".xlsx", ".xlsm", ".csv"):
            continue
        try:
            entries = fixture_rent_roll_entries(read_file(f))
        except Exception:  # noqa: BLE001 - not a fixture rent roll
            continue
        if not entries:
            continue
        # a whole cell match counts double, so suite "100" is not found inside "210000" of another roll
        hits = sum(2 if (f"| {e.suite_id} |" in text or f": {e.suite_id} |" in text) else int(f"{e.suite_id}" in text)
                   for e in entries)
        if best is None or hits > best[0]:
            best = (hits, entries)
    if best is not None and best[0]:
        def cell(k, v):  # the response schema: every field a string except row_no
            if k == "row_no" or k == "status":
                return v
            return "" if v is None else (v.isoformat() if hasattr(v, "isoformat") else str(v))
        rows = [{k: cell(k, v) for k, v in e.model_dump().items()} for e in best[1]]
        return {"rows": rows, "stated": [], "tie_out": []}
    raise KeyError("extract_rent_roll: no canned answer and no matching uploaded rent roll")


def fake_factory(root: Path, backend: FakeBackend):
    backend.root = root
    store = FileExtractStore(root / "extracts")
    return lambda: MetIQProvider(backend, AiSettings(enabled=True, backend="fake", allow_document_text=True),
                                     extract_store=store, audit_dir=root / "mappings" / "_audit")


def office_backend(*, bad: bool = False, model_claims_ties: bool = True) -> FakeBackend:
    return FakeBackend({"extract_appraisal": appraisal_answer(),
                        "extract_statement": statement_answer(bad=bad, model_claims_ties=model_claims_ties)})
