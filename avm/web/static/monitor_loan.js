// Loan workspace header and Summary tab: risk drivers, 2x2 performance & rollover pulse,
// pooled top tenants, departures, appraisal benchmark, and direct links to update/re-value.
"use strict";
(() => {
  const { api, el, clear, money, pct, table, showError } = AVM;
  const { ratingBadge, lineChart, rolloverWallChart, usdShort, pctShort } = MON;
  const status = document.getElementById("status");
  const loanId = decodeURIComponent(window.location.pathname.split("/").filter(Boolean)[1] || "");
  const sevBadge = (s) => s ? el("span", { class: `badge sev-${s === "high" ? "fail" : "warn"}` }, s) : el("span", { class: "muted" }, "ok");
  const signedPct = (v) => (v === null || v === undefined ? "" : (v >= 0 ? "+" : "") + (v * 100).toFixed(1) + "%");
  const usd2 = (v) => (v === null || v === undefined ? "" : "$" + Number(v).toFixed(2));

  // Share the overview fetch with monitor_tabs.js so tabs do not duplicate the initial API call.
  const overviewPromise = api(`/api/monitor/loans/${encodeURIComponent(loanId)}`);
  window.AVM_LOAN_OVERVIEW = overviewPromise;

  async function jumpList() {
    try {
      const data = await api("/api/monitor/loans");
      const dl = clear(document.getElementById("loan-ids"));
      for (const r of data.loans) dl.appendChild(el("option", { value: r.loan_id }, r.property_name || r.loan_id));
      document.getElementById("jump").addEventListener("submit", (ev) => {
        ev.preventDefault();
        const q = document.getElementById("jump-q").value.trim().toLowerCase();
        if (!q) return;
        const hit = data.loans.find((r) => r.loan_id.toLowerCase() === q)
          || data.loans.find((r) => r.loan_id.toLowerCase().includes(q) || (r.property_name || "").toLowerCase().includes(q));
        if (hit) window.location.href = `/monitor/${encodeURIComponent(hit.loan_id)}`;
        else showError(status, new Error(`No loan matches "${q}".`));
      });
    } catch (e) { /* the jump box is optional */ }
  }

  function card(n, l, sub) {
    return el("div", { class: "card" },
      el("div", { class: "n" }, n || "–"),
      el("div", { class: "l" }, l),
      sub ? el("div", { class: "sub" }, sub) : null);
  }

  function head(a) {
    const box = clear(document.getElementById("head"));
    document.title = `Loan ${a.loan_id}${a.property_name ? " · " + a.property_name : ""}`;
    const L = a.latest || {};
    const lv = a.latest_valuation || null;
    const ls = a.loan_summary || null;
    const roll = a.rollover || null;
    const noiYoy = (a.checks || []).find((c) => c.metric === "noi_yoy");
    const occChg = (a.checks || []).find((c) => c.metric === "occupancy_change");

    const actions = [
      el("a", { class: "button primary", href: `/valuate?loan=${encodeURIComponent(a.loan_id)}` }, "Upload docs / Re-value"),
    ];
    if (lv && lv.workbook_url) {
      actions.push(el("a", { class: "button", href: lv.workbook_url }, "Download Excel"));
    }

    const metaParts = [
      a.property_type ? a.property_type : null,
      L.data_through ? `Data through ${L.data_through}` : null,
      ls && ls.maturity ? `Loan maturity ${ls.maturity}` : null,
    ].filter(Boolean);

    box.appendChild(el("div", { class: "asset-head" },
      el("div", {},
        el("div", { class: "asset-title" },
          ratingBadge(a.rating, a.band, a.rating === null ? "Not rated yet" : `Risk rating ${a.rating} (${a.band})`),
          el("h1", {}, `${a.loan_id}`, a.property_name ? ` · ${a.property_name}` : "")),
        metaParts.length ? el("p", { class: "asset-meta" }, metaParts.join(" · ")) : null),
      el("div", { class: "page-actions" }, actions)));

    const isHotel = (a.property_type || "").toLowerCase() === "hotel";
    const kpis = [
      lv && lv.value_reconciled
        ? card(money(lv.value_reconciled), `latest value${lv.as_of ? " (" + lv.as_of + ")" : ""}`,
            lv.implied_cap ? `implied cap ${pct(lv.implied_cap, 2)}` : null)
        : card("–", "latest value", "not valued yet"),
      card(money(L.noi_t12), `${isHotel ? "Hotel NOI (after FF&E)" : "NOI"} (T12${L.noi_t12_end ? " to " + L.noi_t12_end : ""})`,
        noiYoy && noiYoy.value_text ? `YoY ${noiYoy.value_text}` : null),
      card(pct(L.occupancy), `occupancy${L.rent_roll_date ? " (" + L.rent_roll_date + ")" : ""}`,
        occChg && occChg.value_text ? `chg ${occChg.value_text}` : null),
    ];
    if (roll && roll.total_rent) {
      kpis.push(card(pct(roll.share_12m), "rollover 12m (rent)",
        roll.share_24m !== null && roll.share_24m !== undefined ? `24m: ${pct(roll.share_24m)}` : null));
    } else {
      kpis.push(card(money(L.inplace_rent_annual), "in-place rent / yr"));
    }
    if (L.walt_years !== null && L.walt_years !== undefined) {
      const mtmSub = L.mtm_spread !== null && L.mtm_spread !== undefined
        ? `MTM ${signedPct(L.mtm_spread)} vs market` : null;
      kpis.push(card(`${Number(L.walt_years).toFixed(1)} yrs`, "WALT (rent-weighted)", mtmSub));
    }
    if (ls && ls.balance && lv && lv.value_reconciled) {
      const ltv = ls.balance / lv.value_reconciled;
      const dscr = ls.annual_debt_service && L.noi_t12 ? L.noi_t12 / ls.annual_debt_service : null;
      kpis.push(card(pct(ltv, 1), "LTV (est.)", dscr ? `DSCR ${dscr.toFixed(2)}x` : null));
    }

    box.appendChild(el("div", { class: "cards" }, kpis));
    if (a.rating === null) {
      box.appendChild(el("p", { class: "readonly-note" },
        "Not rated yet: needs a year-earlier operating statement, two rent rolls, or an appraisal to compare against."));
    }
  }

  function flags(a) {
    const box = clear(document.getElementById("flags"));
    box.appendChild(el("h2", {}, "Material changes"));
    if (!a.flags.length) {
      box.appendChild(el("p", { class: "muted" }, "No material change flagged across available comparisons."));
      return;
    }
    box.appendChild(table([
      { key: "severity", label: "Severity", fmt: sevBadge },
      { key: "label", label: "Check", cls: "mid" },
      { key: "value_text", label: "Change", num: true },
      { key: "detail", label: "From / to", cls: "mid" },
      { key: "basis", label: "Compared", cls: "wide" },
      { key: "points", label: "Points", num: true },
    ], a.flags, { kind: "summary", label: "Material changes" }));
  }

  function charts(a) {
    const ops = clear(document.getElementById("charts-ops"));
    const t12 = a.trailing_12 || [];
    ops.appendChild(lineChart("NOI, revenue & expenses (trailing 12)", [
      { name: "NOI", cls: "s1", points: t12.map((p) => ({ x: p.period_end, y: p.noi })) },
      { name: "Revenue (EGI)", cls: "s2", points: t12.map((p) => ({ x: p.period_end, y: p.egi })) },
      { name: "Expenses", cls: "s3", points: t12.map((p) => ({ x: p.period_end, y: p.opex })) },
    ], usdShort, { empty: "No full-year or 12-month run of actual statement columns yet." }));

    const rr = a.rent_rolls || [];
    const occ = rr.map((p) => ({ x: p.as_of_date, y: p.occupancy }));
    const appRef = a.appraisal && a.appraisal.occupancy !== null && a.appraisal.occupancy !== undefined
      ? { value: a.appraisal.occupancy, label: `Appraisal ${pct(a.appraisal.occupancy)}` } : null;
    ops.appendChild(lineChart("Occupancy over time", [{ name: "Rent roll", cls: "s1", points: occ }],
      pctShort, { yMax: 1, refLine: appRef, empty: "No rent roll recorded." }));

    const roll = clear(document.getElementById("charts-roll"));
    const maturity = a.loan_summary ? a.loan_summary.maturity : null;
    if (a.rollover && (a.rollover.by_year || []).length) {
      roll.appendChild(rolloverWallChart("Lease expiration wall (% of rent)", a.rollover, {
        mode: "rent_share", maturity,
      }));
    } else {
      roll.appendChild(lineChart("NOI by month", [
        { name: "NOI", cls: "s1", points: (a.monthly || []).map((p) => ({ x: p.period_end, y: p.noi })) },
        { name: "Revenue (EGI)", cls: "s2", points: (a.monthly || []).map((p) => ({ x: p.period_end, y: p.egi })) },
        { name: "Expenses", cls: "s3", points: (a.monthly || []).map((p) => ({ x: p.period_end, y: p.opex })) },
      ], usdShort, { empty: "No monthly actual columns." }));
    }

    const perUnit = rr.some((p) => p.rent_unit_month);
    roll.appendChild(lineChart(perUnit ? "In-place rent per occupied unit / month" : "In-place rent per occupied SF / year", [
      { name: "In-place rent", cls: "s2",
        points: rr.map((p) => ({ x: p.as_of_date, y: perUnit ? p.rent_unit_month : p.rent_psf_year })) },
    ], (v) => "$" + v.toFixed(perUnit ? 0 : 2), { empty: "No rent recorded." }));
  }

  function leases(a) {
    const box = clear(document.getElementById("leases"));
    const r = a.rollover;
    const d = a.departures;
    if (!r && !d) return;

    const openTenancy = () => {
      const tabBtn = document.getElementById("t-tenancy");
      if (tabBtn) tabBtn.click();
    };
    box.appendChild(el("div", { class: "section-bar" },
      el("h2", {}, "Key tenancy snapshot"),
      el("button", { type: "button", class: "link", onclick: openTenancy }, "Explore full tenancy, rollover & rent roll →")));

    if (r && (r.top_tenants || []).length) {
      const hasMtm = r.top_tenants.some((t) => t.mtm_spread !== null && t.mtm_spread !== undefined);
      box.appendChild(el("h3", {}, "Largest tenants (pooled across suites)"));
      box.appendChild(table([
        { key: "tenant_name", label: "Tenant", cls: "mid" },
        { key: "suite_id", label: "Suite(s)" },
        { key: "area_sf", label: "SF", num: true, fmt: (v) => (v ? Number(v).toLocaleString("en-US") : "") },
        { key: "rent_annual", label: "Rent / yr", num: true, fmt: (v) => money(v) },
        { key: "share", label: "Rent share", num: true, fmt: (v) => pct(v) },
        { key: "rent_psf_year", label: "$/SF", num: true, fmt: usd2 },
        ...(hasMtm ? [{ key: "mtm_spread", label: "vs Mkt", num: true, fmt: (v) => {
          if (v === null || v === undefined) return "";
          const cls = v > 0.10 ? "down" : v < -0.05 ? "up" : null;
          return cls ? el("span", { class: cls }, signedPct(v)) : signedPct(v);
        } }] : []),
        { key: "lease_exp", label: "Lease ends", cls: "nowrap" },
      ], r.top_tenants.slice(0, 5), { kind: "summary", label: "Largest tenants" }));
    }

    if (d && (d.tenants || []).length) {
      box.appendChild(el("h3", {}, `Tenants departed since prior roll (${d.tenants.length}, ${pct(d.share)} of prior rent)`));
      box.appendChild(table([
        { key: "tenant_name", label: "Tenant", cls: "mid" },
        { key: "suite_id", label: "Suite(s)" },
        { key: "area_sf", label: "SF", num: true, fmt: (v) => (v ? Number(v).toLocaleString("en-US") : "") },
        { key: "rent_annual", label: "Prior rent / yr", num: true, fmt: (v) => money(v) },
        { key: "lease_exp", label: "Prior expiry", cls: "nowrap" },
      ], d.tenants.slice(0, 5), { kind: "summary", label: "Departed tenants" }));
    }
  }

  function appraisalSummary(a) {
    const box = clear(document.getElementById("appraisal-summary"));
    if (!a.appraisal) return;
    const p = a.appraisal;
    const L = a.latest || {};
    const lv = a.latest_valuation || {};
    box.appendChild(el("h2", {}, "Origination appraisal vs. latest"));
    const rows = [
      { metric: "Value", appraisal: money(p.value_as_is), latest: money(lv.value_reconciled),
        diff: p.value_as_is && lv.value_reconciled ? signedPct((lv.value_reconciled - p.value_as_is) / p.value_as_is) : "" },
      { metric: "NOI", appraisal: money(p.noi), latest: money(L.noi_t12),
        diff: p.noi && L.noi_t12 ? signedPct((L.noi_t12 - p.noi) / Math.abs(p.noi)) : "" },
      { metric: "Occupancy", appraisal: pct(p.occupancy), latest: pct(L.occupancy),
        diff: p.occupancy !== null && p.occupancy !== undefined && L.occupancy !== null && L.occupancy !== undefined
          ? `${((L.occupancy - p.occupancy) * 100 >= 0 ? "+" : "")}${((L.occupancy - p.occupancy) * 100).toFixed(1)} pts` : "" },
      { metric: "Cap rate / Implied cap", appraisal: pct(p.cap_rate, 2), latest: pct(lv.implied_cap, 2),
        diff: p.cap_rate && lv.implied_cap ? `${((lv.implied_cap - p.cap_rate) * 10000 >= 0 ? "+" : "")}${Math.round((lv.implied_cap - p.cap_rate) * 10000)} bps` : "" },
    ];
    box.appendChild(table([
      { key: "metric", label: "Metric", cls: "mid" },
      { key: "appraisal", label: `Appraisal (${p.date_of_value || "n/a"})`, num: true },
      { key: "latest", label: "Latest", num: true },
      { key: "diff", label: "Change", num: true },
    ], rows, { kind: "summary", label: "Appraisal vs latest" }));
  }

  function checks(a) {
    const nFlags = (a.flags || []).length;
    const sum = document.getElementById("checks-summary");
    if (sum) sum.textContent = `All surveillance checks (${(a.checks || []).length} checks, ${nFlags} flagged)`;
    clear(document.getElementById("checks")).appendChild(table([
      { key: "severity", label: "Result", fmt: sevBadge },
      { key: "label", label: "Check", cls: "mid" },
      { key: "value_text", label: "Value", num: true },
      { key: "detail", label: "From / to", cls: "mid" },
      { key: "basis", label: "Compared", cls: "wide" },
    ], a.checks, { kind: "summary", empty: "Nothing to check yet." }));
  }

  function figures(a) {
    const box = clear(document.getElementById("tables"));
    box.appendChild(el("h3", {}, "Trailing-12 statements"));
    box.appendChild(table([
      { key: "period_end", label: "12 months to", cls: "nowrap" },
      { key: "noi", label: "NOI", num: true, fmt: (v) => money(v) },
      { key: "egi", label: "EGI", num: true, fmt: (v) => money(v) },
      { key: "opex", label: "Expenses", num: true, fmt: (v) => money(v) },
      { key: "source", label: "From" },
      { key: "file_name", label: "File", cls: "path" },
    ], (a.trailing_12 || []).slice().reverse(), { kind: "summary" }));
    box.appendChild(el("h3", {}, "Rent rolls"));
    box.appendChild(table([
      { key: "as_of_date", label: "As of", cls: "nowrap" },
      { key: "occupancy", label: "Occupancy", num: true, fmt: (v) => pct(v) },
      { key: "inplace_rent_annual", label: "In-place rent / yr", num: true, fmt: (v) => money(v) },
      { key: "rent_psf_year", label: "$/SF/yr", num: true, fmt: (v) => (v ? "$" + v.toFixed(2) : "") },
      { key: "rent_unit_month", label: "$/unit/mo", num: true, fmt: (v) => (v ? "$" + v.toFixed(0) : "") },
      { key: "file_name", label: "File", cls: "path" },
    ], (a.rent_rolls || []).slice().reverse(), { kind: "summary" }));
  }

  async function init() {
    jumpList();
    let a;
    try { a = await overviewPromise; } catch (e) { showError(status, e); return; }
    head(a); flags(a); charts(a); leases(a); appraisalSummary(a); checks(a); figures(a);
    if (!(a.trailing_12 || []).length && !(a.rent_rolls || []).length && !a.appraisal) {
      status.appendChild(el("p", { class: "muted" }, "No operating statement, rent roll or appraisal data recorded for this loan yet."));
    }
  }

  init();
})();
