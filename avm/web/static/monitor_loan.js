// Loan monitor, one loan: rating and its drivers, NOI / revenue / expenses, occupancy and rent over time,
// lease rollover and departed tenants.
"use strict";
(() => {
  const { api, el, clear, money, pct, table, showError } = AVM;
  const { ratingBadge, lineChart, usdShort, pctShort } = MON;
  const status = document.getElementById("status");
  const loanId = decodeURIComponent(window.location.pathname.split("/").filter(Boolean)[1] || "");
  const sevBadge = (s) => s ? el("span", { class: `badge sev-${s === "high" ? "fail" : "warn"}` }, s) : el("span", { class: "muted" }, "ok");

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

  function head(a) {
    const box = clear(document.getElementById("head"));
    document.title = `Loan monitor: ${a.loan_id}`;
    box.appendChild(el("h1", {}, `Loan ${a.loan_id}`, a.property_name ? ` · ${a.property_name}` : ""));
    const L = a.latest;
    box.appendChild(el("div", { class: "cards" },
      el("div", { class: "card rating-card" }, el("div", { class: "n" }, ratingBadge(a.rating, a.band)),
        el("div", { class: "l" }, a.rating === null ? "not rated yet" : `risk: ${a.band}`)),
      card(a.property_type || "", "property type"),
      card(money(L.noi_t12), `NOI, trailing 12${L.noi_t12_end ? " to " + L.noi_t12_end : ""}`),
      card(pct(L.occupancy), `occupancy${L.rent_roll_date ? ", rent roll " + L.rent_roll_date : ""}`),
      card(money(L.inplace_rent_annual), "in-place rent a year"),
      card(L.data_through || "none", "data through")));
    if (a.rating === null) {
      box.appendChild(el("p", { class: "readonly-note" }, "Not rated: nothing can be compared yet. A rating needs a statement covering the same months a year apart, two rent rolls, a rent roll with tenant lease dates, or an appraisal to compare against."));
    }
  }

  function card(n, l) { return el("div", { class: "card" }, el("div", { class: "n" }, n || "–"), el("div", { class: "l" }, l)); }

  function flags(a) {
    const box = clear(document.getElementById("flags"));
    box.appendChild(el("h2", {}, "Material changes"));
    if (!a.flags.length) { box.appendChild(el("p", { class: "muted" }, "No material change found in what can be compared.")); return; }
    box.appendChild(table([
      { key: "severity", label: "Severity", fmt: sevBadge },
      { key: "label", label: "Check", cls: "mid" },
      { key: "value_text", label: "Change", num: true },
      { key: "detail", label: "From / to", cls: "mid" },
      { key: "basis", label: "Compared", cls: "wide" },
      { key: "points", label: "Rating points", num: true },
    ], a.flags, { kind: "summary", label: "Material changes" }));
  }

  function charts(a) {
    const ops = clear(document.getElementById("charts-ops"));
    const t12 = a.trailing_12;
    ops.appendChild(lineChart("NOI, revenue and expenses: trailing 12", [
      { name: "NOI", cls: "s1", points: t12.map((p) => ({ x: p.period_end, y: p.noi })) },
      { name: "Revenue (EGI)", cls: "s2", points: t12.map((p) => ({ x: p.period_end, y: p.egi })) },
      { name: "Expenses", cls: "s3", points: t12.map((p) => ({ x: p.period_end, y: p.opex })) },
    ], usdShort, { empty: "No full-year or 12-month run of actual statement columns yet." }));
    ops.appendChild(lineChart("NOI by month", [
      { name: "NOI", cls: "s1", points: a.monthly.map((p) => ({ x: p.period_end, y: p.noi })) },
      { name: "Revenue (EGI)", cls: "s2", points: a.monthly.map((p) => ({ x: p.period_end, y: p.egi })) },
      { name: "Expenses", cls: "s3", points: a.monthly.map((p) => ({ x: p.period_end, y: p.opex })) },
    ], usdShort, { empty: "No monthly actual columns." }));
    const roll = clear(document.getElementById("charts-roll"));
    const rr = a.rent_rolls;
    const occ = rr.map((p) => ({ x: p.as_of_date, y: p.occupancy }));
    const appOcc = a.appraisal && a.appraisal.occupancy !== null && a.appraisal.date_of_value
      ? [{ name: "Appraisal", cls: "s4", points: [{ x: a.appraisal.date_of_value, y: a.appraisal.occupancy }] }] : [];
    roll.appendChild(lineChart("Occupancy by rent roll", [{ name: "Rent roll", cls: "s1", points: occ }, ...appOcc],
      pctShort, { yMax: 1, empty: "No rent roll recorded." }));
    const perUnit = rr.some((p) => p.rent_unit_month);
    roll.appendChild(lineChart(perUnit ? "In-place rent per occupied unit a month" : "In-place rent per occupied SF a year", [
      { name: "Rent", cls: "s2", points: rr.map((p) => ({ x: p.as_of_date, y: perUnit ? p.rent_unit_month : p.rent_psf_year })) },
    ], (v) => "$" + v.toFixed(perUnit ? 0 : 2), { empty: "No rent recorded." }));
    if (rr.length < 2) roll.appendChild(el("p", { class: "muted" }, "One rent roll so far: occupancy and rent change show once a later rent roll is prepared."));
  }

  function leases(a) {
    const box = clear(document.getElementById("leases"));
    const r = a.rollover;
    if (r) {
      box.appendChild(el("h2", {}, "Lease rollover"));
      const hasSf = Boolean(r.total_sf);
      const sfText = (v) => (v ? Math.round(v).toLocaleString("en-US") : "");
      box.appendChild(el("p", { class: "muted" },
        `${pct(r.share_12m)} of in-place rent expires by ${r.horizon_12m}, ${pct(r.share_24m)} by ${r.horizon_24m}.`
        + (hasSf ? ` By area: ${pct(r.sf_share_12m)} of leased SF (${sfText(r.sf_12m)} of ${sfText(r.total_sf)} SF) by ${r.horizon_12m}, ${pct(r.sf_share_24m)} by ${r.horizon_24m}.` : "")));
      box.appendChild(table([
        { key: "year", label: "Lease ends", cls: "nowrap" },
        { key: "rent", label: "Rent a year", num: true, fmt: (v) => money(v) },
        { key: "share", label: "Rent share", num: true, fmt: (v) => pct(v) },
        ...(hasSf ? [
          { key: "sf", label: "SF", num: true, fmt: sfText },
          { key: "sf_share", label: "SF share", num: true, fmt: (v) => pct(v) },
        ] : []),
      ], r.by_year, { kind: "summary", label: "Rent and SF by lease expiry year" }));
      box.appendChild(el("h3", {}, "Largest tenants"));
      box.appendChild(table([
        { key: "tenant_name", label: "Tenant", cls: "mid" },
        { key: "suite_id", label: "Suite" },
        { key: "area_sf", label: "SF", num: true, fmt: (v) => v ? Number(v).toLocaleString("en-US") : "" },
        { key: "rent_annual", label: "Rent a year", num: true, fmt: (v) => money(v) },
        { key: "share", label: "Share", num: true, fmt: (v) => pct(v) },
        { key: "lease_exp", label: "Lease ends", cls: "nowrap" },
      ], r.top_tenants, { kind: "summary", label: "Largest tenants" }));
    }
    const d = a.departures;
    if (d) {
      box.appendChild(el("h3", {}, "Tenants no longer on the rent roll"));
      box.appendChild(table([
        { key: "tenant_name", label: "Tenant", cls: "mid" },
        { key: "suite_id", label: "Suite" },
        { key: "rent_annual", label: "Rent a year", num: true, fmt: (v) => money(v) },
        { key: "lease_exp", label: "Lease ended", cls: "nowrap" },
      ], d.tenants, { kind: "summary", empty: "None: every tenant on the earlier rent roll is still there." }));
    }
  }

  function checks(a) {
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
    ], a.trailing_12.slice().reverse(), { kind: "summary" }));
    box.appendChild(el("h3", {}, "Rent rolls"));
    box.appendChild(table([
      { key: "as_of_date", label: "As of", cls: "nowrap" },
      { key: "occupancy", label: "Occupancy", num: true, fmt: (v) => pct(v) },
      { key: "inplace_rent_annual", label: "In-place rent a year", num: true, fmt: (v) => money(v) },
      { key: "rent_psf_year", label: "$/SF/yr", num: true, fmt: (v) => v ? "$" + v.toFixed(2) : "" },
      { key: "rent_unit_month", label: "$/unit/mo", num: true, fmt: (v) => v ? "$" + v.toFixed(0) : "" },
      { key: "file_name", label: "File", cls: "path" },
    ], a.rent_rolls.slice().reverse(), { kind: "summary" }));
    if (a.appraisal) {
      const p = a.appraisal;
      box.appendChild(el("h3", {}, "Appraisal"));
      box.appendChild(table([
        { key: "date_of_value", label: "Date of value", cls: "nowrap" },
        { key: "value_as_is", label: "Value as is", num: true, fmt: (v) => money(v) },
        { key: "cap_rate", label: "Cap rate", num: true, fmt: (v) => pct(v, 2) },
        { key: "noi", label: "NOI", num: true, fmt: (v) => money(v) },
        { key: "occupancy", label: "Occupancy", num: true, fmt: (v) => pct(v) },
        { key: "file_name", label: "File", cls: "path" },
      ], [p], { kind: "summary" }));
    }
  }

  async function init() {
    jumpList();
    let a;
    try { a = await api(`/api/monitor/loans/${encodeURIComponent(loanId)}`); } catch (e) { showError(status, e); return; }
    head(a); flags(a); charts(a); leases(a); checks(a); figures(a);
    if (!(a.trailing_12 || []).length && !(a.rent_rolls || []).length && !a.appraisal) {
      status.appendChild(el("p", { class: "muted" }, "No operating statement, rent roll or appraisal data recorded for this loan."));
    }
  }

  init();
})();
