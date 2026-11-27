"""``avm rates``: the SOFR forward-curve snapshots (docs/LOAN_SCHEDULE_PLAN.md 4.5).

Offline: no command here reaches the network.  The Eris file is downloaded by ``scripts/fetch_eris.py`` (outside the
package) and stored with ``import``; ``check`` compares a stored snapshot with a Chatham CSV.  A batch never fetches.
"""

from __future__ import annotations

import csv
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated

import typer

from avm.contracts.enums import RateIndex
from avm.contracts.loan import RateCurve, RatePoint
from avm.contracts.periods import add_months
from avm.engine.loan.rates import CurveView
from avm.reference import rates as ref

rates_app = typer.Typer(help="SOFR forward-curve snapshots (Eris discount factors).", no_args_is_help=True)

# every floating index is forecast from the one SOFR discount curve; the snapshot family is the curve name
_SOFR_INDEXES = {RateIndex.TERM_SOFR_1M.value, RateIndex.TERM_SOFR_3M.value, RateIndex.SOFR_COMPOUNDED.value,
                 RateIndex.SOFR_30D_AVG.value}


def _curve_for(index: str) -> str:
    if index not in _SOFR_INDEXES:
        raise typer.BadParameter(f"index must be one of {', '.join(sorted(_SOFR_INDEXES))}")
    return ref.CURVE_SOFR


def _root(ctx: typer.Context) -> Path:
    return ctx.obj.root


def _print(snap: ref.RateSnapshot) -> None:
    typer.echo(f"curve {snap.curve} {snap.curve_date}: {snap.rows} rows {snap.first}..{snap.last} sha256 "
               f"{snap.sha256[:12]} source {snap.source}")


@rates_app.command("import")
def import_cmd(ctx: typer.Context, file: Annotated[Path, typer.Argument(exists=True, dir_okay=False)],
               curve_date: Annotated[str, typer.Option("--curve-date", help="YYYY-MM-DD")],
               source: Annotated[str, typer.Option("--source", help="where the file came from")] = "import",
               index: Annotated[str, typer.Option(help="SOFR-family index")] = "term_sofr_1m") -> None:
    """Validate and store a discount-factor file obtained another way."""
    curve = _curve_for(index)
    try:
        cd = date.fromisoformat(curve_date)
    except ValueError:
        raise typer.BadParameter("--curve-date must be YYYY-MM-DD") from None
    try:
        snap = ref.store(_root(ctx), curve, file.read_bytes(), curve_date=cd, source=source, url=None,
                         fetched_at=datetime.now(UTC))
    except ref.RateFileError as e:
        typer.echo(f"refused: {e}", err=True)
        raise typer.Exit(2) from None
    _print(snap)


@rates_app.command("check")
def check_cmd(ctx: typer.Context, chatham: Annotated[Path, typer.Argument(exists=True, dir_okay=False,
                                                                       help="CSV: date,rate (decimal)")],
              curve_date: Annotated[str | None, typer.Option("--curve-date")] = None,
              index: Annotated[str, typer.Option(help="SOFR-family index")] = "term_sofr_1m",
              tolerance_bp: Annotated[float, typer.Option(help="warn above this difference")] = 10.0) -> None:
    """Cross-check a stored snapshot's 1-month forwards against Chatham's monthly points (plan 4.5).

    The Chatham curve itself is not stored; the result goes in the snapshot's sidecar.  A failed check raises V-LN-10
    on the floating loans that use the snapshot; the snapshot is still used.
    """
    curve = _curve_for(index)
    root = _root(ctx)
    if curve_date is not None:
        snap = ref.load_meta(root, curve, date.fromisoformat(curve_date))
    else:
        snaps = ref.list_snapshots(root, curve)
        snap = snaps[-1] if snaps else None
    if snap is None:
        typer.echo("no snapshot on file", err=True)
        raise typer.Exit(2)
    with chatham.open(newline="", encoding="utf-8-sig") as f:
        rows = [(date.fromisoformat(r["date"].strip()), float(r["rate"])) for r in csv.DictReader(f)]
    points = ref.chatham_points(rows)
    curve = RateCurve(curve=snap.curve, curve_date=snap.curve_date, source=snap.source, file_sha256=snap.sha256,
                      points=tuple(RatePoint(date=d, df=df) for d, df in ref.points_of(root, snap)))
    view = CurveView(curve)
    diffs = []
    for d, rate in points:
        eris, _ = view.fwd(d, _plus_month(d))
        diffs.append(abs(eris - rate) * 1e4)
    max_bp = max(diffs) if diffs else 0.0
    over = sum(1 for x in diffs if x > tolerance_bp)
    check = {"checked_at": datetime.now(UTC).isoformat(timespec="seconds"), "max_diff_bp": round(max_bp, 4),
             "points_over": over, "tolerance_bp": tolerance_bp, "points": len(points)}
    ref.set_chatham_check(root, snap, check)
    typer.echo(f"chatham check {snap.curve_date}: {len(points)} points, max {max_bp:.2f} bp, {over} over "
               f"{tolerance_bp:g} bp")


def _plus_month(d: date) -> date:
    return add_months(d, 1)


__all__ = ["rates_app"]
