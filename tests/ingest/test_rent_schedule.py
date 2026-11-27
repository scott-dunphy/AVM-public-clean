"""Printed rent schedules on the rent roll (2026-11-23)."""

from datetime import date

from avm.contracts import RentBasis, RentRollRow, RentSchedule
from avm.ingest.rent_roll import apply_schedule

AS_OF = date(2026, 10, 31)


def _row(**k) -> RentRollRow:
    d = dict(suite_id="1", tenant_name="T", area_sf=10000, rent_psf=10.0, rent_basis=RentBasis.PSF_YEAR,
             lease_start=date(2024, 1, 1), lease_exp=date(2030, 12, 31), unit_type="warehouse")
    d.update(k)
    return RentRollRow(**d)


def _sched(steps, through=()):
    return RentSchedule.model_validate({"steps": steps, "lease_through": list(through)})


def _st(start, amt, status="explicit", suite="1"):
    return {"suite_id": suite, "kind": "rent", "start": start, "amount": amt, "basis": "psf_year", "status": status}


def test_explicit_schedule_applies_and_ties():
    a = apply_schedule([_row()], _sched([_st("2026-01-01", 10.0), _st("2027-01-01", 10.5), _st("2028-01-01", 11.0)]), AS_OF)
    assert a.rent_steps["1"] == ((AS_OF, 100000.0), (date(2027, 1, 1), 105000.0), (date(2028, 1, 1), 110000.0))


def test_ambiguous_step_keeps_the_default_for_the_whole_suite():
    a = apply_schedule([_row()], _sched([_st("2026-01-01", 10.0), _st("2027-01-01", 10.5, "ambiguous")]), AS_OF)
    assert a.rent_steps == {} and any("ambiguous" in w and "not used" in w for w in a.warnings)


def test_untied_schedule_uses_the_roll():
    a = apply_schedule([_row()], _sched([_st("2026-01-01", 12.0), _st("2027-01-01", 12.5)]), AS_OF)
    assert a.rent_steps == {} and any("does not tie" in w for w in a.warnings)


def test_lease_through_extends_and_ambiguous_does_not():
    a = apply_schedule([_row()], _sched([], [{"suite_id": "1", "through": "2033-12-31"}]), AS_OF)
    assert a.rows[0].lease_exp == date(2033, 12, 31)
    b = apply_schedule([_row()], _sched([], [{"suite_id": "1", "through": "2033-12-31", "status": "ambiguous"}]), AS_OF)
    assert b.rows[0].lease_exp == date(2030, 12, 31)


def _rst(start, amt, code, end=None, kind="recovery", basis="total_year"):
    d = {"suite_id": "1", "kind": kind, "start": start, "amount": amt, "basis": basis, "code": code}
    return d | ({"end": end} if end else {})


def test_a_code_that_ends_stops_billing_and_its_successor_alone_follows():
    rows = [_row(rent_psf=None, rent_basis=RentBasis.TOTAL_MONTH, lease_exp=date(2033, 12, 31))]
    rows[0] = rows[0].model_copy(update={"rent_psf": 10000.0})
    a = apply_schedule(rows, _sched([
        _rst("2026-01-01", 10000, "OBR", "2028-12-31", kind="rent", basis="total_month"),
        _rst("2029-01-01", 12000, "RNT", kind="rent", basis="total_month")]), AS_OF)
    assert a.rent_steps["1"] == ((AS_OF, 120000.0), (date(2029, 1, 1), 144000.0))


def test_recovery_codes_step_separately_and_need_a_charge_in_force():
    a = apply_schedule([_row()], _sched([_rst("2026-01-01", 5000, "CAM"), _rst("2027-01-01", 6000, "CAM"),
                                         _rst("2026-06-01", 2000, "RET"), _rst("2027-06-01", 2500, "RET")]), AS_OF)
    assert a.recovery_steps["1"] == ((AS_OF, 7000.0), (date(2027, 1, 1), 8000.0), (date(2027, 6, 1), 8500.0))
    b = apply_schedule([_row()], _sched([_rst("2027-01-01", 6000, "CAM"), _rst("2028-01-01", 6500, "CAM")]), AS_OF)
    assert b.recovery_steps == {} and any("no recovery charge in force" in w for w in b.recovery_warnings)
    c = apply_schedule([_row()], _sched([_rst("2026-01-01", 5000, "CAM")]), AS_OF)  # one current charge: billed only
    assert c.recovery_steps == {}


def test_taxes_recovered_on_their_own_keep_computed_recoveries(tmp_path, monkeypatch):
    from avm.ingest import assemble as asm
    from tests.reporting import test_workbook_parity as tw

    orig = asm.apply_overrides

    def with_pt(parts, ovs):
        p = orig(parts, ovs)
        return p._replace(recovery=p.recovery.model_copy(update={"pass_through": {"real_estate_taxes": 0.9}})) \
            if hasattr(p, "_replace") else type(p)(**{**p.__dict__, "recovery": p.recovery.model_copy(
                update={"pass_through": {"real_estate_taxes": 0.9}})})

    monkeypatch.setattr(asm, "apply_overrides", with_pt)
    inp = tw._scheduled(tmp_path, monkeypatch, tw._SCHED + tw._REC)
    assert not any(t.recovery_steps for t in inp.tenants)
    assert any(c.rent_steps for c in inp.cohorts)


def test_an_ambiguous_rent_schedule_drops_its_lease_end_too():
    """2026-11-24: two interleaved rent series marked ambiguous, with an explicit lease
    end read from the same block; the suite keeps its printed expiry and default rent."""
    a = apply_schedule([_row()], _sched([_st("2026-01-01", 10.0), _st("2027-01-01", 10.5, "ambiguous")],
                                        [{"suite_id": "1", "through": "2037-10-31"}]), AS_OF)
    assert a.rows[0].lease_exp == date(2030, 12, 31) and a.rent_steps == {}
    assert any("lease end 2037-10-31 not used" in w for w in a.warnings)


def test_a_suite_on_two_rows_keeps_the_default():
    rows = [_row(), _row()]
    a = apply_schedule(rows, _sched([_st("2026-01-01", 10.0), _st("2027-01-01", 10.5)],
                                    [{"suite_id": "1", "through": "2037-10-31"}]), AS_OF)
    assert a.rent_steps == {} and all(r.lease_exp == date(2030, 12, 31) for r in a.rows)
    assert any("is on 2 rent-roll rows" in w for w in a.warnings)
    assert not any("rent from its printed schedule" in w for w in a.warnings)


def test_recovery_notes_are_kept_apart_from_rent_notes():
    a = apply_schedule([_row()], _sched([_rst("2026-01-01", 5000, "CAM"), _rst("2027-01-01", 6000, "CAM")]), AS_OF)
    assert a.recovery_steps and any("recoveries from its printed schedule" in w for w in a.recovery_warnings)
    assert not any("recover" in w for w in a.warnings)


def test_the_charge_in_force_is_the_first_step_not_one_before_the_analysis_start():
    from avm.contracts import RentStep, TenantTerms
    from avm.engine.tenant_recoveries import fixed_in_force

    tn = TenantTerms.model_construct(tenant="T", suite_ids=("1",), area=1000.0, starts_later=False,
                                     recovery_steps=(RentStep(start_month=0, annual_rent=5000.0, start=date(2026, 9, 30)),
                                                     RentStep(start_month=0, annual_rent=6000.0, start=date(2026, 10, 1)),
                                                     RentStep(start_month=12, annual_rent=6500.0)))
    assert fixed_in_force(tn) == 5000.0


def test_printed_bills_above_the_statement_recoveries_leave_the_rest_uncalibrated(tmp_path, monkeypatch):
    """Code review 2026-11-24: the scheduled tenants' charges reach the target -> k = 1 with a note, never the floor."""
    from avm.engine.run import value_loan
    from tests.reporting import test_workbook_parity as tw

    inp = tw._scheduled_recoveries(tmp_path, monkeypatch, [{"structure": "base_year", "base_year": 2019},
                                                           {"structure": "net", "pro_rata_share": 0.20}])
    tn = [x.model_dump() for x in inp.tenants]
    for x in tn:
        for st in x.get("recovery_steps") or ():
            st["annual_rent"] *= 100
    tr = value_loan(tw._revalidate(inp, tenants=tn)).tenant_recoveries
    assert tr.factor_raw is None and tr.factor == 1.0
    assert tr.note and "not calibrated" in tr.note


def _assembled_warnings(tmp_path, monkeypatch, recovery_update):
    from avm.ingest import assemble as asm
    from tests.reporting import test_workbook_parity as tw

    orig, seen = asm.apply_overrides, {}

    def patched(parts, ovs):
        p = orig(parts, ovs)
        return type(p)(**{**p.__dict__, "recovery": p.recovery.model_copy(update=recovery_update)}) \
            if hasattr(p, "__dict__") else p._replace(recovery=p.recovery.model_copy(update=recovery_update))

    run = asm.run_input

    def capture(ctx, cfg):
        seen["w"] = [w[2] for w in ctx.recovery_warnings if w[0] == "V-IN-48"]
        return run(ctx, cfg)

    monkeypatch.setattr(asm, "apply_overrides", patched)
    monkeypatch.setattr(asm, "run_input", capture)
    tw._scheduled(tmp_path, monkeypatch, tw._SCHED + tw._REC)
    return seen["w"]


def test_t12_ratio_runs_say_the_recovery_schedules_are_unused(tmp_path, monkeypatch):
    w = _assembled_warnings(tmp_path, monkeypatch, {"structure_basis": "t12_ratio"})
    assert any("T-12 recovery ratio" in x for x in w)
    assert not any("recoveries from its printed schedule" in x for x in w)
    assert any("rent from its printed schedule" in x for x in w)


def test_pass_through_runs_drop_the_applied_note(tmp_path, monkeypatch):
    w = _assembled_warnings(tmp_path, monkeypatch, {"pass_through": {"real_estate_taxes": 0.9}})
    assert any("recovered on their own" in x for x in w)
    assert not any("recoveries from its printed schedule" in x for x in w)
