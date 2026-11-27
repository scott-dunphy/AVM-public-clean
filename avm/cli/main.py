"""``avm`` command line (PLAN G, WP9). Typer app.

Global options: ``--data-root`` (env ``AVM_DATA_ROOT``) and ``--db`` (env
``AVM_DB_PATH``; default ``{data_root}/app.sqlite``).

Exit codes:

* ``run-batch``: 0 when the batch ran, even with failed loans; 1 with
  ``--strict`` when any loan failed (``NEEDS_MAPPING``, ``FAILED_INPUT``,
  ``FAILED_ENGINE``) or ``--fail-fast`` stopped early; 2 on a batch-level failure.
* other commands: 0 done; 1 refused by a gate or hard rule (V-AI-02/03, E.4,
  incomplete extract); 2 usage, missing input or configuration error.
"""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
from typing import Annotated

import typer

from avm.contracts import PropertyType
from avm.store.config import raw_ai_config

app = typer.Typer(help="Commercial real estate AVM: batch valuation of loan collateral.", no_args_is_help=True,
                  add_completion=False, pretty_exceptions_enable=False)
ncreif_app = typer.Typer(help="NCREIF reference series (licensed users only).", no_args_is_help=True)
app.add_typer(ncreif_app, name="ncreif")
from avm.cli.rates import rates_app  # noqa: E402

app.add_typer(rates_app, name="rates")
from avm.cli.rent_index import rent_index_app  # noqa: E402

app.add_typer(rent_index_app, name="rent-index")

EXIT_OK, EXIT_LOANS_FAILED, EXIT_BATCH_FAILED = 0, 1, 2
EXIT_REFUSED, EXIT_USAGE = 1, 2


class _Ctx:
    def __init__(self, data_root: Path | None, db: Path | None) -> None:
        from avm.store.config import data_root as default_root

        self.root = Path(data_root or default_root()).resolve()
        self.db_path = db


def _ctx(ctx: typer.Context) -> _Ctx:
    return ctx.obj


def _die(msg: str, code: int) -> None:
    typer.echo(msg, err=True)
    raise typer.Exit(code)


@contextlib.contextmanager
def _batch_errors(prefix: str = "batch failed: "):
    """Any exception of the body ends the command with exit 2 (``EXIT_BATCH_FAILED``), never 1.

    A ``BatchError`` prints ``{prefix}{message}``; any other exception ``{prefix}{type}: {message}``.
    """
    from avm.cli.batch import BatchError

    try:
        yield
    except typer.Exit:  # a usage error raised in the body (e.g. a bad --as-of) keeps its own exit code and message
        raise
    except BatchError as e:
        _die(f"{prefix}{e}", EXIT_BATCH_FAILED)
    except Exception as e:  # noqa: BLE001 - e.g. an output write failed; output/ is unchanged
        _die(f"{prefix}{type(e).__name__}: {e}", EXIT_BATCH_FAILED)


def _date_opt(text: str | None):
    """``--as-of`` value: ``YYYY-MM-DD`` or None; a bad value exits with a usage error."""
    from datetime import date as _date

    if text is None:
        return None
    try:
        return _date.fromisoformat(text)
    except ValueError:
        _die(f"--as-of must be YYYY-MM-DD, got {text!r}", EXIT_USAGE)


def _loans(value: str | None) -> list[str] | None:
    return [x.strip() for x in value.split(",") if x.strip()] if value else None


@app.callback()
def main(
    ctx: typer.Context,
    data_root: Annotated[Path | None, typer.Option("--data-root", envvar="AVM_DATA_ROOT",
                                                   help="data root (default: avm_data in the project)")] = None,
    db: Annotated[Path | None, typer.Option("--db", envvar="AVM_DB_PATH",
                                            help="app store database (default: {data_root}/app.sqlite)")] = None,
) -> None:
    ctx.obj = _Ctx(data_root, db)


# ---------------------------------------------------------------- loans and batches


PROPERTY_TEMPLATE = """\
# property.yaml (PLAN C.3). Fill every required key before the first batch.
loan_id: {loan_id}
property_name: ""
address: ""
city: ""
state: ""
zip: ""
cbsa_code: null            # filled from ZIP when blank
property_type: {property_type}
subtype: null
quality_score: 3           # 1-5
nra_sf: 0
unit_count: null
year_built: null
fiscal_year_end_month: 12
recovery_structure: null   # net | base_year | gross | none; default from the type module
capital_items: []
origination:
  loan_amount: null
  date: null
"""


@app.command("init-loan")
def init_loan(ctx: typer.Context, loan_id: str,
              property_type: Annotated[PropertyType, typer.Option("--property-type")] = PropertyType.OFFICE) -> None:
    """Create properties/{loan_id}/ with a property.yaml template and origination/."""
    from avm.contracts.checks import is_loan_id

    if not is_loan_id(loan_id):
        _die(f"invalid loan_id {loan_id!r} (letters, digits, '_' and '-' only)", EXIT_USAGE)
    p = _ctx(ctx).root / "properties" / loan_id
    if (p / "property.yaml").exists():
        _die(f"{p / 'property.yaml'} already exists", EXIT_USAGE)
    (p / "origination").mkdir(parents=True, exist_ok=True)
    from avm.reporting.atomic import write_text

    write_text(p / "property.yaml", PROPERTY_TEMPLATE.format(loan_id=loan_id, property_type=property_type.value))
    typer.echo(f"created {p / 'property.yaml'}")


RevOpt = Annotated[int | None, typer.Option("--assumptions-revision",
                                            help="store library revision to value with (default: latest)")]
LoansOpt = Annotated[str | None, typer.Option("--loans", help="comma-separated loan ids")]


@app.command("validate-batch")
def validate_batch_cmd(ctx: typer.Context, label: str, loans: LoansOpt = None, revision: RevOpt = None,
                       out: Annotated[Path | None, typer.Option("--out")] = None) -> None:
    """Stages a-d only; writes validation.csv (batches/{label}/validation/ by default) and nothing else."""
    from avm.cli.batch import validate_batch

    c = _ctx(ctx)
    with _batch_errors():
        path, outcomes, rev = validate_batch(c.root, label, db_path=c.db_path, library_revision=revision, loans=_loans(loans),
                                             out=out)
    for o in outcomes:
        typer.echo(f"{o.loan_id}: {o.status.value} ({o.row.n_fail} fail, {o.row.n_warn} warn)")
    typer.echo(f"library revision {rev}; wrote {path}")


@app.command("run-batch")
def run_batch_cmd(
    ctx: typer.Context,
    label: str,
    loans: LoansOpt = None,
    workers: Annotated[int, typer.Option("--workers", min=1)] = 1,
    fail_fast: Annotated[bool, typer.Option("--fail-fast", help="stop at the first failed loan")] = False,
    strict: Annotated[bool, typer.Option("--strict", help="exit 1 if any loan failed")] = False,
    revision: RevOpt = None,
    as_of: Annotated[str | None, typer.Option("--as-of", help="valuation date YYYY-MM-DD (overrides the manifest)")] = None,
) -> None:
    """Value a batch: output/ is replaced atomically and the run is registered in the store."""
    from avm.cli.batch import run_batch

    c = _ctx(ctx)
    with _batch_errors():
        rep = run_batch(c.root, label, db_path=c.db_path, library_revision=revision, loans=_loans(loans), workers=workers,
                        fail_fast=fail_fast, as_of=_date_opt(as_of),
                        on_loan=lambda o: typer.echo(f"{o.loan_id}: {o.status.value}"
                                                     + (f" {o.review_status.value}" if o.review_status else "")
                                                     + (f" ({o.errors[0].stage}: {o.errors[0].message})" if o.errors else "")))
    seeded = " (store library seeded from assumptions.csv)" if rep.library_seeded else ""
    counts = ", ".join(f"{s.value} {n}" for s, n in rep.counts.items())
    typer.echo(f"library revision {rep.library_revision}{seeded}; {counts}; run {rep.run_id}; output {rep.output_dir}")
    review = [o.loan_id for o in rep.outcomes if o.review_status is not None and o.review_status.value == "NEEDS_REVIEW"]
    if review:
        typer.echo(f"valued, pending review (serious flags): {', '.join(review)}")
    if rep.aborted:
        typer.echo("stopped at the first failed loan (--fail-fast)", err=True)
    if rep.carried_failed:
        typer.echo("kept from the previous output, still failed: "
                   + ", ".join(f"{o.loan_id} {o.status.value}" for o in rep.carried_failed), err=True)
    if (strict or fail_fast) and rep.any_failed:
        raise typer.Exit(EXIT_LOANS_FAILED)


@app.command("value-loan")
def value_loan_cmd(ctx: typer.Context, label: str, loan_id: str, revision: RevOpt = None,
                   out: Annotated[Path | None, typer.Option("--out", help="write bridge/{loan}.json/.xlsx here")] = None,
                   as_of: Annotated[str | None, typer.Option("--as-of", help="valuation date YYYY-MM-DD")] = None) -> None:
    """Value one loan of a batch and print a summary (does not touch output/ or the registry)."""
    from avm.cli.batch import outcome_summary, value_one

    c = _ctx(ctx)
    with _batch_errors(prefix=""):
        o, rev = value_one(c.root, label, loan_id, db_path=c.db_path, library_revision=revision, out_dir=out,
                           as_of=_date_opt(as_of))
    s = outcome_summary(o)
    s["assumptions_revision"] = rev
    typer.echo(json.dumps(s, indent=2, default=str))
    if o.failed:
        raise typer.Exit(EXIT_LOANS_FAILED)


# ---------------------------------------------------------------- appraisal extracts


@app.command("extract-appraisal")
def extract_appraisal_cmd(ctx: typer.Context, loan_id: str,
                          force: Annotated[bool, typer.Option("--force")] = False,
                          reason: Annotated[str | None, typer.Option("--reason")] = None) -> None:
    """Draft appraisal_extract.json from the PDF (one model read per PDF sha256; V-AI-02)."""
    from avm.cli.offline import Refused, extract_appraisal

    root = _ctx(ctx).root
    if force and not (reason and reason.strip()):
        _die("--force needs --reason \"...\"", EXIT_USAGE)
    try:
        path = extract_appraisal(root, loan_id, force=force, reason=reason, ai_config=raw_ai_config(root))
    except Refused as e:
        _die(f"refused: {e}", EXIT_REFUSED)
    except FileNotFoundError as e:
        _die(str(e), EXIT_USAGE)
    except Exception as e:  # noqa: BLE001 - provider disabled or refused by the AI layer
        from avm.ai.provider import AiCallRefused

        _die(f"{type(e).__name__}: {e}", EXIT_REFUSED if isinstance(e, AiCallRefused) else EXIT_USAGE)
    typer.echo(f"draft written to {path}; review it, then: avm extract-approve {loan_id} --approver NAME")


@app.command("extract-approve")
def extract_approve_cmd(ctx: typer.Context, loan_id: str, approver: Annotated[str, typer.Option("--approver")]) -> None:
    """Mark a loan's appraisal extract reviewed (status draft -> reviewed)."""
    from avm.cli.offline import Refused, approve_extract

    try:
        path = approve_extract(_ctx(ctx).root, loan_id, approver)
    except Refused as e:
        _die(f"refused: {e}", EXIT_REFUSED)
    except (ValueError, FileNotFoundError) as e:
        _die(str(e), EXIT_USAGE)
    typer.echo(f"reviewed: {path}")


@app.command("classify-documents")
def classify_documents_cmd(ctx: typer.Context, loan_ids: Annotated[list[str] | None, typer.Argument(
        help="loans to classify (default: every folder under collateral/)")] = None) -> None:
    """Classify the uploaded documents not classified yet (appraisal / operating statement / rent roll / other, and the
    dates they show): a small model reads each file's first two pages once; the answer is stored by file sha256."""
    from avm.cli.offline import Refused, classify_documents

    root = _ctx(ctx).root
    try:
        res = classify_documents(root, loan_ids or None, ai_config=raw_ai_config(root))
    except Refused as e:
        _die(f"refused: {e}", EXIT_REFUSED)
    except Exception as e:  # noqa: BLE001 - provider disabled, unreadable file, ...
        _die(f"{type(e).__name__}: {e}", EXIT_REFUSED)
    for loan, files in res.items():
        for f in files:
            typer.echo(f"{loan:10} {str(f['doc_type'] or 'FAILED'):19} {str(f['as_of_date'] or ''):10} "
                       f"{str(f.get('property_type') or ''):12} "
                       f"{'stored ' if f['reused'] else 'new    '} {f['file']}")


@app.command("prepare-loan")
def prepare_loan_cmd(ctx: typer.Context, batch: str, loan_id: str,
                     as_of: Annotated[str, typer.Option("--as-of", help="valuation date YYYY-MM-DD (new batch manifest)")],
                     appraisal_date: Annotated[str | None, typer.Option(
                         "--appraisal-date", help="appraisal valuation date YYYY-MM-DD, used only when the appraisal "
                                                  "states none (marked placeholder)")] = None) -> None:
    """Prepare a batch's inputs for one loan from its uploaded documents (collateral/{loan_id}/).

    Writes the rent roll, operations, loans.csv row (and the manifest of a new batch), property.yaml when absent
    and the appraisal extract, approved automatically (reviewed_by: automatic).  Figures that do not tie are
    warnings; a file edited by hand is never overwritten (exit 1).
    """
    from avm.cli.offline import prepare_loan_inputs
    from avm.ingest.collateral import PrepareError, PrepareRefused

    root = _ctx(ctx).root
    d = _date_opt(as_of)
    try:
        res = prepare_loan_inputs(root, batch, loan_id, as_of=d, ai_config=raw_ai_config(root),
                                  appraisal_date=_date_opt(appraisal_date))
    except PrepareRefused as e:
        _die(f"refused: {e}", EXIT_REFUSED)
    except PrepareError as e:
        _die(str(e), EXIT_USAGE)
    except Exception as e:  # noqa: BLE001 - provider disabled, schema-invalid model output, ...
        from avm.ai.provider import AiCallRefused, AiError

        _die(f"{type(e).__name__}: {e}", EXIT_REFUSED if isinstance(e, (AiCallRefused, AiError)) else EXIT_USAGE)
    rep = res.report
    for w in rep["written"]:
        typer.echo(f"{w['action']:9} {w['path']}")
    for p in rep["placeholders"]:
        typer.echo(f"placeholder {p['file']} {p['field']} = {p['value']!r}: {p['reason']}")
    for w in rep["warnings"]:
        diff = f" (expected {w['expected']}, extracted {w['extracted']}, difference {w['difference']})" \
            if w.get("difference") is not None else ""
        typer.echo(f"WARNING {w['code']}: {w['message']}{diff}" + (f" [{w['document']}]" if w["document"] else ""))
    if rep.get("appraisal_approval"):
        typer.echo(f"appraisal extract: {rep['appraisal_approval']['note']}")
    typer.echo(f"report {res.report_path}; review workbook {res.workbook_path}; {len(rep['warnings'])} warning(s)")


@app.command("reread-mla")
def reread_mla_cmd(ctx: typer.Context, batch: str, loan_id: str,
                   as_of: Annotated[str, typer.Option("--as-of", help="valuation date YYYY-MM-DD (as prepare-loan)")],
                   reason: Annotated[str, typer.Option("--reason", help="why the appraisal's leasing assumptions are "
                                                                        "read again")]) -> None:
    """Re-read one loan's appraisal market leasing assumptions with the current MLA prompt (v4), then prepare the loan.

    An explicit per-loan call (one model read of the appraisal's leasing pages, MetIQ; nothing else is read again).
    The earlier reads stay on file.  Warnings are printed as prepare-loan prints them.
    """
    from avm.cli.prepare_ai import reread_mla
    from avm.ingest.collateral import PrepareError, PrepareRefused

    root = _ctx(ctx).root
    if not (reason or "").strip():
        _die("--reason \"...\" is required", EXIT_USAGE)
    d = _date_opt(as_of)
    try:
        res = reread_mla(root, batch, loan_id, as_of=d, reason=reason, ai_config=raw_ai_config(root))
    except PrepareRefused as e:
        _die(f"refused: {e}", EXIT_REFUSED)
    except PrepareError as e:
        _die(str(e), EXIT_USAGE)
    except Exception as e:  # noqa: BLE001 - provider disabled, schema-invalid model output, ...
        from avm.ai.provider import AiCallRefused, AiError

        _die(f"{type(e).__name__}: {e}", EXIT_REFUSED if isinstance(e, (AiCallRefused, AiError)) else EXIT_USAGE)
    rep = res.report
    for w in rep["warnings"]:
        typer.echo(f"WARNING {w['code']}: {w['message']}" + (f" [{w['document']}]" if w["document"] else ""))
    typer.echo(f"report {res.report_path}; {len(rep['warnings'])} warning(s)")


@app.command("import-package")
def import_package_cmd(ctx: typer.Context, batch: str, package: Path) -> None:
    """Import a loan package (avm.loan_package.v1 JSON, from the Claude chat skill avm-loan-package) in place of
    the documents: writes the same input files as prepare-loan, then value as usual.  No document is read.  A file
    edited by hand is never overwritten (exit 1); an invalid package exits 2 with the reasons."""
    from avm.cli.offline import approve_extract, import_loan_package
    from avm.ingest.collateral import PrepareError, PrepareRefused
    from avm.ingest.package import PackageError

    try:
        data = package.read_bytes()
    except OSError as e:
        _die(f"cannot read {package}: {e}", EXIT_USAGE)
    try:
        res = import_loan_package(_ctx(ctx).root, batch, data, approve_extract=approve_extract)
    except PrepareRefused as e:
        _die(f"refused: {e}", EXIT_REFUSED)
    except (PackageError, PrepareError) as e:
        _die(str(e), EXIT_USAGE)
    for w in res.written:
        typer.echo(f"{w['action']:9} {w['path']}")
    for w in res.warnings:
        typer.echo(f"WARNING {w}")
    typer.echo(f"loan {res.loan_id} in batch {res.batch}; report {res.report_path}")


@app.command("record-package-history")
def record_package_history_cmd(ctx: typer.Context, batch: str, loan_id: str) -> None:
    """Record a loan package's history into the app store (the loan page's tabs), from the package stored by an
    import (prepare/LOAN/loan_package.json in the batch).  For a package imported before the history was recorded; running it
    again replaces the same rows.  Exit 1 when the batch has no such package."""
    from avm.cli.offline import record_package_history

    try:
        counts = record_package_history(_ctx(ctx).root, batch, loan_id)
    except FileNotFoundError:
        _die(f"no loan package stored for {loan_id} in batch {batch}", EXIT_REFUSED)
    typer.echo(f"history of {loan_id} in batch {batch} recorded: " + ", ".join(f"{k} {v}" for k, v in counts.items()))


@app.command("package-schema")
def package_schema_cmd() -> None:
    """Print the JSON Schema of a loan package (avm.loan_package.v1)."""
    from avm.ingest.package import loan_package_schema

    typer.echo(json.dumps(loan_package_schema(), indent=1))


@app.command("review-approve")
def review_approve_cmd(ctx: typer.Context, label: str, loan_id: str,
                       approver: Annotated[str, typer.Option("--approver")]) -> None:
    """Sign off a NEEDS_REVIEW loan of the latest run (serious flags); holds while its input_hash is unchanged."""
    from avm.cli.batch import BatchError, approve_review

    try:
        path = approve_review(_ctx(ctx).root, label, loan_id, approver)
    except BatchError as e:
        _die(f"refused: {e}", EXIT_REFUSED)
    except ValueError as e:
        _die(str(e), EXIT_USAGE)
    typer.echo(f"signed off: {path}; the next run of {label} reports {loan_id} FINAL while its input is unchanged")


# ---------------------------------------------------------------- loan terms (docs/LOAN_SCHEDULE_PLAN.md 4.1)

loan_terms_app = typer.Typer(help="Loan terms: the upload template and its import (no model call).",
                             no_args_is_help=True)
app.add_typer(loan_terms_app, name="loan-terms")


@loan_terms_app.command("template")
def loan_terms_template_cmd(out: Annotated[Path, typer.Argument(help="where to write the blank template")] =
                            Path("loan_terms_template.xlsx")) -> None:
    """Write the blank loan-terms template (the columns the parser reads)."""
    from avm.ingest.loan_template import template_bytes

    out.write_bytes(template_bytes())
    typer.echo(f"wrote {out}")


@loan_terms_app.command("import")
def loan_terms_import_cmd(ctx: typer.Context, batch: str, file: Annotated[Path, typer.Argument(
        help="a filled loan-terms template (.xlsx)")], dry_run: Annotated[bool, typer.Option(
        "--dry-run", help="parse and report only; do not copy into the batch")] = False) -> None:
    """Check a filled template and copy it into the batch as loan_terms.xlsx (the batch reads it at run time)."""
    import shutil

    from avm.cli.loan_stage import TEMPLATE_NAME
    from avm.ingest.loan_template import is_template, parse_template

    from avm.cli.batch import BatchError, check_label

    try:
        check_label(batch)
    except (BatchError, ValueError) as e:
        _die(str(e), EXIT_USAGE)
    data = file.read_bytes()
    if not is_template(data):
        _die(f"{file} is not a loan-terms template (download it with: avm loan-terms template)", EXIT_USAGE)
    read = parse_template(data, source_file=TEMPLATE_NAME)
    for msg in read.file_errors:
        typer.echo(f"file error: {msg}", err=True)
    for lid in read.order:
        typer.echo(f"ok: {lid}")
    for lid, msgs in read.errors.items():
        for m in msgs:
            typer.echo(f"error: {lid or '(file)'}: {m}", err=True)
    if read.file_errors or not read.loans:
        _die("nothing imported", EXIT_USAGE)
    if dry_run:
        typer.echo("dry run: nothing copied")
        return
    dest = _ctx(ctx).root / "batches" / batch / TEMPLATE_NAME
    if not dest.parent.is_dir():
        _die(f"batch {batch} not found under {_ctx(ctx).root}", EXIT_USAGE)
    shutil.copyfile(file, dest)
    typer.echo(f"imported {len(read.loans)} loan(s) into {dest}")


# ---------------------------------------------------------------- parity and NCREIF


@app.command("parity")
def parity_cmd() -> None:
    """Parity report against published appraisals (WP8b harness)."""
    import importlib.util

    if importlib.util.find_spec("avm.parity") is None:
        _die("the parity harness (WP8b, avm.parity) is not built yet", EXIT_USAGE)
    from avm.parity import report  # type: ignore[import-not-found]

    raise typer.Exit(int(report.main() or 0))


@ncreif_app.command("benchmark-list")
def ncreif_benchmark_list(ctx: typer.Context) -> None:
    """List the NCREIF value benchmark vintages on file (offline: reads the sidecar files only)."""
    from avm.reference import value_benchmark as vb

    metas = vb.list_vintages(vb.vintage_dir(_ctx(ctx).root))
    if not metas:
        typer.echo("no NCREIF value benchmark vintage on file")
        return
    for m in metas:
        typer.echo(f"{m.vintage}  quarters {m.first_quarter}-{m.last_quarter}  cells {m.rows}  sha256 {m.sha256}  "
                   f"built {m.built_at}")


@ncreif_app.command("build")
def ncreif_build(ctx: typer.Context, export: Path, vintage: Annotated[str, typer.Option("--vintage")],
                 out: Annotated[Path | None, typer.Option("--out")] = None) -> None:
    """Build reference/ncreif/ncreif_series.csv from a licensed NCREIF export (scripts/build_ncreif_series.py)."""
    import importlib.util

    from avm.store.config import PROJECT_ROOT

    script = PROJECT_ROOT / "scripts" / "build_ncreif_series.py"
    if not script.exists():
        _die(f"{script} not found", EXIT_USAGE)
    spec = importlib.util.spec_from_file_location("avm_build_ncreif_series", script)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    argv = [str(export), "--vintage", vintage, "--data-root", str(_ctx(ctx).root)]
    if out is not None:
        argv += ["--out", str(out)]
    try:
        raise typer.Exit(int(mod.main(argv) or 0))
    except SystemExit as e:
        if isinstance(e, typer.Exit):
            raise
        _die(str(e), EXIT_USAGE)


def run() -> None:  # pragma: no cover - console entry for ``python -m avm.cli``
    app()


__all__ = ["app"]
