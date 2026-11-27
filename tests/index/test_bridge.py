"""B.12 value bridge (WP3)."""

from __future__ import annotations

import random

import pytest

from avm.contracts import BridgeMode, InPlaceResult
from avm.engine.bridge import LABELS_FULL, build, round_half_away
from avm.engine.indexing import dcap_ncreif
from tests.conftest import GOLDEN_DIR, GOLDEN_LOANS, read_json, read_yaml
from tests.index.helpers import AS_OF, golden_origination, golden_series, make_in_place, make_orig

N_STATES = 500


def random_case(rng: random.Random):
    q = rng.uniform(5_000, 500_000)
    occ0 = rng.uniform(0.3, 1.0)
    rev0 = rng.uniform(5, 80)
    rr = occ0 * q * rev0
    other0 = rng.uniform(0, 0.1) * rr
    opex0 = rng.uniform(0.2, 0.6) * (rr + other0)
    noi0 = rr + other0 - opex0
    cap0 = rng.uniform(0.04, 0.10)
    v0 = noi0 / cap0
    # components need not tie to NOI_0 exactly
    noi0_reported = noi0 * rng.uniform(0.97, 1.03)
    orig = make_orig(value=v0, noi=noi0_reported, occupancy=occ0, quantity=q, rr=rr, other=other0, opex=opex0)
    occ1 = rng.uniform(0.3, 1.0)
    other1 = rng.uniform(0, 0.1) * rr
    rev1 = occ1 * q * rng.uniform(5, 80) + other1
    cl = rev1 * rng.uniform(0, 0.03)
    fee = rev1 * rng.uniform(0.02, 0.05)
    fixed = rng.uniform(0.15, 0.5) * rev1
    ip = make_in_place(rev=rev1, cl=cl, fee=fee, fixed=fixed, other=other1, occupancy=occ1, quantity=q)
    v = ip.noi_in_place / rng.uniform(0.04, 0.10)
    dcap = rng.uniform(-0.01, 0.01)
    return orig, ip, v, dcap


def test_sums_exactly_unrounded():
    rng = random.Random(20261119)
    for _ in range(N_STATES):
        orig, ip, v, dcap = random_case(rng)
        b = build(orig, ip, v, dcap, appreciation=1.02)
        assert b.mode is BridgeMode.FULL
        total = sum(s.amount for s in b.steps)
        assert abs(total - (v - orig.value.value)) <= 1e-6 * abs(v)
        assert b.steps[-1].cumulative == pytest.approx(v - orig.value.value, rel=1e-9, abs=1e-6)


def test_sums_exactly_rounded():
    rng = random.Random(7)
    for _ in range(N_STATES):
        orig, ip, v, dcap = random_case(rng)
        b = build(orig, ip, v, dcap)
        assert all(s.amount_rounded == int(s.amount_rounded) for s in b.steps)
        assert int(sum(s.amount_rounded for s in b.steps)) == int(round_half_away(v)) - int(round_half_away(orig.value.value))
        assert b.check == 0.0
        assert all(s.amount_rounded == round_half_away(s.amount) for s in b.steps[:-1])


def test_residual_equals_analytic_cap_step():
    rng = random.Random(11)
    for _ in range(50):
        orig, ip, v, dcap = random_case(rng)
        b = build(orig, ip, v, dcap)
        s1 = b.state1
        noi_comp = s1.occ * s1.quantity * s1.rev_occ + s1.other - s1.opex
        analytic = noi_comp / s1.cap - noi_comp / (b.state0.cap + dcap)
        assert b.steps[5].amount == pytest.approx(analytic, abs=1e-6 * abs(v))
    # an in-place NOI that does not tie to its components trips the assertion
    orig, ip, v, dcap = random_case(random.Random(3))
    bad = ip.model_copy(update={"noi_in_place": ip.noi_in_place * 1.01})
    with pytest.raises(ValueError, match="analytic"):
        build(orig, bad, v, dcap)


def test_collapsed_mode_without_components():
    orig = make_orig(rr=None)
    ip = make_in_place()
    v = 11_000_000.0
    b = build(orig, ip, v, 0.001)
    assert b.mode is BridgeMode.NOI_COLLAPSED
    assert [s.label for s in b.steps] == ["NOI change", LABELS_FULL[4], LABELS_FULL[5]]
    cap0 = orig.noi.value / orig.value.value
    assert b.steps[0].amount == pytest.approx(ip.noi_in_place / cap0 - orig.value.value)
    assert b.steps[1].amount == pytest.approx(ip.noi_in_place / (cap0 + 0.001) - ip.noi_in_place / cap0)
    assert sum(s.amount for s in b.steps) == pytest.approx(v - orig.value.value, abs=1e-6)
    assert b.check == 0.0 and b.state0 is None
    # zero occupancy at either end also collapses
    assert build(make_orig(), make_in_place(occupancy=0.0), v, 0.0).mode is BridgeMode.NOI_COLLAPSED


def test_two_step_mode_on_negative_noi():
    v0 = 10_000_000.0
    for orig, ip, dcap in (
        (make_orig(noi=-1.0), make_in_place(), 0.0),
        (make_orig(), make_in_place(fixed=2_000_000.0), 0.0),
        (make_orig(), make_in_place(), -0.2),  # cap0 + dcap <= 0
    ):
        v = 9_000_000.0
        b = build(orig, ip, v, dcap, appreciation=1.03)
        assert b.mode is BridgeMode.TWO_STEP
        assert [s.label for s in b.steps] == ["Market appreciation", LABELS_FULL[5]]
        assert b.steps[0].amount == pytest.approx(v0 * 0.03)
        assert b.steps[1].amount == pytest.approx(v - v0 - v0 * 0.03)
        assert b.check == 0.0
    b = build(make_orig(noi=-1.0), make_in_place(), 9_000_000.0, 0.0)
    assert b.steps[0].amount == 0.0  # no index result: A = 1


def test_step_order_fixed():
    b = build(make_orig(), make_in_place(), 11_000_000.0, 0.0005)
    assert [s.n for s in b.steps] == [1, 2, 3, 4, 5, 6]
    assert [s.label for s in b.steps] == list(LABELS_FULL)
    # each step changes exactly one argument (sequential substitution) -> zero when that argument is unchanged
    orig = make_orig(occupancy=0.85, other=60_000.0, opex=510_000.0)  # components tie to NOI_0 = 650,000
    ip = make_in_place(occupancy=0.85, other=60_000.0)
    b2 = build(orig, ip, 11_000_000.0, 0.0)
    assert b2.steps[0].amount == pytest.approx(0.0, abs=1e-6)  # occupancy unchanged
    assert b2.steps[2].amount == pytest.approx(0.0, abs=1e-6)  # other income unchanged
    assert b2.steps[4].amount == pytest.approx(0.0, abs=1e-6)  # no market cap move
    # non-tying appraisal components: F(state0) != V_0 and the gap lands in step 1, sum still exact
    b3 = build(make_orig(occupancy=0.85, other=60_000.0, opex=500_000.0), ip, 11_000_000.0, 0.0)
    assert b3.steps[0].amount == pytest.approx(10_000 / 0.065, rel=1e-9)
    assert b3.check == 0.0 and sum(x.amount for x in b3.steps) == pytest.approx(1_000_000.0)


def test_office_matches_sample_result(office_engine_input):
    s = read_json(GOLDEN_DIR / "office_001" / "sample_result.json")
    ip = InPlaceResult.model_validate(s["in_place"])
    exp = s["bridge"]
    b = build(office_engine_input.origination, ip, s["reconciliation"]["value"], exp["dcap_ncreif"], appreciation=s["indexing"]["A"])
    assert b.mode.value == exp["mode"]
    for got, e in zip(b.steps, exp["steps"], strict=True):
        assert got.label == e["label"]
        assert got.amount == pytest.approx(e["amount"], rel=1e-9, abs=1e-6)
        assert got.amount_rounded == e["amount_rounded"]
        assert got.cumulative == pytest.approx(e["cumulative"], rel=1e-9, abs=1e-6)
    for st in ("state0", "state1"):
        for k, val in exp[st].items():
            assert getattr(getattr(b, st), k) == pytest.approx(val, rel=1e-12), (st, k)
    assert b.check == 0.0


def test_quantity_unit_cancels():
    """Q switches with rev_occ (step 2), so the appraisal's quantity unit never moves a step."""
    ip = make_in_place()
    a = build(make_orig(quantity=50_000.0), ip, 11_000_000.0, 0.0005)
    b = build(make_orig(quantity=50_000.0 * 20), ip, 11_000_000.0, 0.0005)
    for x, y in zip(a.steps, b.steps, strict=True):
        assert x.amount == pytest.approx(y.amount, rel=1e-12, abs=1e-6)


def test_round_half_away_ties():
    assert round_half_away(0.5) == 1.0 and round_half_away(-0.5) == -1.0
    assert round_half_away(2.5) == 3.0 and round_half_away(-2.5) == -3.0
    assert round_half_away(1.4999) == 1.0 and round_half_away(0.0) == 0.0


@pytest.mark.parametrize("loan", GOLDEN_LOANS)
def test_golden_bridges_full_and_exact(loan):
    """Every golden's hand-calculated in-place block ties, so the full bridge builds and sums."""
    hc = read_json(GOLDEN_DIR / loan / "expected_hand_calc.json")
    h = hc["in_place"]
    q = float(read_yaml(GOLDEN_DIR / loan / "property.yaml")["nra_sf"])
    ip = InPlaceResult(
        rev_components=h["rev_components"], rev_in_place=h["rev_in_place"], credit_loss=h["credit_loss"],
        management_fee=h["management_fee"], fixed_opex=h["fixed_opex"], noi_in_place=h["noi_in_place"],
        noi_t12=h["noi_t12"], cap_rate=h["cap_rate"], cap_source="library", value=h["value"],
        occupancy=hc["occupancy"], quantity=q, other_income_base=h["rev_components"].get("other_income_base", 0.0),
    )  # fmt: skip
    orig = golden_origination(loan)
    series = golden_series(loan)
    v = 0.5 * (h["value"] + hc["indexing"]["value"])
    b = build(orig, ip, v, dcap_ncreif(series, orig.date, AS_OF), appreciation=hc["indexing"]["A"])
    assert b.mode is BridgeMode.FULL
    assert sum(s.amount for s in b.steps) == pytest.approx(v - orig.value.value, abs=1e-6 * v)
    assert b.check == 0.0
