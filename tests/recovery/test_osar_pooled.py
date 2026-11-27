"""OSAR normalized periods join the recovery calibration where no operating statement period covers them
(user, 2026-11-27). The statement wins an overlapping period; OSAR-only history keeps the old source label."""

from datetime import date

from avm.calibration.recovery import W_OSAR, W_OSAR_POOLED, AppraisalRecoveryTerms, RecoveryCalibrationConfig, _assemble
from avm.contracts import OperationsRow, PeriodType
from avm.contracts.enums import LineCode, RecoverySource, Section


def _q(start, end, ptype, occ=0.90):
    rows = [
        OperationsRow(period_start=start, period_end=end, period_type=ptype, line_code=LineCode.BASE_RENT,
                      line_label="rent", section=Section.REVENUE, amount=1_000.0, occupancy_pct=occ),
        OperationsRow(period_start=start, period_end=end, period_type=ptype, line_code=LineCode.EXPENSE_REIMBURSEMENT,
                      line_label="reimb", section=Section.REVENUE, amount=200.0, occupancy_pct=occ),
        OperationsRow(period_start=start, period_end=end, period_type=ptype, line_code=LineCode.REAL_ESTATE_TAXES,
                      line_label="taxes", section=Section.OPEX, amount=500.0, occupancy_pct=occ),
    ]
    return rows


def _asm(rows):
    return _assemble(rows, 50_000.0, AppraisalRecoveryTerms(), "calendar", 12, RecoveryCalibrationConfig())


Q_OCT = (date(2025, 10, 1), date(2025, 12, 31))
Q_JAN = (date(2026, 1, 1), date(2026, 3, 31))
Q_APR = (date(2026, 4, 1), date(2026, 6, 30))


def test_osar_quarter_is_added_where_no_statement_covers_it():
    rows = _q(*Q_JAN, PeriodType.ACTUAL) + _q(*Q_OCT, PeriodType.NORMALIZED)
    asm = _asm(rows)
    starts = sorted(o.start for o in asm.obs)
    assert starts == [Q_OCT[0], Q_JAN[0]]
    assert {o.period_type for o in asm.obs} == {PeriodType.ACTUAL, PeriodType.NORMALIZED}
    assert any(w.code == W_OSAR_POOLED for w in asm.warnings)
    assert not any(w.code == W_OSAR for w in asm.warnings)
    assert asm.source == RecoverySource.OPERATING_STATEMENT.value


def test_statement_wins_an_overlapping_period():
    rows = _q(*Q_JAN, PeriodType.ACTUAL) + _q(*Q_JAN, PeriodType.NORMALIZED, occ=0.50)
    asm = _asm(rows)
    assert [o.start for o in asm.obs] == [Q_JAN[0]]
    assert asm.obs[0].period_type == PeriodType.ACTUAL
    assert not any(w.code == W_OSAR_POOLED for w in asm.warnings)


def test_osar_only_keeps_the_old_source_and_warning():
    asm = _asm(_q(*Q_OCT, PeriodType.NORMALIZED))
    assert asm.source == RecoverySource.OSAR.value
    assert any(w.code == W_OSAR for w in asm.warnings)
    assert not any(w.code == W_OSAR_POOLED for w in asm.warnings)
