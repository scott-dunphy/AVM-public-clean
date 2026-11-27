"""Floor-plan-first rent roll read for unit-mix property types (collateral.read_floor_plan)."""

from __future__ import annotations

from avm.ingest.collateral import SHEET_PAGE_ROWS, read_floor_plan
from avm.ingest.collateral import DocPage


def _row(t, units, occ, rent, n):
    return {"row_no": n, "suite_id": t, "unit_type": t, "status": "occupied", "unit_count": str(units),
            "occupied_units": str(occ), "rent_monthly": str(rent), "market_rent_monthly": str(rent + 50)}


class Reader:
    """Answers by how many tail pages it was given: ``answers[n]`` = (rows, stated unit total or None)."""

    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def table(self, kind, *, loan_id, pages, sha):
        n = len(pages)
        self.calls.append(n)
        rows, stated = self.answers[n]
        st = [] if stated is None else [{"figure": "unit_count", "value": str(stated), "page": 1, "quote": "x"}]
        return {"proposal": {"rows": rows, "stated": st, "tie_out": [], "dropped": {}}, "ai_run_id": f"r{n}"}


PAGES = tuple(DocPage(page_no=i, text=f"R{i}: page {i}") for i in range(1, 9))
A, B, C = _row("1x1", 40, 38, 1300, 1), _row("2x2", 30, 28, 1650, 2), _row("3x2", 10, 9, 2100, 3)


def test_summary_on_last_page_tying_to_stated_total_needs_one_read():
    ai = Reader({1: ([A, B, C], 80)})
    notes = []
    got = read_floor_plan(ai, PAGES, "sha", "L1", notes)
    assert ai.calls == [1] and len(got["proposal"]["rows"]) == 3
    assert "last 1 page" in notes[-1] and "80 units" in notes[-1]


def test_table_split_over_two_pages_is_read_together():
    # last page alone holds only the 3x2 plan; pages 7-8 together hold all three; page 6 adds nothing
    ai = Reader({1: ([C], None), 2: ([A, B, C], None), 3: ([A, B, C], None)})
    got = read_floor_plan(ai, PAGES, "sha", "L1", notes := [])
    assert ai.calls == [1, 2, 3]
    assert [r["unit_type"] for r in got["proposal"]["rows"]] == ["1x1", "2x2", "3x2"]
    assert "last 2 pages" in notes[-1]


def test_partial_page_not_accepted_without_confirmation():
    # a single page with part of the table and no stated total: not trusted; it keeps reading
    ai = Reader({1: ([A], None), 2: ([A, B], None), 3: ([A, B, C], 80)})
    got = read_floor_plan(ai, PAGES, "sha", "L1", [])
    assert ai.calls == [1, 2, 3] and len(got["proposal"]["rows"]) == 3


def test_no_summary_falls_back_to_full_read():
    unit_rows = [{"row_no": 1, "suite_id": "101", "unit_type": "1x1", "status": "occupied", "unit_count": "",
                  "occupied_units": "", "rent_monthly": "1300"}]
    ai = Reader({1: (unit_rows, None), 2: (unit_rows, None), 3: (unit_rows, None)})
    assert read_floor_plan(ai, PAGES, "sha", "L1", notes := []) is None
    assert "no floor-plan summary on the last pages" in notes[-1]


def test_spreadsheet_tail_is_blocks_of_rows():
    lines = "\n".join(f"R{i}: x" for i in range(1, 3 * SHEET_PAGE_ROWS + 20))
    seen = []

    class R(Reader):
        def table(self, kind, *, loan_id, pages, sha):
            seen.append(len(pages[0].text.splitlines()))
            return super().table(kind, loan_id=loan_id, pages=(pages[0],), sha=sha)

    ai = R({1: ([A, B, C], 80)})
    read_floor_plan(ai, (DocPage(page_no=1, text=lines),), "sha", "L1", [])
    assert seen == [SHEET_PAGE_ROWS]


def test_pdf_rent_roll_read_splits_a_truncated_chunk():
    """A dense PDF roll whose reply hits the output limit is read again as halves, down to single pages."""
    import io

    import pypdfium2 as pdfium

    from avm.ingest.collateral import _read_rent_roll_pdf

    doc = pdfium.PdfDocument.new()
    for _ in range(3):
        doc.new_page(612, 792)
    buf = io.BytesIO()
    doc.save(buf)
    pdf = buf.getvalue()

    class Reader:
        calls: list[int] = []

        def table(self, kind, *, loan_id, pages, sha, pdf=None):
            self.calls.append(len(pages))
            if len(pages) > 1:
                raise RuntimeError("anthropic request failed: response truncated at max_tokens")
            return {"proposal": {"rows": [{"row_no": 1, "suite_id": f"U{len(self.calls)}"}],
                                 "stated": [{"figure": "unit_count", "value": "3"}]}, "ai_run_id": f"r{len(self.calls)}"}

    r = Reader()
    notes: list[str] = []
    got = _read_rent_roll_pdf(r, pdf, 3, "s" * 64, "L", notes)
    assert r.calls == [3, 1, 2, 1, 1]
    assert [x["suite_id"] for x in got["proposal"]["rows"]] == ["U2", "U4", "U5"]
    assert "3 parts" in notes[-1]



def test_spreadsheet_parts_merge_by_unit_id_not_row_no(monkeypatch):
    """S13: a later part numbered its rows from 1 and its units were dropped on merge; header-context repeats count once."""
    import avm.ingest.collateral as c

    monkeypatch.setattr(c, "RR_CHUNK_ROWS", 3)
    monkeypatch.setattr(c, "RR_CONTEXT_ROWS", 2)
    lines = ["R1: Unit | Rent", "R2: 101 | 1000"] + [f"R{i}: {100 + i - 1} | 1000" for i in range(3, 10)]
    pages = (c.DocPage(page_no=1, text="\n".join(lines)),)

    class Reader:
        def table(self, kind, *, loan_id, pages, sha, pdf=None):
            units = [ln.split(":")[1].split("|")[0].strip() for ln in pages[0].text.splitlines()]
            rows = [{"row_no": i, "suite_id": u, "status": "occupied"} for i, u in enumerate(units, 1) if u != "Unit"]
            return {"proposal": {"rows": rows, "stated": []}, "ai_run_id": "r"}

    got = c.read_rent_roll(Reader(), pages, "s" * 64, "L", [])
    ids = [r["suite_id"] for r in got["proposal"]["rows"]]
    assert ids == ["101", "102", "103", "104", "105", "106", "107", "108"]
    assert [r["row_no"] for r in got["proposal"]["rows"]] == list(range(1, 9))


def test_unit_mix_read_returns_the_mix_not_units():
    """No printed floor-plan summary: one whole-roll read returns the unit mix only."""
    from avm.ingest.collateral import DocPage, read_unit_mix

    class Reader:
        kinds: list[str] = []

        def table(self, kind, *, loan_id, pages, sha, pdf=None):
            self.kinds.append(kind)
            return {"proposal": {"rows": [
                {"row_no": 1, "suite_id": "1x1", "unit_type": "1x1", "unit_count": "40", "occupied_units": "38",
                 "rent_monthly": "47500", "market_rent_monthly": "52000", "status": "occupied"},
                {"row_no": 2, "suite_id": "2x2", "unit_type": "2x2", "unit_count": "32", "occupied_units": "30",
                 "rent_monthly": "48000", "market_rent_monthly": "54400", "status": "occupied"}],
                "stated": [{"figure": "unit_count", "value": "72"}],
                "tie_out": [{"check": "unit_count", "stated": "72", "recomputed": "72", "ties": True, "note": ""}]},
                "ai_run_id": "r"}

    r, notes = Reader(), []
    got = read_unit_mix(r, (DocPage(page_no=1, text="R1: ..."),), "s" * 64, "L", notes)
    assert r.kinds == ["rent_roll_mix"] and len(got["proposal"]["rows"]) == 2
    assert "unit mix from the whole roll" in notes[-1]
    one = got["proposal"]["rows"][0]  # totals from the model, averages from the program
    assert (one["rent_monthly"], one["market_rent_monthly"]) == (1250.0, 1300.0)


def test_rejected_unit_mix_read_falls_back():
    from avm.ingest.collateral import DocPage, read_unit_mix

    class Reader:
        def table(self, *a, **k):
            raise RuntimeError("ProposalRejected: rows[5]: empty suite_id")

    notes: list[str] = []
    assert read_unit_mix(Reader(), (DocPage(page_no=1, text="x"),), "s" * 64, "L", notes) is None
    assert "read unit by unit" in notes[-1]


def test_non_revenue_units_set_aside_for_unit_mix_types():
    """Management / super units: out of the rentable mix (no rent, no lease-up); the printed totals still tie."""
    from avm.contracts.prepare import RentRollEntry
    from avm.ingest.collateral import ParsedRentRoll, rent_roll_checks, set_aside_non_revenue

    mix = [RentRollEntry(row_no=1, status="occupied", suite_id="1x1", unit_count=100, occupied_units=90,
                         non_revenue_units=2, rent_monthly=1000, market_rent_monthly=1100),
           RentRollEntry(row_no=2, status="occupied", suite_id="2x2", unit_count=50, occupied_units=48,
                         rent_monthly=1500, market_rent_monthly=1600)]
    kept, n = set_aside_non_revenue(mix, unit_kernel=True)
    assert n == 2 and kept[0].unit_count == 98 and kept[0].occupied_units == 90
    p = ParsedRentRoll(kept, {"unit_count": 150, "occupied_count": 140, "non_revenue_count": 2}, "ai", None, non_revenue=n)
    checks = {c.check: c for c in rent_roll_checks(p, "rr")}
    assert checks["unit_count"].recomputed == 150 and checks["non_revenue_count"].recomputed == 2
    # the roll counts its 2 staff units as occupied (138 + 2 = 140): ties, with a note
    assert checks["occupied_count"].recomputed == 140 and "non-revenue" in checks["occupied_count"].note

    units = [RentRollEntry(row_no=1, status="occupied", suite_id="101", rent_monthly=1000),
             RentRollEntry(row_no=2, status="non_revenue", suite_id="102", tenant_name="MANAGEMENT")]
    kept, n = set_aside_non_revenue(units, unit_kernel=True)
    assert n == 1 and [e.suite_id for e in kept] == ["101"]
    kept, n = set_aside_non_revenue(units, unit_kernel=False)  # office / retail: stays, as vacant
    assert n == 0 and kept[1].status == "vacant"


def test_non_apartment_units_counted_out_of_the_printed_total():
    """Parking / commercial units are not in the mix; the printed unit total still ties, occupancy is not compared."""
    from avm.contracts.prepare import RentRollEntry
    from avm.ingest.collateral import ParsedRentRoll, rent_roll_checks

    mix = [RentRollEntry(row_no=1, status="occupied", suite_id="1x1", unit_count=488, occupied_units=476,
                         rent_monthly=1600)]
    p = ParsedRentRoll(mix, {"unit_count": 765, "other_units_count": 275, "occupied_count": 748}, "ai", None,
                       non_revenue=2)
    checks = {c.check: c for c in rent_roll_checks(p, "rr")}
    assert checks["unit_count"].ties and checks["other_units_count"].ties
    assert checks["occupied_count"].ties is None and "non-apartment" in checks["occupied_count"].note


def test_same_type_written_two_ways_is_one_group():
    from avm.ingest.collateral import merge_same_types

    rows = [{"suite_id": "3", "unit_count": "239", "occupied_units": "238", "rent_monthly": "355508.98", "status": "occupied"},
            {"suite_id": "3.0", "unit_count": "2", "occupied_units": "2", "rent_monthly": "3315.88", "status": "occupied"},
            {"suite_id": "4", "unit_count": "155", "occupied_units": "154", "rent_monthly": "273101.08", "status": "occupied"}]
    out = merge_same_types(rows)
    assert len(out) == 2 and float(out[0]["unit_count"]) == 241 and abs(float(out[0]["rent_monthly"]) - 358824.86) < 0.01


def test_partial_unit_mix_read_is_read_again_then_flagged():
    """A reply with no printed totals and no checks (a read that stopped early) gets one fresh read."""
    from avm.ingest.collateral import read_unit_mix

    class R:
        def __init__(self):
            self.keys = []

        def table(self, kind, **kw):
            self.keys.append(kw["sha"])
            return {"proposal": {"rows": [{"row_no": 1, "status": "occupied", "suite_id": "2", "unit_count": "62",
                                           "occupied_units": "57", "rent_monthly": "77863.79"}],
                                 "stated": [], "tie_out": []}, "ai_run_id": "r"}

    r = R()
    notes: list[str] = []
    got = read_unit_mix(r, (), "abc", "L1", notes)
    assert len(set(r.keys)) == 2 and got is not None and got["incomplete"]


def test_page_tallies_added_up_against_the_groups():
    from avm.ingest.collateral import page_tally_checks

    groups = [{"unit_count": "62", "occupied_units": "57", "rent_monthly": "77863.79"},
              {"unit_count": "241", "occupied_units": "240", "rent_monthly": "358824.86"}]
    pages = [{"page": 1, "units": "150", "occupied": "147", "rent_monthly": "200000.00"},
             {"page": 2, "units": "152", "occupied": "150", "rent_monthly": "236688.65"}]  # one unit short
    got = {c: (a, b) for c, a, b in page_tally_checks(pages, groups)}
    assert got["page_tally_units"] == (302, 303) and got["page_tally_occupied"] == (297, 297)
    assert page_tally_checks([], groups) == []


def test_count_gap_gets_one_reconcile_read_and_the_consistent_read_wins():
    from avm.ingest.collateral import read_unit_mix

    def reply(units_pages):
        return {"proposal": {"rows": [{"row_no": 1, "status": "occupied", "suite_id": "1x1", "unit_count": "10",
                                       "occupied_units": "9", "rent_monthly": "9000"}],
                             "stated": [], "page_tallies": [{"page": 1, "units": units_pages, "occupied": "9",
                                                             "rent_monthly": "9000"}],
                             "tie_out": [{"check": "unit_count", "stated": "", "recomputed": "10", "ties": True,
                                          "note": ""}]}, "ai_run_id": "r"}

    class R:
        def __init__(self):
            self.n = 0

        def table(self, kind, **kw):
            self.n += 1
            return reply("11" if self.n == 1 else "10")  # the first read's pages count one unit more

    r = R()
    notes: list[str] = []
    got = read_unit_mix(r, (), "abc", "L1", notes)
    assert r.n == 2 and all(abs(a - b) < 0.5 for _, a, b in got["tally"]) and any("is used" in n for n in notes)


def test_spreadsheet_parts_keep_a_unit_id_listed_twice_in_one_part():
    from avm.ingest import collateral as col
    from avm.ingest.collateral import DocPage, read_rent_roll

    class R:
        def __init__(self):
            self.k = 0

        def table(self, kind, **kw):
            self.k += 1
            rows = ([{"row_no": 1, "suite_id": "101", "status": "occupied"}, {"row_no": 2, "suite_id": "101", "status": "occupied"}]
                    if self.k == 1 else
                    [{"row_no": 1, "suite_id": "101", "status": "occupied"}, {"row_no": 2, "suite_id": "102", "status": "vacant"}])
            return {"proposal": {"rows": rows, "stated": [], "tie_out": []}, "ai_run_id": f"r{self.k}"}

    # the second part's 101 is the one printed in the context lines repeated at its head, so it is dropped
    text = "\n".join(["101 Res A 700"] + [f"line {i}" for i in range(1, col.RR_CHUNK_ROWS + col.RR_CONTEXT_ROWS + 10)])
    got = read_rent_roll(R(), (DocPage(page_no=1, text=text),), "sha", "L1", [])
    assert [r["suite_id"] for r in got["proposal"]["rows"]] == ["101", "101", "102"]
