"""A rent-roll read cut at the output limit is read again as halves (review 2026-11-25): each half is sent with the
chunk's header rows, so both start with the header, and no unit is kept twice."""

from __future__ import annotations

from avm.ingest import collateral as col

HEADER = [f"U{i}" for i in range(1, col.RR_CONTEXT_ROWS + 1)]


class _Recording:
    """Answers the rows it is sent; a request with more than ``limit`` rows is cut at the output limit.  Records the
    unit ids of every request it answers."""

    def __init__(self, limit):
        self.limit, self.answered = limit, []

    def table(self, kind, *, loan_id, pages, sha):
        ids = [ln.split(": ", 1)[1].split(" |")[0] for p in pages for ln in p.text.splitlines() if ln.startswith("R")]
        if len(ids) > self.limit:
            raise RuntimeError("response truncated at max_tokens (128000)")
        self.answered.append(ids)
        out = [{"row_no": i, "suite_id": u, "status": "occupied"} for i, u in enumerate(ids, start=1)]
        return {"proposal": {"rows": out, "stated": [], "tie_out": [], "dropped": {}}, "ai_run_id": f"run{len(self.answered)}"}


def _pages(n):
    return (col.DocPage(page_no=1, text="\n".join(f"R{i}: U{i} | 100" for i in range(1, n + 1))),)


def test_both_halves_of_a_chunk_cut_at_the_limit_start_with_the_header():
    n = col.RR_CHUNK_ROWS + col.RR_CONTEXT_ROWS + 100
    ai = _Recording(limit=400)
    notes: list[str] = []
    got = col.read_rent_roll(ai, _pages(n), "sha", "L1", notes)
    assert ai.answered, "the reads were answered"
    for sent in ai.answered:
        assert sent[:len(HEADER)] == HEADER, "every read that was answered starts with the header"
    ids = [r["suite_id"] for r in got["proposal"]["rows"]]
    assert ids == [f"U{i}" for i in range(1, n + 1)]  # every unit once, in order


def test_both_halves_of_a_single_read_cut_at_the_limit_start_with_the_header_and_no_unit_repeats():
    n = 300
    ai = _Recording(limit=150)
    notes: list[str] = []
    got = col.read_rent_roll(ai, _pages(n), "sha", "L1", notes)
    assert len(ai.answered) >= 2  # cut more than once: every answered read still starts with the header
    assert all(sent[:len(HEADER)] == HEADER for sent in ai.answered)
    ids = [r["suite_id"] for r in got["proposal"]["rows"]]
    assert ids == [f"U{i}" for i in range(1, n + 1)]


def test_the_halved_read_of_a_single_read_keeps_the_header_rows_out_of_the_second_half_only_as_repeats():
    """The second half repeats the header, so its header units are dropped as context repeats and noted."""
    ai = _Recording(limit=150)
    notes: list[str] = []
    col.read_rent_roll(ai, _pages(300), "sha", "L1", notes)
    assert any("repeats of the context lines" in n for n in notes)


def test_a_short_read_cut_at_the_limit_is_still_halved_as_before():
    """A read of a few rows (no more than the header) that is cut at the limit is halved as the rows are, not failed."""
    ai = _Recording(limit=1)
    notes: list[str] = []
    got = col.read_rent_roll(ai, _pages(3), "sha", "L1", notes)
    assert [r["suite_id"] for r in got["proposal"]["rows"]] == ["U1", "U2", "U3"]
