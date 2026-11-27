"""Value bridge from the origination value to the reconciled value (B.12).

State function ``F(occ, rev_occ, other, opex, cap) = (occ*Q*rev_occ + other - opex) / cap``.

State 0 (appraisal): ``occ`` appraised occupancy, ``rev_occ`` =
``rent_and_recoveries_net / (occ*Q0)``, ``other`` other income, ``opex`` total
opex, ``cap = NOI_0 / V_0``.  State 1 (current): ``occ`` as-of physical
occupancy, ``rev_occ = (Rev_ip - CL_ip - OtherIncome_base) / (occ*Q1)``,
``other = OtherIncome_base``, ``opex = fixed_opex + Fee_ip``, ``cap = NOI_ip / V``.

Steps are sequential substitutions in fixed order (occupancy, rent and
recoveries per occupied unit, other income, opex, market cap-rate movement)
and step 6 is the residual ``V - V_0 - sum(steps 1..5)``, so the bridge sums
exactly by construction.  The engine asserts the residual equals the analytic
``F(state1) - F(..., cap0 + dcap_ncreif)`` within ``1e-6*|V|``.

Decisions taken here (B.12 leaves them open):

* ``Q`` is carried per state (``orig.quantity``, ``in_place.quantity``) and
  switches together with ``rev_occ`` in step 2, so ``Q`` cancels within each
  state: step 1 is ``R_0*(occ1/occ0 - 1)/cap0`` whatever the quantity unit
  (SF, units or kW may differ between the appraisal and the in-place side).
* ``cap0 = NOI_0 / V_0`` with the appraisal NOI, as written in B.12.  If the
  appraisal components do not tie to ``NOI_0``, ``F(state0) != V_0`` and the
  difference lands in step 1 (the sum is unaffected).
* Missing ``other_income`` or ``total_opex`` (with components present): the
  missing one is implied from ``NOI_0 = R + other - opex``; both missing:
  ``other = 0`` and opex implied.
* Collapsed mode (``noi_collapsed``) when ``rent_and_recoveries_net`` is
  missing or ``occ*Q`` is 0 at either end: steps "NOI change"
  (``NOI_ip/cap0 - V_0``), "Market cap-rate movement", closure.
* Two-step mode when ``NOI_0 <= 0``, ``NOI_ip <= 0``, ``V_0 <= 0``, ``V <= 0``
  or ``cap0 + dcap_ncreif <= 0``: "Market appreciation" ``V_0*(A-1)``
  (``A = 1`` when ``appreciation`` is ``None``) and closure.
* ``amount_rounded`` uses round-half-away-from-zero (Excel ``ROUND``); the
  last step's rounded amount is ``round(V) - round(V_0) - sum(rounded others)``
  in every mode.  ``cumulative`` is the running sum of unrounded amounts.

* State 1 is the in-place NOI and its pieces (``noi_in_place``), not the NOI the direct cap capitalizes
  (``noi_for_cap``, the latest T-12 since 2026-11-23): the T-12 has no occupancy / rent / opex split to substitute.
  ``V`` is the reconciled value, not ``V_cap``, so the closure step already carries the approaches' differences; with
  a T-12 cap it also carries ``(NOI_T12 - NOI_ip) / cap`` through the cap value (code review 2026-11-24: kept, stated).

Pure: stdlib + ``avm.contracts`` only.
"""

from __future__ import annotations

from avm.contracts import BridgeMode, BridgeResult, BridgeState, BridgeStep, InPlaceResult, Origination
from avm.contracts.config import excel_round

LABELS_FULL: tuple[str, ...] = (
    "Occupancy",
    "Rent and recoveries per occupied unit",
    "Other income",
    "Operating expenses",
    "Market cap-rate movement",
    "Property-specific yield and reconciliation (closure)",
)
LABEL_NOI = "NOI change"
LABEL_MARKET_APPRECIATION = "Market appreciation"
LABEL_CAP = LABELS_FULL[4]
LABEL_CLOSURE = LABELS_FULL[5]

ANALYTIC_TOL = 1e-6


def round_half_away(x: float) -> float:
    """Whole dollars, halves away from zero (Excel ``ROUND(x, 0)``); delegates to ``excel_round``."""
    return excel_round(x, 0)


def F(s: BridgeState) -> float:  # noqa: N802  (plan symbol)
    """State function ``(occ*Q*rev_occ + other - opex) / cap``."""
    return (s.occ * s.quantity * s.rev_occ + s.other - s.opex) / s.cap


def _steps(labels: tuple[str, ...], amounts: list[float], v0: float, v: float) -> tuple[BridgeStep, ...]:
    rounded = [round_half_away(a) for a in amounts[:-1]]
    rounded.append(round_half_away(v) - round_half_away(v0) - sum(rounded))
    out, cum = [], 0.0
    for i, (lab, a, ar) in enumerate(zip(labels, amounts, rounded, strict=True)):
        cum += a
        out.append(BridgeStep(n=i + 1, label=lab, amount=a, amount_rounded=ar, cumulative=cum))
    return tuple(out)


def _check_analytic(residual: float, analytic: float, v: float) -> None:
    if abs(residual - analytic) > ANALYTIC_TOL * max(abs(v), 1.0):
        raise ValueError(
            f"bridge closure {residual} != analytic cap step {analytic}; in-place NOI does not tie to its components"
        )


def _result(mode: BridgeMode, steps: tuple[BridgeStep, ...], v0: float, v: float, dcap: float, s0=None, s1=None) -> BridgeResult:
    check = sum(s.amount_rounded for s in steps) - (round_half_away(v) - round_half_away(v0))
    if check != 0.0:
        raise ValueError(f"rounded bridge does not sum: check = {check}")
    return BridgeResult(mode=mode, steps=steps, v0=v0, v1=v, check=check, state0=s0, state1=s1, dcap_ncreif=dcap)


def build(
    orig: Origination,
    in_place: InPlaceResult,
    v: float,
    dcap_ncreif: float,
    *,
    appreciation: float | None = None,
) -> BridgeResult:
    """Origination-to-current value bridge (B.12)."""
    v0 = orig.value.value
    noi0 = orig.noi.value
    noi1 = in_place.noi_in_place
    cap0 = noi0 / v0 if v0 > 0.0 else 0.0

    if noi0 <= 0.0 or noi1 <= 0.0 or v0 <= 0.0 or v <= 0.0 or cap0 + dcap_ncreif <= 0.0:
        a = 1.0 if appreciation is None else appreciation
        amounts = [v0 * (a - 1.0)]
        amounts.append(v - v0 - amounts[0])
        return _result(BridgeMode.TWO_STEP, _steps((LABEL_MARKET_APPRECIATION, LABEL_CLOSURE), amounts, v0, v), v0, v, dcap_ncreif)

    cap1 = noi1 / v
    occ0, q0 = orig.occupancy.value, orig.quantity
    occ1, q1 = in_place.occupancy, in_place.quantity
    rr = None if orig.rent_and_recoveries_net is None else orig.rent_and_recoveries_net.value

    if rr is None or occ0 * q0 <= 0.0 or occ1 * q1 <= 0.0:
        f1 = noi1 / cap0
        f2 = noi1 / (cap0 + dcap_ncreif)
        amounts = [f1 - v0, f2 - f1]
        amounts.append(v - v0 - sum(amounts))
        _check_analytic(amounts[-1], noi1 / cap1 - f2, v)
        steps = _steps((LABEL_NOI, LABEL_CAP, LABEL_CLOSURE), amounts, v0, v)
        return _result(BridgeMode.NOI_COLLAPSED, steps, v0, v, dcap_ncreif)

    other0 = None if orig.other_income is None else orig.other_income.value
    opex0 = None if orig.total_opex is None else orig.total_opex.value
    if other0 is None and opex0 is None:
        other0 = 0.0
    if opex0 is None:
        opex0 = rr + other0 - noi0
    elif other0 is None:
        other0 = noi0 + opex0 - rr

    oth1 = in_place.other_income_base
    s0 = BridgeState(occ=occ0, rev_occ=rr / (occ0 * q0), other=other0, opex=opex0, cap=cap0, quantity=q0)
    s1 = BridgeState(
        occ=occ1,
        rev_occ=(in_place.rev_in_place - in_place.credit_loss - oth1) / (occ1 * q1),
        other=oth1,
        opex=in_place.fixed_opex + in_place.management_fee,
        cap=cap1,
        quantity=q1,
    )
    seq = [
        s0.model_copy(update={"occ": occ1}),
    ]
    seq.append(seq[-1].model_copy(update={"rev_occ": s1.rev_occ, "quantity": q1}))
    seq.append(seq[-1].model_copy(update={"other": s1.other}))
    seq.append(seq[-1].model_copy(update={"opex": s1.opex}))
    seq.append(seq[-1].model_copy(update={"cap": cap0 + dcap_ncreif}))
    vals = [F(s) for s in seq]
    amounts = [vals[0] - v0] + [vals[i] - vals[i - 1] for i in range(1, 5)]
    amounts.append(v - v0 - sum(amounts))
    _check_analytic(amounts[-1], F(s1) - vals[4], v)
    return _result(BridgeMode.FULL, _steps(LABELS_FULL, amounts, v0, v), v0, v, dcap_ncreif, s0, s1)


__all__ = [
    "ANALYTIC_TOL",
    "F",
    "LABELS_FULL",
    "LABEL_CAP",
    "LABEL_CLOSURE",
    "LABEL_MARKET_APPRECIATION",
    "LABEL_NOI",
    "build",
    "round_half_away",
]
