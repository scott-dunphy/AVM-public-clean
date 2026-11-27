"""``avm rent-index``: the rent growth index (docs/MARKET_RENT_PLAN.md 3.4).

Offline: nothing here reaches the network or MetIQ.  Upload is our own template (``avm/ingest/rent_growth_template``),
parsed by code.  ``check`` prints the growth factor a batch would use for one property type, CBSA and window, so the
arithmetic can be checked by hand before the engine is wired (P3).
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated

import typer

from avm.contracts.checks import is_quarter
from avm.ingest.rent_growth_template import import_upload, template_bytes
from avm.reference import rent_index as ri
from avm.reference.geo import default_geo

rent_index_app = typer.Typer(help="Quarterly rent growth index by property type and CBSA.", no_args_is_help=True)


def _root(ctx: typer.Context):
    return ctx.obj.root


def _refuse(errors) -> None:
    for e in errors:
        typer.echo(f"refused: {e}", err=True)
    raise typer.Exit(2)


@rent_index_app.command("template")
def template_cmd(ctx: typer.Context, out: Annotated[Path, typer.Argument(dir_okay=False)],
                 vintage: Annotated[str | None, typer.Option(help="prefill with this vintage's rows")] = None) -> None:
    """Write the upload template (optionally prefilled from a stored vintage)."""
    rows: tuple[ri.RentGrowthRow, ...] = ()
    if vintage is not None:
        try:
            v = ri.load_vintage(_root(ctx), vintage)
        except ri.RentIndexError as e:
            _refuse(e.errors)
        if v is None:
            typer.echo(f"vintage {vintage} is not on file", err=True)
            raise typer.Exit(2)
        rows = v.rows
    out.write_bytes(template_bytes(rows, vintage=vintage))
    typer.echo(f"wrote {out}")


@rent_index_app.command("import")
def import_cmd(ctx: typer.Context, file: Annotated[Path, typer.Argument(exists=True, dir_okay=False)],
               vintage: Annotated[str, typer.Option(help="quarter the series was published for, e.g. 2026Q4")],
               source: Annotated[str, typer.Option(help="where the series came from, e.g. CoStar")],
               dry_run: Annotated[bool, typer.Option("--dry-run", help="check and summarise; write nothing")] = False,
               editor: Annotated[str | None, typer.Option(help="who is saving it (recorded)")] = None,
               reason: Annotated[str | None, typer.Option(help="why (recorded)")] = None) -> None:
    """Validate an uploaded template and store it as a new immutable vintage."""
    root = _root(ctx)
    try:
        res = import_upload(root, file.read_bytes(), vintage=vintage, source=source, file_name=file.name,
                            geo=default_geo(root), imported_at=datetime.now(UTC), dry_run=dry_run, editor=editor,
                            reason=reason)
    except ri.RentIndexError as e:
        _refuse(e.errors)
    verb = "would save" if dry_run else ("saved" if res.get("saved") else "unchanged")
    typer.echo(f"{verb} vintage {res['vintage']} ({res['source']}): {res['rows']} rows, {res['cbsas']} CBSAs, "
               f"{res['first_quarter']}..{res['last_quarter']}")
    for k, v in res["by_property_type"].items():
        typer.echo(f"  {k}: {v} rows")
    for w in res["warnings"]:
        typer.echo(f"warning: {w}")


@rent_index_app.command("list")
def list_cmd(ctx: typer.Context) -> None:
    """Vintages on file, oldest first."""
    vs = ri.list_vintages(_root(ctx))
    if not vs:
        typer.echo("no rent index vintages on file")
    for m in vs:
        typer.echo(f"{m.vintage}: {m.rows} rows, {m.first_quarter}..{m.last_quarter}, source {m.source}, "
                   f"sha256 {m.sha256[:12]}, imported {m.imported_at}")


@rent_index_app.command("check")
def check_cmd(ctx: typer.Context,
              property_type: Annotated[str, typer.Option("--property-type")],
              cbsa: Annotated[str | None, typer.Option("--cbsa")],
              d0: Annotated[str, typer.Option("--from", help="date of value, YYYY-MM-DD")],
              d1: Annotated[str, typer.Option("--to", help="analysis start, YYYY-MM-DD")],
              extension_rate: Annotated[float | None, typer.Option(help="library year-1 growth, for a window past "
                                                                         "the series end")] = None,
              vintage: Annotated[str | None, typer.Option(help="pin a vintage (default: latest)")] = None) -> None:
    """Print the growth factor a batch would use for one property type, CBSA and window."""
    root = _root(ctx)
    if vintage is not None and not is_quarter(vintage):
        raise typer.BadParameter("--vintage must be a quarter such as 2026Q4")
    try:
        start, end = date.fromisoformat(d0), date.fromisoformat(d1)
        v = ri.load_vintage(root, vintage)
        g = ri.growth_factor(v, property_type, cbsa, start, end, extension_rate=extension_rate)
    except ValueError as e:
        if isinstance(e, ri.RentIndexError):
            _refuse(e.errors)
        raise typer.BadParameter(str(e)) from None
    if g.factor is None:
        typer.echo("no factor: no series covers this window")
    else:
        typer.echo(f"factor {g.factor} (exact {g.factor_exact:.10f}) from {g.source} at {g.level} "
                   f"{g.geo_code}: {g.cut}; quarters {g.first_quarter}..{g.last_quarter}; "
                   f"extended {g.extended_quarters} quarter(s)")
    for s in g.skipped_cuts:
        typer.echo(f"skipped: {s}")
    for w in g.warnings:
        typer.echo(f"warning: {w}")


__all__ = ["rent_index_app"]
