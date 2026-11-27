"""Layout model checks the G test names do not cover: closed-form tabs reproduce the JSON when
recalculated from inputs, formulas are wired to the input cells, the series switch (H.1) works."""

from __future__ import annotations

import pytest

from avm.reporting import layout

from .conftest import VARIANTS, embed_dict, restamp, sample_dict


def pure(result, overrides=None):
    book = layout.build(result)
    return book, book.named_values(book.evaluate("pure", overrides))


@pytest.mark.parametrize("variant", ["office", "embed_series", "quarterly"])
def test_closed_form_tabs_recalculate_to_json(variant_results, variant):
    """InPlaceCap, Indexing and Bridge are closed-form from inputs (NOTES.md hand calc): pure recalc == JSON."""
    r = variant_results[variant]
    _, nv = pure(r)
    assert nv["Val_Cap"] == pytest.approx(r.in_place.value, abs=1e-6)
    assert nv["NOI_InPlace"] == pytest.approx(r.in_place.noi_in_place, abs=1e-6)
    assert nv["Rate_CapInPlace"] == pytest.approx(r.in_place.cap_rate, abs=1e-12)
    assert nv["Idx_A"] == pytest.approx(r.indexing.A, rel=1e-12)
    assert nv["Val_Index"] == pytest.approx(r.indexing.value, abs=1e-6)
    assert nv["Bridge_Check"] == 0


@pytest.mark.parametrize("variant", ["office", "embed_series"])
def test_index_value_is_v0_times_a_with_no_property_adjustment_rows(variant_results, variant):
    """B.10: Val_Index = V0 x A on market value changes only; no NOI growth, adj or adjusted-value rows."""
    r = variant_results[variant]
    ix = r.indexing
    book = layout.build(r)
    vals = book.evaluate("pure")
    nv = book.named_values(vals)
    assert nv["Val_Index"] == pytest.approx(ix.v0 * ix.A, rel=1e-12)
    assert nv["Val_Index"] == pytest.approx(ix.value, rel=1e-12)
    assert not {"ix.vadj", "ix.adj", "ix.P", "ix.M", "ix.C", "in.lambda", "in.adj_min", "in.adj_max"} & set(book.anchors)
    assert "Idx_Adj" not in book.names
    vsh, vrow, _ = book.anchors["ix.value"]
    assert book.cell_at(vsh, vrow, 0).value == "Indexed value V0 x A (market value change only)"
    labels = " ".join(str(c.value) for c in book.sheets["Indexing"].cells.values() if c.kind in ("label", "header"))
    assert "M_noi" not in labels and "NOI growth" not in labels and "P_noi" not in labels


def test_configured_basis_row_only_on_mvi_fallback():
    """basis mvi configured but the series has no MVI: the Indexing tab shows the configured basis next to the one used."""
    label = "Configured basis (not in the NCREIF series; basis above used instead)"
    d = sample_dict()
    d["inputs"]["settings"]["index"]["basis"] = "mvi"
    r = restamp(d)
    assert r.indexing.basis.value == "capital_return"
    book = layout.build(r)
    sh, row, _ = book.anchors["ix.v0"]
    found = [rr for rr in range(0, row + 20) if (c := book.cell_at(sh, rr, 0)) is not None and c.value == label]
    assert len(found) == 1 and book.cell_at(sh, found[0], 2).value == "mvi"
    pd_ = sample_dict()
    pd_["inputs"]["settings"]["index"]["basis"] = "capital_return"  # configured == used: no extra row
    plain = layout.build(restamp(pd_))
    assert not [rr for rr in range(0, row + 20) if (c := plain.cell_at(sh, rr, 0)) is not None and c.value == label]


def test_mvi_basis_recalculates_from_embedded_series():
    """basis mvi with the series embedded: cumulative A is the product of the a_q (= MVI) column, Val_Index = V0 x A."""
    d = embed_dict()
    mvi = [x + 0.0005 for x in d["indexing"]["a_q"]]
    d["inputs"]["ncreif"]["mvi"] = mvi
    d["inputs"]["settings"]["index"]["basis"] = "mvi"
    ix = d["indexing"]
    a = (1 + mvi[0]) ** ix["w0"]
    for x in mvi[1:-1]:
        a *= 1 + x
    a *= (1 + mvi[-1]) ** ix["w1"]
    ix.update(basis="mvi", a_q=mvi, A=a, value_market=ix["v0"] * a, value=ix["v0"] * a)
    r = restamp(d)
    _, nv = pure(r)
    assert nv["Idx_A"] == pytest.approx(a, rel=1e-12)
    assert nv["Val_Index"] == pytest.approx(ix["v0"] * a, rel=1e-12)


def test_hand_calc_values(variant_results, golden_dir):
    import json

    hc = json.loads((golden_dir / "office_001" / "expected_hand_calc.json").read_text())
    _, nv = pure(variant_results["embed_series"])
    assert nv["Val_Cap"] == pytest.approx(hc["in_place"]["value"], abs=1e-6)
    assert nv["Val_Index"] == pytest.approx(hc["indexing"]["value"], abs=1e-6)


def test_embed_series_switch(variant_results):
    """Default (embed_series false): no quarterly series printed, A is a static value. True: A is a live product."""
    off = layout.build(variant_results["office"])
    on = layout.build(variant_results["embed_series"])
    a_q = variant_results["office"].indexing.a_q
    printed = lambda b: [c.value for c in b.sheets["Indexing"].cells.values() if c.kind == "input"]  # noqa: E731
    assert not set(a_q) & set(printed(off)) - {0.0}
    assert set(a_q) <= set(printed(on))
    s, r, c, _, _ = off.names["Idx_A"]
    assert off.sheets[s].cells[(r, c)].kind == "static"
    s, r, c, _, _ = on.names["Idx_A"]
    assert on.sheets[s].cells[(r, c)].kind == "formula"


def test_changing_exit_cap_moves_value_in_model(variant_results):
    """Rate_ExitCap is an input the DCF reads: editing it moves Val_DCF by the closed form."""
    r = variant_results["office"]
    book, base = pure(r)
    _, up = pure(r, {"Rate_ExitCap": r.dcf.exit_cap + 0.005})
    assert up["Val_DCF"] < base["Val_DCF"]
    disc, n = r.dcf.discount_rate, r.dcf.hold_periods
    cf, noi = base["CF_CashFlow"], base["CF_NOI"]
    pv = sum(cf[t - 1] * (1 + disc) ** -t for t in range(1, n + 1))
    v = pv + sum(noi[n:]) / (r.dcf.exit_cap + 0.005) * (1 - r.dcf.selling_cost) * (1 + disc) ** -n
    assert up["Val_DCF"] == pytest.approx(v, rel=1e-12)
    assert up["NOI_Terminal"] == pytest.approx(sum(noi[n:]), rel=1e-12)
    _, dr = pure(r, {"Rate_Discount": r.dcf.discount_rate + 0.01})
    assert dr["Val_DCF"] < base["Val_DCF"]
    assert dr["Val_Reconciled"] != base["Val_Reconciled"]


@pytest.mark.parametrize("variant", sorted(VARIANTS))
def test_every_formula_evaluates(variant_results, variant):
    """No #REF!/#VALUE!/#DIV/0! and no circular reference anywhere in the model."""
    book = layout.build(variant_results[variant])
    vals = book.evaluate("pure")
    assert vals and all(not isinstance(v, list) for v in vals.values())


def test_index_dropped_weights(variant_results):
    r = variant_results["index_dropped"]
    _, nv = pure(r)
    assert nv["Val_Index"] is None
    rec = r.reconciliation
    book = layout.build(r)
    cached = book.named_values(book.evaluate("cached"))
    assert cached["Val_Reconciled"] == pytest.approx(rec.value, rel=1e-12)
    assert cached["Checks_AllPass"] is True


def test_quarterly_grid_shape(variant_results):
    r = variant_results["quarterly"]
    _, nv = pure(r)
    assert len(nv["CF_NOI"]) == 44


def test_exit_cap_input_is_the_cell_the_dcf_reads(variant_results):
    """Rate_ExitCap is the exit_cap_rate input itself (overrides land on it); spread form is a live formula."""
    r = variant_results["office"]
    book = layout.build(r)
    assert book.names["Rate_ExitCap"][:3] == book.anchors["as.exit_cap_rate"]
    base = book.named_values(book.evaluate("pure"))
    moved = book.named_values(book.evaluate("pure", {"as.exit_cap_rate": 0.075}))
    assert moved["Val_DCF"] < base["Val_DCF"]
    d = sample_dict()
    a = d["inputs"]["assumptions"]
    a["exit_cap_spread"] = {"value": 0.005, "unit": "rate", "prov": {"source_type": "library"}}
    a["exit_cap_rate"] = None
    spread = layout.build(restamp(d))
    vals = spread.named_values(spread.evaluate("pure"))
    assert vals["Rate_ExitCap"] == pytest.approx(0.07)
    wider = spread.named_values(spread.evaluate("pure", {"as.exit_cap_spread": 0.01}))
    assert wider["Rate_ExitCap"] == pytest.approx(0.075) and wider["Val_DCF"] < vals["Val_DCF"]


def test_series_not_embedded_prints_only_products(variant_results):
    off = layout.build(variant_results["office"])
    labels = [c.value for c in off.sheets["Indexing"].cells.values() if c.kind == "label"]
    assert "Cumulative income return I" not in labels and not any("Property count" in str(x) for x in labels)
    assert "Appreciation factor A" in labels


def test_cap_dropped_blank_path(variant_results):
    r = variant_results["cap_dropped"]
    book = layout.build(r)
    cached = book.named_values(book.evaluate("cached"))
    assert cached["Val_Cap"] == "" and cached["Checks_AllPass"] is True
    assert cached["Val_Reconciled"] == pytest.approx(r.reconciliation.value, rel=1e-12)
