// Portfolio monitor dashboard: sortable triage table with inline risk drivers, latest valuation, and links.
"use strict";
(() => {
  const { api, el, clear, money, pct, table, params, setParams, select, showError } = AVM;
  const status = document.getElementById("status");
  const list = document.getElementById("list");
  const cards = document.getElementById("cards");
  let settings = null;
  let timer = null;
  let typesLoaded = false;
  let currentRows = [];
  let sortKey = params().get("sort") || "rating";
  let sortDesc = params().get("desc") !== "0"; // default descending for rating (highest risk first)

  const SHORT_METRIC = {
    noi_yoy: "NOI YoY",
    noi_vs_appraisal: "NOI vs appr",
    egi_yoy: "EGI YoY",
    opex_yoy: "Opex YoY",
    occupancy_change: "Occ",
    occupancy_vs_appraisal: "Occ vs appr",
    occupancy_level: "Occ lvl",
    rent_change: "Rent",
    rollover_12m: "Roll 12m",
    departures: "Departed",
    stale_months: "Stale",
  };

  function ratingBadge(r) {
    const flags = r.flags || [];
    const lines = flags.map((f) => `${f.severity === "high" ? "HIGH " : ""}${f.label}: ${f.value_text}`);
    const title = `risk ${r.band || "not rated"}` + (lines.length ? "\n" + lines.join("\n") : "\nno material change flagged");
    return MON.ratingBadge(r.rating, r.band, title);
  }

  function driverPills(r) {
    const flags = r.flags || [];
    if (!flags.length) return el("span", { class: "muted" }, r.rating === null ? "—" : "Stable");
    const shown = flags.slice(0, 2).map((f) => {
      const cls = f.severity === "high" ? "badge sev-fail" : "badge sev-warn";
      const label = `${SHORT_METRIC[f.metric] || f.label} ${f.value_text}`;
      return el("span", { class: cls, title: `${f.label}: ${f.value_text}` }, label);
    });
    if (flags.length > 2) {
      const rest = flags.slice(2).map((f) => `${f.label}: ${f.value_text}`).join("\n");
      shown.push(el("span", { class: "badge sev-info", title: rest }, `+${flags.length - 2}`));
    }
    return el("div", { class: "flag-list" }, shown);
  }

  function signedPct(v) { return v === null || v === undefined ? "" : (v >= 0 ? "+" : "") + (v * 100).toFixed(1) + "%"; }
  function pts(v) { return v === null || v === undefined ? "" : (v >= 0 ? "+" : "") + (v * 100).toFixed(1) + " pts"; }

  function coloredVal(txt, bad, good) {
    if (!txt) return "";
    const cls = bad ? "down mover" : good ? "up" : null;
    return cls ? el("span", { class: cls }, txt) : txt;
  }

  const columns = [
    { key: "rating", label: "Rating", sortable: true, fmt: (v, r) => ratingBadge(r), cls: "nowrap" },
    { key: "loan_id", label: "Loan", sortable: true,
      fmt: (v) => el("a", { href: `/monitor/${encodeURIComponent(v)}`, title: "Open loan workspace" }, v), cls: "nowrap" },
    { key: "property_name", label: "Property", sortable: true, cls: "mid" },
    { key: "property_type", label: "Type", sortable: true, cls: "nowrap" },
    { key: "drivers", label: "Key drivers", fmt: (v, r) => driverPills(r), cls: "mid" },
    { key: "latest_value", label: "Latest value", num: true, sortable: true,
      fmt: (v, r) => v ? el("span", { title: r.latest_value_as_of ? `As of ${r.latest_value_as_of}` : null }, money(v)) : "" },
    { key: "noi", label: "NOI (T12)", num: true, sortable: true, fmt: (v, r) => money(r.latest.noi_t12) },
    { key: "noi_yoy", label: "NOI YoY", num: true, sortable: true,
      fmt: (v) => coloredVal(signedPct(v), v !== null && v !== undefined && v <= -0.10, v !== null && v !== undefined && v >= 0.05) },
    { key: "occ", label: "Occupancy", num: true, sortable: true, fmt: (v, r) => pct(r.latest.occupancy) },
    { key: "occupancy_change", label: "Occ. chg", num: true, sortable: true,
      fmt: (v) => coloredVal(pts(v), v !== null && v !== undefined && v <= -0.05, v !== null && v !== undefined && v >= 0.03) },
    { key: "rollover_12m", label: "Roll 12m", num: true, sortable: true,
      fmt: (v) => coloredVal(pct(v), v !== null && v !== undefined && v >= 0.20, false) },
    { key: "walt_years", label: "WALT", num: true, sortable: true,
      fmt: (v) => (v === null || v === undefined ? "" : `${Number(v).toFixed(1)} yrs`) },
    { key: "through", label: "Data through", sortable: true, fmt: (v, r) => r.latest.data_through || "", cls: "nowrap" },
    { key: "workbook_url", label: "File", cls: "nowrap",
      fmt: (v) => (v ? el("a", { href: v, title: "Download latest valuation workbook" }, "xlsx") : "") },
  ];

  function sortValue(r, key) {
    if (key === "noi") return r.latest ? r.latest.noi_t12 : null;
    if (key === "occ") return r.latest ? r.latest.occupancy : null;
    if (key === "through") return r.latest ? r.latest.data_through : null;
    return r[key];
  }

  function sortedRows(rows) {
    return rows.slice().sort((a, b) => {
      const va = sortValue(a, sortKey), vb = sortValue(b, sortKey);
      const na = va === null || va === undefined || va === "";
      const nb = vb === null || vb === undefined || vb === "";
      if (na !== nb) return na ? 1 : -1; // nulls always at the bottom
      let cmp = 0;
      if (typeof va === "number" && typeof vb === "number") cmp = va - vb;
      else cmp = String(va).localeCompare(String(vb), undefined, { numeric: true, sensitivity: "base" });
      if (cmp !== 0) return sortDesc ? -cmp : cmp;
      return String(a.loan_id).localeCompare(String(b.loan_id));
    });
  }

  function renderTable() {
    clear(list).appendChild(table(columns, sortedRows(currentRows), {
      kind: "monitor",
      label: "Portfolio loans by risk rating (scrolls sideways)",
      empty: "No loans match. Loans appear here once their documents have been prepared or valued.",
      sort: sortKey,
      desc: sortDesc,
      onSort: (key) => {
        if (sortKey === key) sortDesc = !sortDesc;
        else { sortKey = key; sortDesc = ["rating", "latest_value", "noi", "rollover_12m"].includes(key); }
        setParams({ sort: sortKey === "rating" && sortDesc ? "" : sortKey, desc: sortDesc ? "" : "0" });
        renderTable();
      },
    }));
  }

  function filters() {
    return {
      q: document.getElementById("q").value.trim(),
      min_rating: document.getElementById("f-min").value,
      band: document.getElementById("f-band").value,
      property_type: document.getElementById("f-type").value,
      metric: document.getElementById("f-metric").value,
    };
  }

  let loadSeq = 0;  // a slower earlier response must never overwrite a newer one
  async function load() {
    const seq = ++loadSeq;
    const f = filters();
    setParams(f);
    const qs = new URLSearchParams(Object.entries(f).filter(([, v]) => v !== "")).toString();
    let data;
    try { data = await api("/api/monitor/loans" + (qs ? "?" + qs : "")); } catch (e) { if (seq === loadSeq) showError(status, e); return; }
    if (seq !== loadSeq) return;
    clear(status);
    if (!typesLoaded) { select("f-type", data.property_types, f.property_type, "any"); typesLoaded = true; }
    currentRows = data.loans;
    const count = (pred) => currentRows.filter(pred).length;
    const totalVal = currentRows.reduce((acc, r) => acc + (r.latest_value || 0), 0);
    clear(cards).append(
      card(currentRows.length, "loans shown"),
      card(count((r) => r.band === "high"), "high risk (7-10)"),
      card(count((r) => r.band === "moderate"), "moderate (4-6)"),
      card(count((r) => r.band === "low"), "low (1-3)"),
      card(count((r) => r.rating === null), "not rated yet"),
      ...(totalVal > 0 ? [card(money(totalVal), "latest reconciled value")] : []),
    );
    renderTable();
  }

  function card(n, label) { return el("div", { class: "card" }, el("div", { class: "n" }, String(n)), el("div", { class: "l" }, label)); }

  function renderSettings() {
    const fmt = (m, v) => m.metric === "stale_months" ? `${v} months`
      : m.metric === "occupancy_level" ? `below ${(v * 100).toFixed(0)}%`
      : m.metric.includes("occupancy") ? `${(v * 100).toFixed(0)} pts`
      : `${v > 0 ? "+" : ""}${(v * 100).toFixed(1)}%`;
    clear(document.getElementById("settings")).appendChild(table([
      { key: "label", label: "Check", cls: "mid" },
      { key: "medium", label: "Medium at", num: true, fmt: (v, m) => fmt(m, v) },
      { key: "points_medium", label: "Points", num: true },
      { key: "high", label: "High at", num: true, fmt: (v, m) => fmt(m, v) },
      { key: "points_high", label: "Points", num: true },
    ], settings.metrics, { kind: "summary", label: "Rating thresholds" }));
  }

  async function init() {
    const p = params();
    document.getElementById("q").value = p.get("q") || "";
    select("f-min", [["3", "3 or more"], ["5", "5 or more"], ["7", "7 or more"]], p.get("min_rating") || "", "any");
    select("f-band", [["high", "high (7-10)"], ["moderate", "moderate (4-6)"], ["low", "low (1-3)"], ["not rated", "not rated"]],
      p.get("band") || "", "any");
    select("f-type", [p.get("property_type")].filter(Boolean), p.get("property_type") || "", "any");
    try {
      settings = await api("/api/monitor/settings");
      select("f-metric", settings.metrics.map((m) => [m.metric, m.label]), p.get("metric") || "", "any");
      renderSettings();
    } catch (e) { showError(status, e); }
    for (const id of ["f-min", "f-band", "f-type", "f-metric"]) document.getElementById(id).addEventListener("change", load);
    document.getElementById("q").addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(load, 250); });
    load();
  }

  init();
})();
