"""Operating expenses (B.4).

Fixed-amount lines:
``Opex_{l,t} = base_l · Δ · G(g_key, t) · [(1 − v_l) + v_l · occ_t / occ_base]``.
The ``pct_of_egi`` line (management fee) is ``Fee_t = φ · EGI_t`` and is
computed in ``cashflow`` once EGI is known.  When the input has no
``pct_of_egi`` line, ``φ = assumptions.mgmt_fee_pct`` and the fee is reported
under ``management_fee`` only.

Gross-up loans (``recovery.gross_up_occupancy`` ``G > 0``): a line with a
gross-up share ``v`` (``recovery.gross_up_shares``) varies with occupancy as
the appraisal convention says, ``((1 − v) + v · occ_t) / ((1 − v) + v · occ_base)``.
In B.4 form that is the variable share used
``v' = v · occ_base / ((1 − v) + v · occ_base)`` in place of
``variable_share``, so the grossed recovery pool stays on the basis the stop
was calibrated on as occupancy moves (docs/RECOVERIES.md section 3).

Data-center power (``recovery.power_pass_through``): when the module supplies
``power_scale``, the ``power`` line additionally scales with
``power_scale_t = SF_leased_t / SF_leased_base`` (B.5 power block, SF basis).

Pure: stdlib + ``avm.contracts`` only.
"""

from __future__ import annotations

from collections.abc import Sequence

from avm.contracts import EngineInput, Grid, LineCode, OpexLine
from avm.engine.growth import growth_path


def fixed_lines(inp: EngineInput) -> tuple[OpexLine, ...]:
    """Opex lines that are fixed amounts (not ``pct_of_egi``)."""
    return tuple(line for line in inp.opex_lines if line.pct_of_egi is None)


def fee_line(inp: EngineInput) -> OpexLine | None:
    """The ``pct_of_egi`` line (management fee), if any (first one)."""
    for line in inp.opex_lines:
        if line.pct_of_egi is not None:
            return line
    return None


def fee_pct(inp: EngineInput) -> float:
    """``φ``: the fee line's ``pct_of_egi``, else ``assumptions.mgmt_fee_pct``; never below
    ``assumptions.mgmt_fee_floor_pct`` when the library sets a floor for the property type."""
    fl = fee_line(inp)
    phi = fl.pct_of_egi if fl is not None and fl.pct_of_egi is not None else inp.assumptions.mgmt_fee_pct.value
    floor = inp.assumptions.mgmt_fee_floor_pct
    return max(phi, floor.value) if floor is not None else phi


def occ_base(inp: EngineInput) -> float:
    """``occ_base`` = base-period physical occupancy (B.4)."""
    return inp.base_period.occupancy


def variable_share_used(line: OpexLine, inp: EngineInput) -> float:
    """``v'``: the gross-up share restated to B.4 form for gross-up loans, else ``line.variable_share``."""
    g = inp.recovery.gross_up_occupancy
    v = inp.recovery.gross_up_shares.get(line.code.value, 0.0)
    ob = occ_base(inp)
    if g is None or g <= 0 or v <= 0 or ob <= 0:  # ob <= 0: project_line ignores the share anyway (factor 1)
        return line.variable_share
    return v * ob / ((1.0 - v) + v * ob)


def project_line(
    line: OpexLine,
    inp: EngineInput,
    grid: Grid,
    occupancy: Sequence[float],
    scale: Sequence[float] | None = None,
) -> list[float]:
    """Per-period amounts of one fixed line."""
    G = growth_path(inp.assumptions.growth(line.growth_key), grid)
    v = variable_share_used(line, inp)
    ob = occ_base(inp)
    out = []
    for t in range(grid.k):
        # a scaled line (data center power, x SF_leased_t / SF_leased_base) already moves with occupancy: no
        # variable share on top, as DataCenterModule.power_cost (the reimbursement) does not apply one
        var = 1.0 if scale is not None else (1.0 - v) + (v * occupancy[t] / ob if ob > 0 else v)
        amt = line.base_amount * grid.delta * G[t] * var
        if scale is not None:
            amt *= scale[t]
        out.append(amt)
    return out


def project(
    inp: EngineInput,
    grid: Grid,
    occupancy: Sequence[float],
    *,
    power_scale: Sequence[float] | None = None,
) -> dict[str, list[float]]:
    """``code -> per-period amounts`` for every fixed line, in input order."""
    out: dict[str, list[float]] = {}
    for line in fixed_lines(inp):
        scale = power_scale if (power_scale is not None and line.code is LineCode.POWER) else None
        out[line.code.value] = project_line(line, inp, grid, occupancy, scale)
    return out


def power_scale(inp: EngineInput, scale: Sequence[float] | None) -> list[float] | None:
    """The module's ``SF_leased_t / SF_leased_base`` when the power block is on and the module supplies it."""
    if not inp.recovery.power_pass_through or scale is None:
        return None
    return list(scale)


__all__ = ["fee_line", "fee_pct", "fixed_lines", "occ_base", "power_scale", "project", "project_line", "variable_share_used"]
