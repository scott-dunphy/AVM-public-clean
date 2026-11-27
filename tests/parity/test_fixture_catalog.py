"""WP8a fixture integrity checks (plan G, WP8).

* every fixture validates against ``fixture_schema.Fixture`` and points at a
  source document recorded in ``source/manifest.yaml`` with a matching SHA-256;
* every transcribed figure is found, in its printed form, in the cited source
  (whole document for text/HTML, the cited pages for PDF);
* printed arithmetic holds (NOI - capital = cash flow, EGI - opex = NOI);
* the printed cash flows, discounted with plain conventions at the printed rate,
  reproduce the published value (a transcription check, not the WP8b band test);
* nothing in the repository imports OpenDCF.

Offline: reads only files under ``tests/parity/``.  No engine imports.
"""

from __future__ import annotations

import ast
import hashlib
import html
import re
from functools import cache
from pathlib import Path

import pytest
import yaml

from tests.parity.fixture_schema import Fixture

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
FIXTURES = HERE / "fixtures"
SOURCE = HERE / "source"
MANIFEST = SOURCE / "manifest.yaml"

FIXTURE_PATHS = sorted(FIXTURES.glob("*.yaml"))
IDS = [p.stem for p in FIXTURE_PATHS]

REPLAY_TOL = {"end": 0.0025, "mid": 0.0025, "monthly": 0.01}
"""Relative tolerance of the transcription replay.  Wide enough for whole-dollar
printing, narrow enough to catch a wrong row or a dropped year."""


# ---------------------------------------------------------------- loaders


@cache
def manifest() -> dict[str, dict]:
    data = yaml.safe_load(MANIFEST.read_text())
    return {row["file"]: row for row in data["sources"]}


@cache
def load_raw(path: Path) -> dict:
    return yaml.safe_load(path.read_text())


@cache
def load(path: Path) -> Fixture:
    return Fixture.model_validate(load_raw(path))


def _html_to_text(raw: str) -> str:
    t = re.sub(r"(?is)<(script|style).*?</\1>", "", raw)
    t = re.sub(r"(?i)</(tr|p|div|h\d)>|<br\s*/?>", "\n", t)
    t = re.sub(r"(?i)</t[dh]>", " | ", t)
    t = re.sub(r"<[^>]+>", "", t)
    return html.unescape(t).replace("\xa0", " ")


@cache
def source_text(file: str, pages: tuple[int, ...] | None) -> str:
    """Text of a source document: whole file for text/HTML, the given pages for PDF."""
    path = SOURCE / file
    if file.endswith(".pdf"):
        import pdfplumber

        with pdfplumber.open(path) as pdf:
            # Two reading orders: positional (default) and text flow.  Text flow recovers
            # tables printed with slightly skewed baselines (the BBG reports on TASE).
            return "\n".join(
                (pdf.pages[p - 1].extract_text() or "") + "\n" + (pdf.pages[p - 1].extract_text(use_text_flow=True) or "")
                for p in pages or ()
            )
    raw = path.read_text(encoding="latin-1")
    return _html_to_text(raw) if file.endswith((".htm", ".html")) else raw


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def _printed_forms(x: float) -> list[str]:
    """Ways a whole-dollar or decimal figure is printed (thousands separators)."""
    a = abs(x)
    if float(a).is_integer():
        return [f"{int(a):,}"]
    return [f"{a:,.2f}", f"{a:,.1f}".rstrip("0").rstrip(".") if a < 1000 else f"{a:,.2f}"]


def _found(text: str, x: float) -> bool:
    for form in _printed_forms(x):
        if re.search(r"(?<![\d,])" + re.escape(form) + r"(?!\d|,\d)", text):
            return True
    return False


def _resolve(raw: dict, dotted: str):
    cur = raw
    for part in dotted.split("."):
        m = re.fullmatch(r"(\w+)(?:\[(\d+)\])?", part)
        if m is None or not isinstance(cur, dict) or m.group(1) not in cur:
            return None
        cur = cur[m.group(1)]
        if m.group(2) is not None:
            cur = cur[int(m.group(2))]
    return cur


def _numbers_in(printed: str) -> list[tuple[float, int, bool]]:
    """(value, decimals, is_percent) of every number in a printed string."""
    out = []
    for m in re.finditer(r"(?<![\d.])([\d,]*\d(?:\.(\d+))?)\s*\)?\s*(%)?", printed):
        out.append((float(m.group(1).replace(",", "")), len(m.group(2) or ""), m.group(3) is not None))
    return out


# ---------------------------------------------------------------- catalog


def test_fixtures_exist():
    assert FIXTURE_PATHS, "no parity fixtures transcribed"


def test_source_manifest_checksums():
    files = {p.name for p in SOURCE.iterdir() if p.is_file() and p.name != "manifest.yaml"}
    assert files == set(manifest()), "source/ and manifest.yaml list different files"
    for name, row in manifest().items():
        data = (SOURCE / name).read_bytes()
        assert hashlib.sha256(data).hexdigest() == row["sha256"], name
        assert len(data) == row["bytes"], name
        assert row["source_url"].startswith("https://"), name


@pytest.mark.parametrize("path", FIXTURE_PATHS, ids=IDS)
def test_every_fixture_has_source_url_and_schema(path: Path):
    fx = load(path)
    assert fx.id == path.stem
    row = manifest().get(fx.source.file)
    assert row is not None, f"{fx.source.file} not in source/manifest.yaml"
    assert fx.source_url == row["source_url"]
    assert fx.accession == row["accession"]
    assert fx.source.sha256 == row["sha256"]
    assert fx.source.authority == row["authority"]
    if fx.source.pages:
        import pdfplumber

        with pdfplumber.open(SOURCE / fx.source.file) as pdf:
            assert max(fx.source.pages) <= len(pdf.pages)


@pytest.mark.parametrize("path", FIXTURE_PATHS, ids=IDS)
def test_printed_figures_found_in_source(path: Path):
    fx = load(path)
    pages = tuple(fx.source.pages) if fx.source.pages else None
    text = source_text(fx.source.file, pages)
    missing: list[str] = []
    p = fx.published
    raw = load_raw(path)
    for dotted, expr in fx.derived.items():
        if not re.fullmatch(r"[\d,.\s+\-()]+", expr):
            missing.append(f"derived {dotted}: only + and - of printed numbers allowed")
            continue
        operands = [float(t.replace(",", "")) for t in re.findall(r"\d[\d,]*(?:\.\d+)?", expr)]
        missing += [f"derived {dotted} operand {o}" for o in operands if not _found(text, o)]
        value = eval(expr.replace(",", ""), {"__builtins__": {}})  # digits, + - ( ) only (checked above)
        if abs(value - (_resolve(raw, dotted) or 0)) > 0.5:
            missing.append(f"derived {dotted}: {expr} != {_resolve(raw, dotted)}")
    for key, series in p.annual.items():
        for i, x in enumerate(series):
            if f"published.annual.{key}[{i}]" in fx.derived:
                continue
            if x not in (None, 0) and not _found(text, x):
                missing.append(f"annual.{key}[{i}]={x}")
    for key in ("value", "concluded_value", "reversion_net", "noi_terminal"):
        x = getattr(p, key)
        if x is not None and not _found(text, x):
            missing.append(f"published.{key}={x}")
    for k, x in fx.opex_year1.items():
        parts = fx.opex_year1_components.get(k, [x])
        for part in parts:
            if part and not _found(text, part):
                missing.append(f"opex_year1.{k}={part}")
    for row in fx.rent_roll:
        if not _found(text, row.area_sf):
            missing.append(f"rent_roll[{row.suite_id}].area_sf={row.area_sf}")
    assert not missing, f"figures not found in {fx.source.file}: {missing}"


@pytest.mark.parametrize("path", FIXTURE_PATHS, ids=IDS)
def test_evidence_matches_source_and_fixture(path: Path):
    fx = load(path)
    raw = load_raw(path)
    full_pages = tuple(fx.source.pages) if fx.source.pages else None
    problems: list[str] = []
    for ev in fx.evidence:
        pages = (ev.page,) if ev.page is not None else full_pages
        text = _norm(source_text(fx.source.file, pages))
        if _norm(ev.printed) not in text:
            problems.append(f"{ev.field}: {ev.printed!r} not in source")
        target = _resolve(raw, ev.field)
        if isinstance(target, (int, float)) and not isinstance(target, bool):
            match = [
                (v, dec, pct)
                for v, dec, pct in _numbers_in(ev.printed)
                if abs(v - (target * 100 if pct else abs(target))) <= 1e-9 * max(1.0, abs(target) * 100)
            ]
            if not match:
                problems.append(f"{ev.field}: printed {ev.printed!r} does not contain fixture value {target}")
                continue
            _, dec, pct = match[0]
            if ev.field == "published.discount_rate" and pct and dec != fx.published.discount_rate_decimals:
                problems.append(f"discount_rate_decimals {fx.published.discount_rate_decimals} != printed {dec}")
            if ev.field == "published.exit_cap" and pct and dec != fx.published.exit_cap_decimals:
                problems.append(f"exit_cap_decimals {fx.published.exit_cap_decimals} != printed {dec}")
    assert not problems, problems


@pytest.mark.parametrize("path", FIXTURE_PATHS, ids=IDS)
def test_printed_arithmetic_identities(path: Path):
    a = load(path).published.annual
    bad: list[str] = []
    n = len(a["cash_flow"])
    if "capital" in a:
        for i in range(n):
            diff = a["noi"][i] - (a["capital"][i] or 0) - a["cash_flow"][i]
            if abs(diff) > 2:
                bad.append(f"year {i + 1}: noi - capital - cash_flow = {diff}")
    if "egi" in a and "opex" in a:
        for i in range(min(len(a["egi"]), len(a["opex"]), len(a["noi"]))):
            diff = a["egi"][i] - a["opex"][i] - a["noi"][i]
            if abs(diff) > 2:
                bad.append(f"year {i + 1}: egi - opex - noi = {diff}")
    assert not bad, bad


TIER_B_IDS = [p.stem for p in FIXTURE_PATHS if load_raw(p).get("tier") == "B"]
TIER_B_PATHS = [p for p in FIXTURE_PATHS if p.stem in TIER_B_IDS]


@pytest.mark.parametrize("path", TIER_B_PATHS, ids=TIER_B_IDS)
def test_rent_roll_area_and_rent_totals(path: Path):
    """Rent roll area adds to NRA; annualized contract rent is near year-1 base rent (catches a wrong rent_basis)."""
    fx = load(path)
    rows = [r for r in fx.rent_roll if r.suite_id not in fx.superseded_suites]
    assert set(fx.superseded_suites) <= {r.suite_id for r in fx.rent_roll}
    area = sum(r.area_sf for r in rows)
    assert fx.nra_sf, "Tier B fixtures need nra_sf"
    assert abs(area / fx.nra_sf - 1) <= 0.01, f"rent roll area {area:,.0f} vs nra_sf {fx.nra_sf:,.0f}"
    if fx.rent_check_waiver is None:
        rent = sum(r.normalized_annual_rent() for r in rows)
        base1 = fx.published.annual["base_rent"][0]
        assert abs(rent / base1 - 1) <= 0.25, f"rent roll rent {rent:,.0f} vs year-1 base rent {base1:,.0f}"


def _replay(fx: Fixture) -> float:
    p = fx.published
    r, n = p.discount_rate, p.hold_years
    cf = [float(x) for x in p.annual["cash_flow"]]
    if p.reversion_net is not None:
        rev = p.reversion_net
    else:
        rev = p.terminal_noi() / p.exit_cap * (1 - (p.selling_cost or 0.0))
    if p.timing == "end":
        pv = sum(c * (1 + r) ** -(t + 1) for t, c in enumerate(cf))
    elif p.timing == "mid":
        pv = sum(c * (1 + r) ** -(t + 0.5) for t, c in enumerate(cf))
    else:
        pv = sum(c / 12 * (1 + r) ** -((12 * t + k) / 12) for t, c in enumerate(cf) for k in range(1, 13))
    return pv + rev * (1 + r) ** -n


@pytest.mark.parametrize("path", FIXTURE_PATHS, ids=IDS)
def test_printed_cash_flows_replay_to_published_value(path: Path):
    fx = load(path)
    if fx.replay is not None:
        pytest.xfail(f"documented replay gap: {fx.replay.get('reason')}")
    v = _replay(fx)
    err = v / fx.published.value - 1
    assert abs(err) <= REPLAY_TOL[fx.published.timing.value], (
        f"replay {v:,.0f} vs published {fx.published.value:,.0f} ({err:+.4%})"
    )


# ---------------------------------------------------------------- licence hygiene

_SCAN_DIRS = ("avm", "tests", "scripts")
_BANNED_TOP = {"opendcf", "src"}


def _repo_py_files() -> list[Path]:
    out: list[Path] = []
    for d in _SCAN_DIRS:
        root = REPO / d
        if root.exists():
            out += [p for p in root.rglob("*.py") if ".venv" not in p.parts]
    return sorted(out)


def test_no_opendcf_imports():
    offenders: list[str] = []
    for path in _repo_py_files():
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            elif isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) in (
                "import_module",
                "__import__",
            ):
                names = [a.value for a in node.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
            for name in names:
                top = name.split(".")[0].lower()
                if top in _BANNED_TOP or "opendcf" in name.lower():
                    offenders.append(f"{path.relative_to(REPO)}:{node.lineno} imports {name}")
    assert not offenders, offenders


def test_fixtures_do_not_reference_opendcf_files():
    for path in FIXTURE_PATHS:
        text = path.read_text().lower()
        assert "tests/integration/test_published" not in text, path.name
        assert "opendcf/" not in text, path.name
