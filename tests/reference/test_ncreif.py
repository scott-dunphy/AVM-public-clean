"""WP4 acceptance: NCREIF series loading and cut resolution (C.7, B.10). Synthetic series only."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from avm.contracts import NCREIF_PROPERTY_TYPES, CbsaNcreifRow, Config, IndexConfig, IndexSeries, NcreifRow
from avm.reference import ncreif
from avm.reference.geo import Geo
from avm.reference.ncreif import ALL_PROPERTY_TYPE, NcreifSeriesMissing, NcreifStore

REPO = Path(__file__).resolve().parents[2]
QUARTERS = (20251, 20252, 20253, 20254, 20261, 20262, 20263)


def row(ptype="Office", sub=None, level="cbsa", code="12345", cv="2020", q=20251, count=25, inc=0.012, cap=0.003, vintage="2026Q3"):
    return NcreifRow(
        vintage=vintage, yyyyq=q, property_type=ptype, property_subtype=sub, geo_level=level, geo_code=code,
        cbsa_vintage=cv, income_return=inc, capital_return=cap, price_change=cap + 0.001, total_return=inc + cap,
        cap_rate=0.06, prop_count=count,
    )  # fmt: skip


def cut(quarters=QUARTERS, **kw):
    return [row(q=q, **kw) for q in quarters]


def test_fallback_levels_and_prop_count(module_factory):
    mall = module_factory(key="mall", ncreif_type="Retail", ncreif_subtype="Retail: Mall")
    geo = Geo(crosswalk_rows=[CbsaNcreifRow(cbsa_code="12345", cbsa_vintage="2020", ncreif_cbsa_or_div="12344",
                                            ncreif_division="SW", ncreif_region="S", state="TX")])
    rows = (
        cut(ptype="Retail", sub="Retail: Mall", code="12344", count=5)  # rank 0: thin
        + cut(ptype="Retail", code="12344", quarters=QUARTERS[1:])  # rank 1: incomplete
        + cut(ptype="Retail", sub="Retail: Mall", level="division", code="SW", count=30)  # rank 2: chosen
        + cut(ptype="Retail", level="division", code="SW", count=40)  # rank 3: fallback 1
        + cut(ptype="Retail", level="region", code="S", count=50)  # rank 4: fallback 2
        + cut(ptype="Retail", level="national", code="US", count=500)  # rank 6: beyond two fallbacks
    )
    store = NcreifStore(rows)
    res = ncreif.resolve_series(mall, "12345", 20251, 20263, "2026Q3", Config(), store=store, geo=geo)
    s = res.series
    assert (s.cut.level_rank, s.cut.description) == (2, "Retail: Mall x Division SW")
    assert [f.cut.level_rank for f in s.fallbacks] == [3, 4]
    assert [f.cut.description for f in s.fallbacks] == ["Retail x Division SW", "Retail x Region S"]
    assert all(f.fallbacks == () for f in s.fallbacks)
    assert s.quarters == QUARTERS and s.last_published == 20263
    # rank 1 has some but not all quarters: skipped, but never silently (listed on the series and flagged V-IN-32)
    assert s.skipped_cuts == ("Retail x CBSAorDiv 12344: missing [20251]",)
    assert [(f.rule_code, f.severity.value) for f in res.flags] == [("V-IN-32", "warn")]
    assert "skipped incomplete cut Retail x CBSAorDiv 12344: missing [20251]" in res.flags[0].message
    # a lower minimum count accepts the thin CBSA cut (rank 0)
    res2 = ncreif.resolve_series(mall, "12345", 20251, 20263, "2026Q3", IndexConfig(min_prop_count=5), store=store, geo=geo)
    assert res2.series.cut.level_rank == 0 and res2.series.cut.geo_code == "12344"
    # every complete cut thin -> first complete cut with V-IN-32
    thin = NcreifStore(cut(ptype="Retail", sub="Retail: Mall", code="12344", count=4) + cut(ptype="Retail", level="national", code="US", count=10))
    res3 = ncreif.resolve_series(mall, "12345", 20251, 20263, "2026Q3", Config(), store=thin, geo=geo)
    assert res3.series.cut.level_rank == 0
    assert [(f.rule_code, f.severity.value, f.approach.value) for f in res3.flags] == [("V-IN-32", "warn", "index")]
    # national resolution warns even with plenty of properties; all-property national is the last level
    nat = NcreifStore(cut(ptype=ALL_PROPERTY_TYPE, level="national", code="US", count=900))
    res4 = ncreif.resolve_series(mall, "12345", 20251, 20263, "2026Q3", Config(), store=nat, geo=geo)
    assert (res4.series.cut.level_rank, res4.series.cut.description) == (7, "All property national")
    assert [f.rule_code for f in res4.flags] == ["V-IN-32"]
    # as-of beyond the last published quarter: stops at q_last; lag > 2 quarters warns V-IN-31
    res5 = ncreif.resolve_series(mall, "12345", date(2025, 2, 1), date(2027, 6, 30), "2026Q3", Config(), store=store, geo=geo)
    assert res5.series.quarters[-1] == 20263
    assert [(f.rule_code, f.observed) for f in res5.flags] == [("V-IN-32", 30.0), ("V-IN-31", 3.0)]  # V-IN-32: rank 1 skipped


def test_invalid_quarter_left_out_flags_loans_that_would_use_the_cut(module_factory):
    """A subtype cut with one quarter left out of the build (e.g. Operating Land NOI growth <= -100%) is skipped
    with a visible V-IN-32, both from the resolver and from the input rule that reads the series."""
    import avm.validation.rules_input  # noqa: F401  (registers the input rules)
    from avm.validation.context import InputContext
    from avm.validation.registry import RULES, RuleParams

    land = module_factory(key="land", ncreif_type="Other", ncreif_subtype="Other: Operating Land")
    rows = cut(ptype="Other", sub="Other: Operating Land", level="national", code="US", count=40, quarters=QUARTERS[:2] + QUARTERS[3:])
    rows += cut(ptype="Other", level="national", code="US", count=150)
    res = ncreif.resolve_series(land, None, 20251, 20263, "2026Q3", Config(), store=NcreifStore(rows))
    assert res.series.cut.description == "Other national"
    assert res.series.skipped_cuts == ("Other: Operating Land national: missing [20253]",)
    assert "skipped incomplete cut Other: Operating Land national: missing [20253]" in res.flags[0].message
    hits = RULES["V-IN-32"].check(InputContext(series=res.series), RuleParams(threshold=None, config=Config()))
    assert any("NCREIF cut skipped as incomplete: Other: Operating Land national: missing [20253]" in h.message for h in hits)
    # no partial cut -> nothing listed, and the series dump (input_hash) is unchanged
    ok = ncreif.resolve_series(land, None, 20251, 20263, "2026Q3", Config(), store=NcreifStore(cut(ptype="Other", level="national", code="US", count=150)))
    assert ok.series.skipped_cuts == () and "skipped_cuts" not in ok.series.model_dump(mode="json")


def test_exact_property_type_strings(module_factory):
    assert NCREIF_PROPERTY_TYPES == ("Residential", "Industrial", "Office", "Retail", "Hotel", "Self Storage", "Seniors Housing", "Other")
    for bad in ("Self-Storage", "O", "A", "office", "Apartment"):
        with pytest.raises(ValueError):
            NcreifStore([row(ptype=bad, level="national", code="US")])
    with pytest.raises(ValueError):  # subtype must carry its type prefix
        NcreifStore([row(ptype="Other", sub="Data Center", level="national", code="US")])
    # lookups use the module's exact strings: a hyphenated module string finds nothing
    store = NcreifStore(cut(ptype="Self Storage", level="national", code="US"))
    good = module_factory(key="self_storage", ncreif_type="Self Storage")
    bad = module_factory(key="self_storage", ncreif_type="Self-Storage")
    assert ncreif.series_for(good, None, 20251, 20263, "2026Q3", store=store).cut.property_type == "Self Storage"
    with pytest.raises(NcreifSeriesMissing):
        ncreif.series_for(bad, None, 20251, 20263, "2026Q3", store=store)
    # property subtype overrides the module's only within the same NPI type
    office = module_factory()
    st = NcreifStore(cut(ptype="Office", sub="Office: Central Business District", level="national", code="US")
                     + cut(ptype="Office", level="national", code="US"))
    s = ncreif.series_for(office, None, 20251, 20263, "2026Q3", store=st, subtype="Office: Central Business District")
    assert (s.cut.level_rank, s.cut.property_subtype) == (5, "Office: Central Business District")
    s2 = ncreif.series_for(office, None, 20251, 20263, "2026Q3", store=st, subtype="Retail: Mall")
    assert s2.cut.level_rank == 6


def test_cbsa_vintage_crosswalk(module_factory, tmp_path, monkeypatch):
    """Chicago-style re-coding: 2010 CBSAorDiv 16974 became 16984 under 2020-Census CBSAs."""
    xw = [
        CbsaNcreifRow(cbsa_code="16980", cbsa_vintage="2010", ncreif_cbsa_or_div="16974", ncreif_division="EN", ncreif_region="M", state="IL"),
        CbsaNcreifRow(cbsa_code="16980", cbsa_vintage="2020", ncreif_cbsa_or_div="16984", ncreif_division="EN", ncreif_region="M", state="IL"),
    ]
    geo = Geo(crosswalk_rows=xw)
    office = module_factory()
    old = cut(code="16974", cv="2010", inc=0.010)
    new = cut(code="16984", cv="2020", inc=0.020)
    # 2020 coding preferred when the series uses it
    s = ncreif.series_for(office, "16980", 20251, 20263, "2026Q3", store=NcreifStore(old + new), geo=geo)
    assert (s.cut.geo_code, s.cut.cbsa_vintage.value, s.income_return[0]) == ("16984", "2020", 0.020)
    assert s.cut.description == "Office x CBSAorDiv 16984"
    # a 2010-coded series is still found through the 2010 crosswalk row
    s2 = ncreif.series_for(office, "16980", 20251, 20263, "2026Q3", store=NcreifStore(old), geo=geo)
    assert (s2.cut.geo_code, s2.cut.cbsa_vintage.value) == ("16974", "2010")
    # the raw CBSA code is not a CBSAorDiv for a divided metro: nothing at CBSA level without the crosswalk mapping
    with pytest.raises(NcreifSeriesMissing):
        ncreif.series_for(office, "16980", 20251, 20263, "2026Q3", store=NcreifStore(cut(code="16980")), geo=geo)
    with pytest.raises(ValueError):  # one row per CBSA per vintage
        Geo(crosswalk_rows=xw + xw[:1])
    # contract call with defaults: store and crosswalk both come from the data root
    root = tmp_path / "root" / "reference"
    (root / "geo").mkdir(parents=True)
    (root / "ncreif").mkdir(parents=True)
    (root / "geo" / "cbsa_ncreif.csv").write_text(
        "cbsa_code,cbsa_vintage,ncreif_cbsa_or_div,ncreif_division,ncreif_region,state\n16980,2020,16984,EN,M,IL\n"
    )
    cols = list(NcreifRow.model_fields)
    with (root / "ncreif" / "ncreif_series.csv").open("w") as f:
        f.write(",".join(cols) + "\n")
        for r in new:
            d = r.model_dump(mode="json")
            f.write(",".join("" if d.get(c) is None else str(d[c]) for c in cols) + "\n")  # mvi is absent from the dump when None
    monkeypatch.setenv("AVM_DATA_ROOT", str(tmp_path / "root"))
    s3 = ncreif.series_for(office, "16980", 20251, 20263, "2026Q3")
    assert (s3.cut.geo_code, s3.cut.level_rank) == ("16984", 1)


def test_missing_quarter_fails_v_in_30(module_factory, tmp_path):
    office = module_factory()
    holey = [r for r in cut(code="12345") + cut(level="national", code="US") if r.yyyyq != 20253]
    res = ncreif.resolve_series(office, "12345", 20251, 20263, "2026Q3", Config(), store=NcreifStore(holey))
    assert res.series is None
    [f] = res.flags
    assert (f.rule_code, f.severity.value, f.approach.value) == ("V-IN-30", "fail", "index")
    with pytest.raises(NcreifSeriesMissing) as ei:
        ncreif.series_for(office, "12345", 20251, 20263, "2026Q3", store=NcreifStore(holey))
    assert ei.value.flag.rule_code == "V-IN-30"
    # the hole only matters inside [q0, q_end]
    assert ncreif.series_for(office, "12345", 20254, 20263, "2026Q3", store=NcreifStore(holey)).quarters[0] == 20254
    # absent (licensed, git-ignored) file: index drops cleanly instead of crashing
    assert NcreifStore.try_load(tmp_path / "ncreif_series.csv") is None
    res2 = ncreif.resolve_series(office, "12345", 20251, 20263, "2026Q3", Config(), store=None)
    assert res2.series is None and res2.flags[0].rule_code == "V-IN-30"
    # unknown vintage
    res3 = ncreif.resolve_series(office, "12345", 20251, 20263, "2025Q4", Config(), store=NcreifStore(holey))
    assert res3.series is None and res3.flags[0].rule_code == "V-IN-30"


def test_total_equals_income_plus_capital(write_csv):
    cols = list(NcreifRow.model_fields)
    good = row(level="national", code="US").model_dump(mode="json")
    good["property_subtype"] = ""
    p = write_csv("ok.csv", cols, [good])
    assert NcreifStore.load(p).vintages() == ("2026Q3",)
    bad = dict(good, total_return=good["total_return"] + 0.001)
    with pytest.raises(ValueError, match="total_return"):
        NcreifStore.load(write_csv("bad.csv", cols, [bad]))
    # builder formulas (C.7) produce consistent rows
    r = ncreif.series_row_from_sums(
        vintage="2026Q3", yyyyq=20263, property_type="Office", property_subtype=None, geo_level="national", geo_code="US",
        cbsa_vintage="2020", noi=100.0, mv=10150.0, mv_lag1=10000.0, capex=20.0, psales=5.0, denom=10000.0,
        prop_count=300,
    )  # fmt: skip
    assert r.income_return == pytest.approx(0.01)
    assert r.capital_return == pytest.approx((10150 - 10000 - 20 + 5) / 10000)
    assert r.price_change == pytest.approx((10150 - 10000 + 5) / 10000)
    assert r.total_return == pytest.approx(r.income_return + r.capital_return)
    assert r.cap_rate == pytest.approx(100 / 10155 * 4)


def test_mvi_column_builder_and_store(write_csv, module_factory):
    """Optional MVI sums: mvi = (MV - MVLag1 + PSales) / MVLag1; blank -> None; a cut gets mvi only when every quarter has it."""
    kw = dict(vintage="2026Q3", yyyyq=20263, property_type="Office", property_subtype=None, geo_level="national", geo_code="US",
              cbsa_vintage="2020", noi=100.0, mv=10150.0, mv_lag1=10000.0, capex=20.0, psales=5.0, denom=10000.0,
              prop_count=300)  # fmt: skip
    assert ncreif.series_row_from_sums(**kw).mvi is None
    r = ncreif.series_row_from_sums(**kw, mvi_mv=9900.0, mvi_mv_lag1=9800.0, mvi_psales=4.0)
    assert r.mvi == pytest.approx((9900 - 9800 + 4) / 9800)
    cols = list(NcreifRow.model_fields)
    assert "mvi" in cols and "mvi" not in row().model_dump(mode="json")
    full = [dict(row(q=q, level="national", code="US").model_dump(mode="json"), property_subtype="", mvi=0.002) for q in QUARTERS]
    s = ncreif.series_for(module_factory(), None, date(2025, 2, 10), date(2026, 9, 30), "2026Q3", Config(),
                          store=NcreifStore.load(write_csv("m.csv", cols, full)))  # fmt: skip
    assert s.mvi == (0.002,) * len(QUARTERS)
    part = [dict(d, mvi="") if i == 3 else d for i, d in enumerate(full)]
    s2 = ncreif.series_for(module_factory(), None, date(2025, 2, 10), date(2026, 9, 30), "2026Q3", Config(),
                           store=NcreifStore.load(write_csv("p.csv", cols, part)))  # fmt: skip
    assert s2.mvi is None


def test_golden_office_series_matches(module_factory):
    """WP5's golden engine input: its ``ncreif`` block is ``series_for`` output (recipe.md)."""
    ei = json.loads((REPO / "tests" / "golden" / "office_001" / "engine_input.json").read_text())
    store = NcreifStore.load(REPO / "tests" / "golden" / "_shared" / "ncreif_series.csv")
    s = ncreif.series_for(module_factory(), "99901", date(2024, 8, 15), date(2026, 9, 30), "2026Q3", Config(), store=store)
    assert s == IndexSeries.model_validate(ei["ncreif"])


def test_ncreif_folder_holds_no_credentials():
    """Every NCREIF file may be committed to the private repositories (user decision, 2026-11-25; the .gitignore
    exclusion was removed).  What must never be committed is a credential: no file named like one, and no file in the
    folder that holds a password, token, API key, secret, bearer header or private-key block.  The licence stays
    unconfirmed for anything beyond the private repositories (its status note was deleted 2026-11-27)."""
    folder = REPO / "avm_data" / "reference" / "ncreif"
    files = [p for p in folder.rglob("*") if p.is_file()]
    # git-ignored copies made by the web app (2026-11-28) are never committed, so they are outside this check: the
    # Excel export of the series (a binary workbook) and the uploads kept for audit
    files = [p for p in files if "uploads" not in p.relative_to(folder).parts
             and not (p.name.startswith("ncreif_series_export") and p.suffix == ".xlsx")]
    assert files, "the NCREIF folder should hold its README and licence note"
    suspicious_names = ("cred", "secret", "token", "password", ".env", ".pem", ".key", ".p12", ".pfx")
    named = [p.relative_to(folder).as_posix() for p in files if any(s in p.name.lower() for s in suspicious_names)]
    assert not named, named
    markers = ("password", "passwd", "api_key", "apikey", "secret", "bearer ", "access_token", "refresh_token",
               "begin private key", "begin rsa private key")
    leaked = []
    for p in files:
        try:
            text = p.read_text(encoding="utf-8").lower()
        except UnicodeDecodeError:
            leaked.append(f"{p.relative_to(folder).as_posix()}: not UTF-8 text")
            continue
        leaked += [f"{p.relative_to(folder).as_posix()}: {m}" for m in markers if m in text]
    assert not leaked, leaked
    assert Config().index.embed_series is False
