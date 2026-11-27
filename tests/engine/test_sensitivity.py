"""B.13 sensitivities."""

from __future__ import annotations

import pytest

from avm.contracts import IndexBasis
from avm.engine import run as run_mod
from avm.engine import sensitivity


@pytest.fixture(scope="module")
def base(office_input):
    from avm.engine.run import no_deps
    from avm.engine.stubs import LeasedStubModule

    deps = no_deps(LeasedStubModule())
    return deps, run_mod.value_loan(office_input, deps)


def test_grid_center_equals_base(base):
    _, res = base
    s = res.sensitivities
    assert s.dcf_grid.values[2][2] == pytest.approx(res.dcf.value, rel=1e-12)
    assert s.dcf_grid.row_values[2] == res.dcf.discount_rate and s.dcf_grid.col_values[2] == res.dcf.exit_cap
    assert s.cap_grid.values[2][2] == pytest.approx(res.in_place.value, rel=1e-12)
    assert len(s.dcf_grid.values) == 5 and all(len(r) == 5 for r in s.dcf_grid.values)


def test_grid_monotone_in_rate_and_cap(base):
    _, res = base
    g = res.sensitivities.dcf_grid.values
    for i in range(5):
        for j in range(4):
            assert g[i][j] > g[i][j + 1]  # higher exit cap -> lower value
            assert g[j][i] > g[j + 1][i]  # higher discount rate -> lower value
    c = res.sensitivities.cap_grid.values
    for i in range(5):
        for j in range(4):
            assert c[i][j] < c[i][j + 1]  # more NOI -> higher value
            assert c[j][i] > c[j + 1][i]  # higher cap -> lower value


def test_tornado_reruns_engine(office_input, base, monkeypatch):
    deps, res = base
    rows = res.sensitivities.tornado
    assert [(r.driver, r.case) for r in rows] == [(d, c) for d, c, _ in sensitivity.TORNADO_CASES]
    # each row is a full engine re-run on a modified input
    calls = []
    real = run_mod.value_loan

    def spy(inp, deps=None, *, sensitivities=True, extend=None):
        calls.append(inp)
        assert sensitivities is False and extend == 0  # the base run's hold extension, pinned
        return real(inp, deps, sensitivities=False, extend=extend)

    monkeypatch.setattr(run_mod, "value_loan", spy)
    rows2 = sensitivity.tornado(office_input, res, deps)
    assert len(calls) == len(sensitivity.TORNADO_CASES)
    assert rows2 == rows
    mr_up = real(sensitivity.market_rent(office_input, 1.10), deps, sensitivities=False)
    row = next(r for r in rows if (r.driver, r.case) == ("market_rent", "+10%"))
    assert row.value_dcf == mr_up.dcf.value and row.delta_dcf == pytest.approx(mr_up.dcf.value - res.dcf.value)
    assert row.delta_dcf > 0
    gip = next(r for r in rows if r.driver == "in_place_escalation")
    assert gip.delta_dcf < 0  # removing in-place bumps lowers value
    # the transformed input really differs and the original is untouched
    assert calls[0].assumptions.unit_types["office"].market_rent.value == pytest.approx(32.0 * 0.9)
    assert office_input.assumptions.unit_types["office"].market_rent.value == 32.0


def test_index_alt_needs_index_fn(office_input, base):
    _, res = base
    assert res.sensitivities.index_alt == ()

    class FakeIdx:
        def __init__(self, v):
            self.value = v

    seen = []

    def fake_index(orig, series, as_of, cfg):
        seen.append((series.cut.description, cfg.basis.value))
        return FakeIdx(1.0)

    rows = sensitivity.index_alt(office_input, res, fake_index)
    # default basis mvi, series without MVI -> capital_return used: price_change is the only other basis row
    assert rows[0].label == "price_change basis" and seen[0][1] == "price_change" and rows[0].value == 1.0
    assert not any("NOI adjustment" in r.label for r in rows)  # property NOI adjustment removed
    assert len(rows) == 1 + len(office_input.ncreif.fallbacks[:2])
    # a series with MVI on the default mvi basis: capital_return and price_change are the labelled sensitivity rows
    mvi_inp = office_input.model_copy(update={"ncreif": office_input.ncreif.model_copy(
        update={"mvi": tuple(0.001 for _ in office_input.ncreif.quarters)})})
    labels = [r.label for r in sensitivity.index_alt(mvi_inp, res, fake_index)]
    assert labels[:2] == ["capital_return basis", "price_change basis"]
    # on a capital_return configuration the MVI shows as a sensitivity row instead
    cr_inp = mvi_inp.model_copy(update={"settings": mvi_inp.settings.model_copy(update={
        "index": mvi_inp.settings.index.model_copy(update={"basis": IndexBasis.CAPITAL_RETURN})})})
    labels = [r.label for r in sensitivity.index_alt(cr_inp, res, fake_index)]
    assert labels[:2] == ["price_change basis", "mvi basis"]
