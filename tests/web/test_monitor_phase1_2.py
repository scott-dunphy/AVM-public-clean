"""Phase 1 & 2 UI/UX and monitor analytics tests:
- Consistent nav across every HTML page & '/' -> '/monitor'
- Multi-suite tenant pooling in top_tenants, departures, roll_stats, and roll_changes
- Expansions, contractions, shortened leases, retention rate, net absorption, possible renames, rollover shift
- Period-pair rent-roll comparison API (?from_date=...&to_date=...)
- WALT, MTM spread, holdover/expired rollover buckets, maturity & latest valuation enrichment
- Frontend JS bug-fix verification (WALT chart, loan_schedule column keys, clickable flags, valuate ?loan= prefill)
"""

from __future__ import annotations

import pytest

from avm.monitor.detail import rent_rolls, roll_changes, roll_stats
from avm.monitor.metrics import departures, lease_rollover
from avm.store.history import record_history
from avm.store.loan_records import record_loan
from avm.web.app import PAGES, STATIC_DIR


def test_every_html_page_has_consistent_navigation():
    required = ("/monitor", "/valuate", "/batches", "/valuations", "/flags", "/assumptions", "/rent-index")
    for filename in PAGES.values():
        html = (STATIC_DIR / filename).read_text()
        for href in required:
            assert f'href="{href}"' in html, (filename, href)
        assert "not yet wired to valuations" not in html, filename


def test_frontend_phase1_and_phase2_fixes_present():
    tabs = (STATIC_DIR / "monitor_tabs.js").read_text()
    assert "r.stats.walt_years" in tabs
    assert "due_date" in tabs and "begin_balance" in tabs and "end_balance" in tabs
    assert "rolloverWallChart" in tabs
    assert "possible_renames" in tabs and "area_changed" in tabs
    assert "pairSeq" in tabs and "wallCmp" in tabs
    common = (STATIC_DIR / "monitor_common.js").read_text()
    assert "stackedBarChart" in common and "rolloverWallChart" in common
    assert "prior_sf_nra_share" in common and "matYear && !rowMap.has(matYear)" in common
    flags_js = (STATIC_DIR / "flags.js").read_text()
    assert "/monitor/" in flags_js
    val_js = (STATIC_DIR / "valuate.js").read_text()
    assert 'params().get("loan")' in val_js and "/monitor/" in val_js
    mon_js = (STATIC_DIR / "monitor.js").read_text()
    assert "onSort" in mon_js and "driverPills" in mon_js


def test_multi_suite_tenant_pooling_for_concentration_rollover_and_departures():
    rows = [
        {"suite_id": "100", "tenant_name": "Anchor Corp", "status": "occupied", "area_sf": 10_000,
         "rent_annual": 300_000, "rent_psf_year": 30.0, "market_rent_psf_year": 35.0, "lease_exp": "2027-06-30"},
        {"suite_id": "200", "tenant_name": "Anchor  corp", "status": "occupied", "area_sf": 10_000,
         "rent_annual": 300_000, "rent_psf_year": 30.0, "market_rent_psf_year": 35.0, "lease_exp": "2029-06-30"},
        {"suite_id": "300", "tenant_name": "Small LLC", "status": "occupied", "area_sf": 5_000,
         "rent_annual": 200_000, "rent_psf_year": 40.0, "market_rent_psf_year": 35.0, "lease_exp": "2026-03-31"},
        {"suite_id": "400", "tenant_name": None, "status": "vacant", "area_sf": 5_000, "rent_annual": 0},
    ]
    st = roll_stats({"as_of_date": "2026-09-30"}, rows)
    # Anchor Corp holds $600k / $800k = 75% pooled across two suites (previously reported as 37.5% per suite)
    assert st["top_tenant_share"] == pytest.approx(0.75)
    assert st["top5_share"] == pytest.approx(1.0)
    assert st["vacant_sf"] == 5_000
    assert st["expired_count"] == 1
    # Weighted in-place = $800k / 25k SF = $32/SF vs market $35/SF -> -8.57%
    assert st["wtd_market_psf"] == pytest.approx(35.0)
    assert st["mtm_spread"] == pytest.approx((32.0 - 35.0) / 35.0)

    ro = lease_rollover(rows, "2026-09-30")
    assert len(ro["top_tenants"]) == 2
    assert ro["top_tenants"][0]["tenant_name"] == "Anchor Corp"
    assert ro["top_tenants"][0]["suite_id"] == "100, 200"
    assert ro["top_tenants"][0]["area_sf"] == 20_000
    assert ro["top_tenants"][0]["share"] == pytest.approx(0.75)
    assert ro["expired_rent"] == pytest.approx(200_000)
    assert ro["vacant_sf"] == 5_000
    assert ro["walt_years"] is not None and ro["walt_years"] > 0

    dep = departures(rows, [rows[2]])  # Anchor Corp leaves both suites
    assert len(dep["tenants"]) == 1
    assert dep["tenants"][0]["suite_id"] == "100, 200"
    assert dep["tenants"][0]["rent_annual"] == pytest.approx(600_000)
    assert dep["share"] == pytest.approx(0.75)


def test_roll_changes_captures_expansions_contractions_shortened_retention_and_renames():
    prior = {
        "snapshot": {"as_of_date": "2025-09-30"},
        "tenants": [
            {"suite_id": "100", "tenant_name": "Alpha Co", "status": "occupied", "area_sf": 5_000,
             "rent_annual": 150_000, "lease_exp": "2026-06-30"},
            {"suite_id": "200", "tenant_name": "Beta LLC", "status": "occupied", "area_sf": 4_000,
             "rent_annual": 120_000, "lease_exp": "2029-12-31"},
            {"suite_id": "300", "tenant_name": "Gamma Inc", "status": "occupied", "area_sf": 3_000,
             "rent_annual": 90_000, "lease_exp": "2026-03-31"},
            {"suite_id": "400", "tenant_name": "Delta Corp", "status": "occupied", "area_sf": 2_000,
             "rent_annual": 60_000, "lease_exp": "2028-12-31"},
        ],
    }
    latest = {
        "snapshot": {"as_of_date": "2026-09-30"},
        "tenants": [
            # Alpha expanded into Suite 110 and renewed out to 2031
            {"suite_id": "100", "tenant_name": "Alpha Co", "status": "occupied", "area_sf": 5_000,
             "rent_annual": 165_000, "lease_exp": "2031-06-30"},
            {"suite_id": "110", "tenant_name": "Alpha Co", "status": "occupied", "area_sf": 2_500,
             "rent_annual": 82_500, "lease_exp": "2031-06-30"},
            # Beta contracted to 3,000 SF and shortened lease to 2028
            {"suite_id": "200", "tenant_name": "Beta LLC", "status": "occupied", "area_sf": 3_000,
             "rent_annual": 90_000, "lease_exp": "2028-12-31"},
            # Gamma departed (scheduled expiry 2026-03-31)
            # Delta renamed to Delta Corporation LLC on the exact same suite 400
            {"suite_id": "400", "tenant_name": "Delta Corporation LLC", "status": "occupied", "area_sf": 2_000,
             "rent_annual": 62_000, "lease_exp": "2028-12-31"},
            # Brand new tenant Epsilon
            {"suite_id": "500", "tenant_name": "Epsilon Partners", "status": "occupied", "area_sf": 4_000,
             "rent_annual": 140_000, "lease_exp": "2032-09-30"},
        ],
    }
    diff = roll_changes(prior, latest)
    by_ac = {r["tenant_name"]: r for r in diff["area_changed"]}
    assert by_ac["Alpha Co"]["kind"] == "expansion" and by_ac["Alpha Co"]["delta_sf"] == 2_500
    assert by_ac["Beta LLC"]["kind"] == "contraction" and by_ac["Beta LLC"]["delta_sf"] == -1_000
    assert [r["tenant_name"] for r in diff["extended"]] == ["Alpha Co"]
    assert [r["tenant_name"] for r in diff["shortened"]] == ["Beta LLC"]
    assert len(diff["possible_renames"]) == 1
    assert diff["possible_renames"][0]["suite_id"] == "400"
    assert diff["possible_renames"][0]["from_tenant"] == "Delta Corp"
    assert diff["possible_renames"][0]["to_tenant"] == "Delta Corporation LLC"

    sm = diff["summary"]
    # Net absorption: +6,000 new (Delta Corp LLC + Epsilon) +2,500 exp -5,000 dep (Gamma + Delta) -1,000 con = +2,500 SF
    assert sm["net_absorption_sf"] == pytest.approx(2_500)
    # Scheduled expiries in (2025-09-30, 2026-09-30]: Alpha ($150k, retained) + Gamma ($90k, left) -> 150/240 = 62.5%
    assert sm["retention_rate_rent"] == pytest.approx(150_000 / 240_000)
    # Rollover shift exists across combined calendar years
    shift_years = {r["year"] for r in diff["rollover_shift"]}
    assert {"2026", "2028", "2029", "2031", "2032"} <= shift_years


def test_monitor_api_period_pair_selection_and_loan_maturity_enrichment(app, client):
    snap = lambda d, occ, rent, sha: {"file_sha256": sha, "file_name": f"rr_{d}.xlsx", "as_of_date": d,  # noqa: E731
                                      "occupancy": occ, "inplace_rent_annual": rent, "occupied_sf": 10_000 * occ,
                                      "nra_sf": 10_000, "row_count": 2}
    r1 = [{"row_no": 1, "suite_id": "100", "tenant_name": "Acme LLC", "status": "occupied", "area_sf": 5_000,
           "rent_annual": 150_000, "lease_exp": "2027-06-30"}]
    r2 = [{"row_no": 1, "suite_id": "100", "tenant_name": "Acme LLC", "status": "occupied", "area_sf": 5_000,
           "rent_annual": 155_000, "lease_exp": "2027-06-30"},
          {"row_no": 2, "suite_id": "200", "tenant_name": "Nova Co", "status": "occupied", "area_sf": 3_000,
           "rent_annual": 99_000, "lease_exp": "2030-03-31"}]
    r3 = [{"row_no": 1, "suite_id": "100", "tenant_name": "Acme LLC", "status": "occupied", "area_sf": 7_000,
           "rent_annual": 224_000, "lease_exp": "2032-06-30"},
          {"row_no": 2, "suite_id": "200", "tenant_name": "Nova Co", "status": "occupied", "area_sf": 3_000,
           "rent_annual": 102_000, "lease_exp": "2030-03-31"}]
    record_history(app.state.db, "MULTI-1", {
        "property_type": "office",
        "rent_rolls": [
            {"snapshot": snap("2024-09-30", 0.50, 150_000, "1" * 64), "tenants": r1},
            {"snapshot": snap("2025-09-30", 0.80, 254_000, "2" * 64), "tenants": r2},
            {"snapshot": snap("2026-09-30", 1.00, 326_000, "3" * 64), "tenants": r3},
        ],
        "statement_periods": [],
        "appraisal": None,
    })
    record_loan(app.state.db, "MULTI-1", "2026Q3", debt_status="ok", loan_input_hash="h",
                terms={"note_rate": {"value": 0.06}, "current_balance": {"value": 3_000_000.0}},
                payment=18_000.0, balloon=2_800_000.0, maturity="2028-12-01",
                reviewed_by="Analyst", reviewed_at="2026-10-01", schedule=[])

    # Default comparison picks YoY (2025-09-30 -> 2026-09-30)
    rr_def = client.get("/api/monitor/loans/MULTI-1/rent-rolls").json()
    assert rr_def["comparison"]["from"] == "2025-09-30"
    assert rr_def["comparison"]["to"] == "2026-09-30"
    assert rr_def["comparison"]["area_changed"][0]["delta_sf"] == 2_000
    assert all(r["rollover"] is not None for r in rr_def["rolls"])

    # Custom pair query selects 2024-09-30 -> 2026-09-30 (even if dates passed reversed)
    rr_cust = client.get("/api/monitor/loans/MULTI-1/rent-rolls?from_date=2026-09-30&to_date=2024-09-30").json()
    assert rr_cust["comparison"]["from"] == "2024-09-30"
    assert rr_cust["comparison"]["to"] == "2026-09-30"
    assert [t["tenant_name"] for t in rr_cust["comparison"]["new"]] == ["Nova Co"]

    # Overview includes loan_summary with maturity and WALT on latest
    ov = client.get("/api/monitor/loans/MULTI-1").json()
    assert ov["loan_summary"]["maturity"] == "2028-12-01"
    assert ov["loan_summary"]["balance"] == 3_000_000.0
    assert ov["latest"]["walt_years"] is not None

    # Portfolio list includes walt_years
    listed = client.get("/api/monitor/loans?q=MULTI-1").json()["loans"]
    assert len(listed) == 1 and listed[0]["walt_years"] is not None


def test_review_fixes_multi_suite_retention_and_per_suite_renewal():
    """Multi-suite tenant with staggered expirations: vacating the expiring suite gives 0% retention (not 100%),
    and renewing the earlier suite is captured in extended even when another suite already expires later."""
    prior = {
        "snapshot": {"as_of_date": "2025-09-30"},
        "tenants": [
            {"suite_id": "100", "tenant_name": "Anchor Corp", "status": "occupied", "area_sf": 2_000,
             "rent_annual": 100_000, "lease_exp": "2026-03-31"},
            {"suite_id": "200", "tenant_name": "Anchor Corp", "status": "occupied", "area_sf": 10_000,
             "rent_annual": 500_000, "lease_exp": "2031-12-31"},
        ],
    }
    # Case A: vacates expiring Suite 100, keeps long-term Suite 200
    vacated = {
        "snapshot": {"as_of_date": "2026-09-30"},
        "tenants": [
            {"suite_id": "200", "tenant_name": "Anchor Corp", "status": "occupied", "area_sf": 10_000,
             "rent_annual": 500_000, "lease_exp": "2031-12-31"},
        ],
    }
    diff_vac = roll_changes(prior, vacated)
    assert diff_vac["summary"]["expiring_in_window_rent"] == pytest.approx(100_000)
    assert diff_vac["summary"]["renewed_in_window_rent"] == pytest.approx(0.0)
    assert diff_vac["summary"]["retention_rate_rent"] == pytest.approx(0.0)

    # Case B: renews Suite 100 out to 2030-03-31 while Suite 200 stays at 2031-12-31
    renewed = {
        "snapshot": {"as_of_date": "2026-09-30"},
        "tenants": [
            {"suite_id": "100", "tenant_name": "Anchor Corp", "status": "occupied", "area_sf": 2_000,
             "rent_annual": 110_000, "lease_exp": "2030-03-31"},
            {"suite_id": "200", "tenant_name": "Anchor Corp", "status": "occupied", "area_sf": 10_000,
             "rent_annual": 500_000, "lease_exp": "2031-12-31"},
        ],
    }
    diff_ren = roll_changes(prior, renewed)
    assert diff_ren["summary"]["expiring_in_window_rent"] == pytest.approx(100_000)
    assert diff_ren["summary"]["retention_rate_rent"] == pytest.approx(1.0)
    assert len(diff_ren["extended"]) == 1
    assert diff_ren["extended"][0]["suite_id"] == "100"
    assert diff_ren["extended"][0]["from"] == "2026-03-31" and diff_ren["extended"][0]["to"] == "2030-03-31"
    assert diff_ren["extended"][0]["rent_spread"] == pytest.approx(0.10)


def test_review_fixes_nra_rollover_shift_and_mixed_year_holdover():
    """% of NRA rollover shares match across prior and latest rolls, and mixed current-year holdover is broken out."""
    rows = [
        {"suite_id": "100", "tenant_name": "Holdover Co", "status": "occupied", "area_sf": 2_500,
         "rent_annual": 100_000, "lease_exp": "2026-03-31"},
        {"suite_id": "200", "tenant_name": "Future Co", "status": "occupied", "area_sf": 5_000,
         "rent_annual": 300_000, "lease_exp": "2026-12-31"},
        {"suite_id": "300", "tenant_name": None, "status": "vacant", "area_sf": 2_500, "rent_annual": 0},
    ]
    ro = lease_rollover(rows, "2026-09-30")
    assert ro["total_nra"] == 10_000
    yr = ro["by_year"][0]
    assert yr["year"] == "2026" and yr["bucket"] == "future" and yr["has_expired"] is True
    assert yr["expired_rent"] == pytest.approx(100_000) and yr["expired_share"] == pytest.approx(0.25)
    # top5_share excludes the expired holdover row so stacked bar segments (expired + top5 + other) never exceed total
    assert yr["top5_share"] == pytest.approx(0.75)
    assert yr["sf_share"] == pytest.approx(1.0) and yr["sf_nra_share"] == pytest.approx(0.75)

    # Identical rolls produce zero delta on both leased-SF and NRA-SF bases
    same_roll = {"snapshot": {"as_of_date": "2026-09-30"}, "tenants": rows}
    shift = roll_changes(same_roll, same_roll)["rollover_shift"][0]
    assert shift["prior_sf_nra_share"] == pytest.approx(0.75)
    assert shift["delta_sf_nra_share"] == pytest.approx(0.0)


def test_review_fixes_pinned_workbook_integrity_and_short_schedule_annualization(app, client, data_root):
    from avm.contracts import ValuationRow
    from avm.monitor.detail import loan_summary
    from avm.store import LocalFolder, RegistryRepo
    from avm.store.doc_index import run_files_from_store

    # Pin a run and confirm workbook_url is returned while unchanged, then omitted once modified on disk
    reg = RegistryRepo(app.state.db)
    synced = reg.latest_run_id("2099Q1")
    rows = [ValuationRow.model_validate(reg.valuation_row(synced, r["loan_id"])) for r in reg.valuations(synced)]
    run_id, _ = reg.register_run(
        "2099Q1", "2099Q1:pin-monitor-check", valuations=rows,
        run_files=run_files_from_store(LocalFolder(data_root), "batches/2099Q1/output"),
    )
    ok_ov = client.get("/api/monitor/loans/FAKE-001").json()
    assert ok_ov["latest_valuation"]["workbook_url"] == f"/api/runs/{run_id}/files/FAKE-001.xlsx"

    # Mutate the workbook on disk -> pinned SHA no longer matches -> monitor must not emit a broken 409 link
    (data_root / "batches/2099Q1/output/bridge/FAKE-001.xlsx").write_bytes(b"tampered-later-run")
    bad_ov = client.get("/api/monitor/loans/FAKE-001").json()
    assert bad_ov["latest_valuation"]["workbook_url"] is None
    bad_list = next(r for r in client.get("/api/monitor/loans").json()["loans"] if r["loan_id"] == "FAKE-001")
    assert bad_list["workbook_url"] is None

    # Short schedule (<12 periods) with stub period annualizes by actual days, not naive 12/len
    stub_sched = [
        {"k": 1, "due": "2026-10-01", "accrual_start": "2026-09-16", "accrual_end": "2026-10-01",
         "days": 15, "rate": 0.06, "begin": 1_000_000.0, "interest": 2_500.0, "principal": 0.0,
         "balloon": 0.0, "payment": 2_500.0, "end": 1_000_000.0},
        {"k": 2, "due": "2026-11-01", "accrual_start": "2026-10-01", "accrual_end": "2026-11-01",
         "days": 31, "rate": 0.06, "begin": 1_000_000.0, "interest": 5_166.67, "principal": 0.0,
         "balloon": 0.0, "payment": 5_166.67, "end": 1_000_000.0},
    ]
    record_loan(app.state.db, "STUB-1", "2026Q3", debt_status="ok", loan_input_hash="h",
                terms={"note_rate": {"value": 0.06}, "current_balance": {"value": 1_000_000.0}},
                payment=None, balloon=1_000_000.0, maturity="2026-11-01",
                reviewed_by="Analyst", reviewed_at="2026-10-01", schedule=stub_sched)
    ls = loan_summary(app.state.db, "STUB-1")
    expected_ann = (2_500.0 + 5_166.67) * (365.25 / 46.0)
    assert ls["annual_debt_service"] == pytest.approx(expected_ann)

