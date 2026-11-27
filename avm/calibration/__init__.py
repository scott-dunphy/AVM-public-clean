"""Calibration of engine inputs from operating history (recoveries and base-year stops).

Imports only ``avm.contracts`` and the standard library.  See ``docs/RECOVERIES.md``.
"""

from avm.calibration.recovery import (
    WARNING_CODES,
    AppraisalCrossCheck,
    AppraisalRecoveryTerms,
    ExcludedPeriod,
    PeriodObservation,
    ProjectedCohort,
    RecoveryCalibrationConfig,
    RecoveryCalibrationRecord,
    RecoveryProjection,
    RecoveryWarning,
    RecoveryYear,
    RollingWindowFit,
    StopSegment,
    TrailingWindow,
    calibrate_recoveries,
    project_recoveries,
)

__all__ = [
    "AppraisalCrossCheck",
    "AppraisalRecoveryTerms",
    "ExcludedPeriod",
    "PeriodObservation",
    "ProjectedCohort",
    "RecoveryCalibrationConfig",
    "RecoveryCalibrationRecord",
    "RecoveryProjection",
    "RecoveryWarning",
    "RecoveryYear",
    "RollingWindowFit",
    "StopSegment",
    "TrailingWindow",
    "WARNING_CODES",
    "calibrate_recoveries",
    "project_recoveries",
]
