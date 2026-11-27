"""Recovery source chain over statement shapes, end to end (ingest -> calibrate -> value).

The total-expense ratio tier: when the base-period statement does not break out
recoverable opex, ``r = trailing-year recoveries / total expenses excl. fee``,
``eff = r / occ`` on a pool of every fixed opex line, under the stated structure (base_year: implied stop, reset at rollover).  Every
fallback carries a source label and a V-IN-24 flag; no shape crashes or returns
zero recoveries silently.
"""

from __future__ import annotations

import pytest

from avm.contracts import LineCode, RecoverySource, RecoveryStructure
from avm.engine import recoveries
from avm.engine.run import value_loan
from avm.reporting import portfolio_csv
from tests.recovery.statement_shapes import LUMP, P0, P1, SHAPES, build, flags_false, normalized, period

TER = RecoverySource.TOTAL_EXPENSE_RATIO
REIMB = 192000.0  # the statement's trailing-year recoveries (golden), at 80% statement and 80% in-place occupancy

# shape -> (source, structure, V-IN-24 message fragments that must be present; () = no V-IN-24)
EXPECT: dict[str, tuple[RecoverySource, RecoveryStructure, tuple[str, ...]]] = {
    "golden": (RecoverySource.OPERATING_STATEMENT, RecoveryStructure.BASE_YEAR, ()),
    "a_lump_sum": (TER, RecoveryStructure.BASE_YEAR, ("from total_expense_ratio", "base_year on the total-expense ratio tier: implied stop",
                                                      "taken to include the fee")),
    "a2_total_opex_subtotal_only": (TER, RecoveryStructure.BASE_YEAR, ("only a total_opex subtotal", "split out",
                                                                       "from total_expense_ratio")),
    "b1_flags_blank_defaults": (RecoverySource.OPERATING_STATEMENT, RecoveryStructure.BASE_YEAR, ()),
    "b2_flags_all_false": (TER, RecoveryStructure.BASE_YEAR, ("from total_expense_ratio",)),
    "b3_no_default_codes": (TER, RecoveryStructure.BASE_YEAR, ("from total_expense_ratio",)),
    "c1_recoveries_missing": (RecoverySource.OPERATING_STATEMENT, RecoveryStructure.GROSS, ("history shows no recoveries",)),
    "c2_recoveries_zero": (RecoverySource.OPERATING_STATEMENT, RecoveryStructure.GROSS, ("history shows no recoveries",)),
    "c3_recoveries_negative": (RecoverySource.OPERATING_STATEMENT, RecoveryStructure.BASE_YEAR,
                               ("is negative; floored at 0", "efficiency 0 from operating_statement: pass-through share b = 0")),
    "c4_lump_sum_recoveries_missing": (RecoverySource.APPRAISAL, RecoveryStructure.BASE_YEAR,
                                       ("no expense_reimbursement line", "recoverable pool is 0")),
    "c5_lump_sum_recoveries_negative": (TER, RecoveryStructure.BASE_YEAR, ("is negative; floored at 0", "b = 0, recoveries 0")),
    "d_recoveries_above_expenses": (RecoverySource.OPERATING_STATEMENT, RecoveryStructure.BASE_YEAR, ("outside [0.0, 0.6]",)),
    "d2_lump_sum_recoveries_above_expenses": (TER, RecoveryStructure.BASE_YEAR, ("above 1.05 (clamped at 1.10)",)),
    "e_occupancy_blank": (RecoverySource.OPERATING_STATEMENT, RecoveryStructure.BASE_YEAR, ()),
    "e2_lump_sum_occupancy_blank": (TER, RecoveryStructure.BASE_YEAR, ("from total_expense_ratio",)),
    "e3_lump_sum_occupancy_zero": (TER, RecoveryStructure.BASE_YEAR, ("statement occupancy reported as 0: treated as missing",
                                                                       "from total_expense_ratio")),
    # no stated 12 months: the base period is the trailing 12 months the periods support (2026-11-23, user)
    "f1_monthly_only": (RecoverySource.OPERATING_STATEMENT, RecoveryStructure.BASE_YEAR, ("built from 12 periods",)),
    "f2_partial_year": (RecoverySource.OPERATING_STATEMENT, RecoveryStructure.BASE_YEAR, ("inferred (annualized)",)),
    "f3_lump_sum_partial_year": (TER, RecoveryStructure.BASE_YEAR, ("inferred (annualized)", "from total_expense_ratio")),
    "g_no_statement": (RecoverySource.APPRAISAL, RecoveryStructure.BASE_YEAR, ("from appraisal",)),
}


def _v24(flags) -> list[str]:
    """V-IN-24 (recovery source chain) and V-IN-45 (statement repaired at ingest) messages."""
    return [f.message for f in flags if f.rule_code in ("V-IN-24", "V-IN-45")]


def test_every_shape_has_an_expectation():
    assert set(EXPECT) == set(SHAPES)


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_shape_source_flag_and_no_silent_zero(tmp_path, shape):
    inp, flags = build(tmp_path, shape)
    src, struct, fragments = EXPECT[shape]
    assert inp.recovery.source is src and inp.recovery.structure is struct
    msgs = _v24(flags)
    for frag in fragments:
        assert any(frag in m for m in msgs), (frag, msgs)
    if not fragments:
        assert not msgs
    res = value_loan(inp, sensitivities=False)  # never crashes
    rec_ip = res.in_place.rev_components.get("recoveries", 0.0)
    rec_cf = sum(res.schedule.lines["recoveries"])
    if rec_ip <= 0 or rec_cf <= 0:  # a zero is allowed only with a V-IN-24 saying why
        assert msgs, f"{shape}: recoveries {rec_ip} / {rec_cf} with no V-IN-24"
    assert res.reconciliation.value > 0


@pytest.mark.parametrize("shape", ["a_lump_sum", "b2_flags_all_false", "b3_no_default_codes", "e2_lump_sum_occupancy_blank"])
def test_proxy_in_place_recoveries_equal_statement_recoveries(tmp_path, shape):
    """At statement occupancy = in-place occupancy (80%), in-place recoveries = the statement's trailing-year recoveries."""
    inp, _ = build(tmp_path, shape)
    res = value_loan(inp, sensitivities=False)
    assert res.in_place.occupancy == pytest.approx(inp.recovery.occ_hist)
    assert res.in_place.rev_components["recoveries"] == pytest.approx(REIMB, rel=1e-12)
    assert inp.recovery.reimb_hist == REIMB


@pytest.mark.parametrize("shape, pool", [("a_lump_sum", 640000.0), ("b2_flags_all_false", 640000.0), ("b3_no_default_codes", 640000.0)])
def test_proxy_pool_is_the_fitted_total_and_excludes_the_fee(tmp_path, shape, pool):
    inp, _ = build(tmp_path, shape)
    rc = inp.recovery
    assert rc.rec_opex_hist == pytest.approx(pool)
    assert recoveries.rec_opex_base(inp) == pytest.approx(rc.rec_opex_hist, abs=1e-6)  # same total in the engine
    assert rc.efficiency == pytest.approx(REIMB / (pool * 0.80))
    for ln in inp.opex_lines:
        assert ln.recoverable is (ln.pct_of_egi is None)
        assert (ln.code is LineCode.MANAGEMENT_FEE) is (ln.pct_of_egi is not None)
    # no fitted stop (base_year uses the implied B.5 stop), no gross-up, no history calibration on the proxy pool
    assert rc.base_stop is None and rc.stop_share is None and rc.gross_up_occupancy is None and rc.calibration_method is None
    assert "base_stop" not in rc.model_dump(mode="json")  # additive fields stay out of the JSON / hash


def _grid_delta(inp) -> float:
    from avm.contracts import Grid

    return Grid.build(inp.settings.frequency, inp.settings.hold_years, inp.analysis_start).delta


def _in_place_part(inp, lines, t: int) -> float:
    """B.5 base_year, in-place leases: b x MAX(0, RecOpex_t - Stop_0 x Delta) x occ_ip_t (b = 1 on the proxy tier)."""
    return max(0.0, lines["recoverable_opex"][t] - recoveries.base_stop(inp) * _grid_delta(inp)) * lines["occ_in_place"][t]


def test_proxy_keeps_base_year_with_implied_stop_and_reset(tmp_path):
    """Hand calc (fee 43,560 split out of the 683,560 lump): Stop_0 = 640,000 - 192,000 / 0.80 = 400,000; in place 240,000 x 0.80."""
    inp, flags = build(tmp_path, "a_lump_sum")
    assert inp.recovery.structure is RecoveryStructure.BASE_YEAR
    assert recoveries.base_stop(inp) == pytest.approx(640000.0 - REIMB / 0.80) == pytest.approx(400000.0)
    assert any("implied stop Stop_0 = total expenses x (1 - eff) = 400,000" in m for m in _v24(flags))
    res = value_loan(inp, sensitivities=False)
    assert res.in_place.rev_components["recoveries"] == pytest.approx((640000.0 - 400000.0) * 0.80)
    L = res.schedule.lines
    rolled = 0
    for t in range(len(L["recoveries"])):
        ip = _in_place_part(inp, L, t)
        if L["occ_rolled"][t] == 0:
            assert L["recoveries"][t] == pytest.approx(ip, rel=1e-12)
        else:  # rolled generations reset their stop to RecOpex at rollover: they add less than the in-place ratio would
            rolled += 1
            extra = L["recoveries"][t] - ip
            assert -1e-6 <= extra < L["recoverable_opex"][t] * L["occ_rolled"][t] * inp.recovery.efficiency
    assert rolled > 0


@pytest.mark.parametrize("extract, src", [("none", RecoverySource.ADMIN_DEFAULT), ("draft", RecoverySource.ADMIN_DEFAULT)])
def test_without_reviewed_appraisal(tmp_path, extract, src):
    inp, flags = build(tmp_path, "a_lump_sum", extract=extract)
    assert inp.recovery.source is TER  # the statement tier does not depend on the appraisal
    inp2, flags2 = build(tmp_path / "c4", "c4_lump_sum_recoveries_missing", extract=extract)
    assert inp2.recovery.source is src
    assert any("recoverable pool is 0" in m for m in _v24(flags2))


def test_no_statement_and_no_appraisal_fails_loudly(tmp_path):
    from avm.ingest.assemble import AssemblyError

    with pytest.raises(AssemblyError) as e:
        build(tmp_path, "g_no_statement", extract="none")
    assert any(f.rule_code == "V-IN-01" for f in e.value.flags)


def test_lump_statement_with_line_level_osar_uses_the_statement_ratio(tmp_path):
    """The OSAR efficiency would apply to a zero statement pool; the statement's own ratio comes first."""
    inp, flags = build(tmp_path, "a_lump_sum", osar=normalized(period(P1)))
    assert inp.recovery.source is TER
    assert value_loan(inp, sensitivities=False).in_place.rev_components["recoveries"] == pytest.approx(REIMB)


def test_osar_only_line_level_is_unchanged(tmp_path):
    inp, flags = build(tmp_path, "g_no_statement", osar=normalized(period(P1)))
    assert inp.recovery.source is RecoverySource.OSAR and recoveries.rec_opex_base(inp) == pytest.approx(600000.0)
    assert not _v24(flags)


def test_osar_only_lump_sum_uses_the_ratio(tmp_path):
    inp, _ = build(tmp_path, "g_no_statement", osar=normalized(period(P1, opex=LUMP)))
    assert inp.recovery.source is TER and inp.recovery.rec_opex_hist == pytest.approx(640000.0)


def test_appraisal_gross_up_is_warned_not_applied(tmp_path):
    inp, flags = build(tmp_path, "a_lump_sum", gross_up=0.95)
    assert inp.recovery.source is TER and inp.recovery.gross_up_occupancy is None
    assert any("gross-up to 95%; not applied on the total-expense ratio tier" in m for m in _v24(flags))


def test_portfolio_csv_counts_the_tier(tmp_path):
    inp, _ = build(tmp_path, "a_lump_sum")
    row = portfolio_csv.valuation_row(value_loan(inp, sensitivities=False))
    assert row.recovery_source == "total_expense_ratio"


def test_golden_statement_unchanged(tmp_path):
    """The golden statement (recoverable lines broken out) never reaches the new tier."""
    inp, flags = build(tmp_path, "golden")
    assert inp.recovery.source is RecoverySource.OPERATING_STATEMENT and inp.recovery.rec_opex_hist == pytest.approx(600000.0)
    assert not _v24(flags)


def test_total_opex_subtotal_only_becomes_a_lump_sum_line(tmp_path):
    """A statement with only a total_opex subtotal: the subtotal becomes one lump line (fee split out), never zero opex."""
    inp, flags = build(tmp_path, "a2_total_opex_subtotal_only")
    fixed = {ln.code: ln.statement_amount for ln in inp.opex_lines}
    assert fixed == {LineCode.OTHER_OPEX: pytest.approx(640000.0), LineCode.MANAGEMENT_FEE: pytest.approx(43560.0)}
    assert inp.recovery.source is TER and inp.recovery.rec_opex_hist == pytest.approx(640000.0)
    assert any("only a total_opex subtotal (683,560)" in m for m in _v24(flags))


def test_lump_sum_fee_is_split_out_not_double_counted(tmp_path):
    """No fee line + one lump: fee = mgmt_fee_pct x statement EGI is split out; the engine fee replaces it (not added)."""
    lump, _ = build(tmp_path / "lump", "a_lump_sum")
    broken, _ = build(tmp_path / "broken", "b3_no_default_codes")  # same numbers with the fee on its own line
    fee = 0.03 * (1_200_000 + 192_000 + 60_000)
    assert fee == pytest.approx(43560.0)
    amounts = {ln.code: ln.statement_amount for ln in lump.opex_lines}
    assert amounts[LineCode.OTHER_OPEX] == pytest.approx(683560.0 - fee) and amounts[LineCode.MANAGEMENT_FEE] == pytest.approx(fee)
    fee_line = next(ln for ln in lump.opex_lines if ln.code is LineCode.MANAGEMENT_FEE)
    assert fee_line.pct_of_egi == pytest.approx(0.03) and not fee_line.recoverable
    r1, r2 = value_loan(lump, sensitivities=False), value_loan(broken, sensitivities=False)
    assert r1.in_place.noi_in_place == pytest.approx(r2.in_place.noi_in_place)
    assert r1.reconciliation.value == pytest.approx(r2.reconciliation.value, rel=1e-9)


def test_fee_line_present_is_not_split(tmp_path):
    inp, flags = build(tmp_path, "b3_no_default_codes")
    assert not any("taken to include the fee" in m for m in _v24(flags))


def test_zero_statement_occupancy_is_missing_and_falls_back(tmp_path):
    """Line-level statement with occupancy 0: rent-roll occupancy (80%) is used, never 0 as a divisor."""
    inp, flags = build(tmp_path, None, rows=period(P1, occ="0") + period(P0, reimb=186000, occ="0"))
    assert inp.recovery.source is RecoverySource.OPERATING_STATEMENT and inp.recovery.occ_hist == pytest.approx(0.80)
    assert inp.base_period.occupancy == pytest.approx(0.80) and inp.recovery.efficiency == pytest.approx(0.40)
    assert any("statement occupancy reported as 0: treated as missing; occupancy 80.0%" in m for m in _v24(flags))
    assert value_loan(inp, sensitivities=False).in_place.rev_components["recoveries"] == pytest.approx(REIMB)


def test_osar_base_period_is_labelled_osar(tmp_path):
    inp, _ = build(tmp_path, "g_no_statement", osar=normalized(period(P1)))
    assert inp.recovery.source is RecoverySource.OSAR
    inp0, flags = build(tmp_path / "z", "g_no_statement", osar=normalized(period(P1, occ="0")))
    assert inp0.recovery.source is RecoverySource.OSAR and inp0.recovery.occ_hist == pytest.approx(0.80)
    assert any("statement occupancy reported as 0" in m for m in _v24(flags))


def test_data_center_net_proxy_keeps_net_and_excludes_power(tmp_path):
    """Data center (net, power pass-through) without recoverable flags: the tier applies as net (structure kept);
    the proxy pool leaves power and the fee out, as the engine pool does."""
    inp, flags = build(tmp_path, None, loan="datacenter_002", rows=flags_false("datacenter_002"))
    rc = inp.recovery
    assert rc.source is TER and rc.structure is RecoveryStructure.NET and rc.power_pass_through
    assert rc.rec_opex_hist == pytest.approx(1_200_000.0)  # taxes 400k + insurance 100k + R&M 300k + payroll 250k + G&A 150k
    assert rc.efficiency == pytest.approx(450_000.0 / (1_200_000.0 * 0.625))
    assert recoveries.rec_opex_base(inp) == pytest.approx(rc.rec_opex_hist)
    power = next(ln for ln in inp.opex_lines if ln.code is LineCode.POWER)
    assert not recoveries.is_recoverable(power, inp)
    msgs = _v24(flags)
    assert any("from total_expense_ratio" in m for m in msgs)
    assert not any("implied stop" in m or "recoverable pool is 0" in m for m in msgs)  # net: no stop; pool not 0
    res = value_loan(inp, sensitivities=False)
    assert res.in_place.rev_components["recoveries"] == pytest.approx(1_200_000.0 * res.in_place.occupancy * rc.efficiency)


def test_zero_efficiency_base_year_proxy_recovers_nothing(tmp_path):
    """Negative trailing recoveries on the base-year proxy: eff floored at 0, b = 0, no implied stop, recoveries 0."""
    inp, flags = build(tmp_path, "c5_lump_sum_recoveries_negative")
    rc = inp.recovery
    assert rc.source is TER and rc.structure is RecoveryStructure.BASE_YEAR and rc.efficiency == 0.0
    assert rc.stop_share == 0.0 and rc.base_stop is None
    msgs = _v24(flags)
    assert any("is negative; floored at 0" in m for m in msgs)
    assert any("efficiency 0 from total_expense_ratio: pass-through share b = 0, recoveries 0" in m for m in msgs)
    assert not any("implied stop Stop_0" in m for m in msgs)
    res = value_loan(inp, sensitivities=False)
    assert res.in_place.rev_components.get("recoveries", 0.0) == 0.0
    assert all(v == 0.0 for v in res.schedule.lines["recoveries"])


def _override(field: str, value) -> list[dict]:
    from datetime import date

    return [{"field": field, "value": value, "reason": "analyst review of the statement", "expires": date(2027, 12, 31),
             "author": "t", "created": date(2026, 10, 1)}]


def test_efficiency_override_on_a_proxy_loan(tmp_path):
    inp, _ = build(tmp_path, "a_lump_sum", overrides=_override("recovery.efficiency", 0.30))
    rc = inp.recovery
    assert rc.source is RecoverySource.OVERRIDE and rc.efficiency == 0.30 and rc.structure is RecoveryStructure.BASE_YEAR
    assert recoveries.rec_opex_base(inp) == pytest.approx(640000.0)  # the pool stays total expenses (fee split out)
    res = value_loan(inp, sensitivities=False)  # base_year without a fitted stop: (pool - pool x (1 - eff)) x occ = pool x eff x occ
    assert res.in_place.rev_components["recoveries"] == pytest.approx(640000.0 * 0.30 * res.in_place.occupancy)


def test_proxy_scales_with_projected_occupancy(tmp_path):
    """eff = trailing recoveries / (total expenses x trailing occupancy); recoveries scale with projected occupancy.

    Same statement (80% trailing occupancy), rent roll at 90%: eff and Stop_0 are unchanged, in-place recoveries
    rise by 0.90 / 0.80, and every period's in-place part is MAX(0, pool_t - Stop_0 x Delta) x occ_ip_t.
    """
    from tests.recovery.statement_shapes import rent_roll_90

    base, _ = build(tmp_path / "80", "a_lump_sum")
    up, _ = build(tmp_path / "90", "a_lump_sum", rent_roll=rent_roll_90())
    assert up.recovery.efficiency == base.recovery.efficiency == pytest.approx(REIMB / (640000.0 * 0.80))
    assert up.recovery.occ_hist == 0.80 and recoveries.base_stop(up) == pytest.approx(recoveries.base_stop(base))
    r80, r90 = value_loan(base, sensitivities=False), value_loan(up, sensitivities=False)
    assert r90.in_place.occupancy == pytest.approx(0.90)
    assert r90.in_place.rev_components["recoveries"] == pytest.approx(REIMB * 0.90 / 0.80)  # 216,000
    assert r90.in_place.rev_components["recoveries"] / r80.in_place.rev_components["recoveries"] == pytest.approx(0.90 / 0.80)
    L = r90.schedule.lines
    assert L["occ_in_place"][0] == pytest.approx(0.90) and L["occ_rolled"][0] == 0
    for t in range(len(L["recoveries"])):
        if L["occ_rolled"][t] == 0:
            assert L["recoveries"][t] == pytest.approx(_in_place_part(up, L, t), rel=1e-12)
    L80 = r80.schedule.lines
    assert L["recoveries"][0] / L80["recoveries"][0] == pytest.approx(L["occ_in_place"][0] / L80["occ_in_place"][0])
    assert L["recoveries"][0] / L80["recoveries"][0] == pytest.approx(0.90 / 0.80)


def test_zero_efficiency_line_level_recovers_nothing(tmp_path):
    """Same rule on the line-level tier: negative statement recoveries, eff floored at 0, b = 0, every period 0."""
    inp, flags = build(tmp_path, "c3_recoveries_negative")
    rc = inp.recovery
    assert rc.source is RecoverySource.OPERATING_STATEMENT and rc.structure is RecoveryStructure.BASE_YEAR
    assert rc.efficiency == 0.0 and rc.stop_share == 0.0 and rc.base_stop is None
    assert any("b = 0, recoveries 0" in m for m in _v24(flags))
    res = value_loan(inp, sensitivities=False)
    assert res.in_place.rev_components.get("recoveries", 0.0) == 0.0
    assert all(v == 0.0 for v in res.schedule.lines["recoveries"])


def test_zero_efficiency_rule_leaves_fitted_stops_and_net_alone():
    from avm.contracts import RecoveryCalibration
    from avm.ingest.calibration import zero_efficiency_rule

    by = RecoveryCalibration(structure=RecoveryStructure.BASE_YEAR, efficiency=0.0, source=RecoverySource.OPERATING_STATEMENT)
    assert zero_efficiency_rule(by)[0].stop_share == 0.0
    fitted = by.model_copy(update={"base_stop": 100.0, "stop_share": 0.9})
    assert zero_efficiency_rule(fitted) == (fitted, [])
    net = by.model_copy(update={"structure": RecoveryStructure.NET})
    assert zero_efficiency_rule(net) == (net, [])  # net: pool x occ x 0 is already 0
    pos = by.model_copy(update={"efficiency": 0.2})
    assert zero_efficiency_rule(pos) == (pos, [])
