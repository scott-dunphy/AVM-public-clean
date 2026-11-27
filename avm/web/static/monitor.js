// Loan monitor dashboard: every loan's risk rating (its flags in the tooltip), filterable.
"use strict";
(() => {
  const { api, el, clear, money, pct, table, params, setParams, select, showError } = AVM;
  const status = document.getElementById("status");
  const list = document.getElementById("list");
  const cards = document.getElementById("cards");
  let settings = null;
  let timer = null;
  let typesLoaded = false;

  // The rating's tooltip lists the material-change flags behind it.
  function ratingBadge(r) {
    const flags = r.flags || [];
    const lines = flags.map((f) => `${f.severity === "high" ? "HIGH " : ""}${f.label}: ${f.value_text}`);
    const title = `risk ${r.band || "not rated"}` + (lines.length ? "\n" + lines.join("\n") : "\nno material change flagged");
    return MON.ratingBadge(r.rating, r.band, title);
  }

  function signedPct(v) { return v === null || v === undefined ? "" : (v >= 0 ? "+" : "") + (v * 100).toFixed(1) + "%"; }
  function pts(v) { return v === null || v === undefined ? "" : (v >= 0 ? "+" : "") + (v * 100).toFixed(1) + " pts"; }

  const columns = [
    { key: "rating", label: "Rating", fmt: (v, r) => ratingBadge(r), cls: "nowrap" },
    { key: "loan_id", label: "Loan", fmt: (v) => el("a", { href: `/monitor/${encodeURIComponent(v)}` }, v), cls: "nowrap" },
    { key: "property_name", label: "Property", cls: "mid" },
    { key: "property_type", label: "Type", cls: "nowrap" },
    { key: "noi", label: "NOI (T12)", num: true, fmt: (v, r) => money(r.latest.noi_t12) },
    { key: "noi_yoy", label: "NOI YoY", num: true, fmt: (v) => signedPct(v) },
    { key: "occ", label: "Occupancy", num: true, fmt: (v, r) => pct(r.latest.occupancy) },
    { key: "occupancy_change", label: "Occ. change", num: true, fmt: (v) => pts(v) },
    { key: "rollover_12m", label: "Rent expiring 12m", num: true, fmt: (v) => pct(v) },
    { key: "rollover_sf_12m", label: "SF expiring 12m", num: true, fmt: (v) => pct(v) },
    { key: "through", label: "Data through", fmt: (v, r) => r.latest.data_through || "", cls: "nowrap" },
  ];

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
    const rows = data.loans;
    const count = (pred) => rows.filter(pred).length;
    clear(cards).append(
      card(rows.length, "loans shown"),
      card(count((r) => r.band === "high"), "high risk (7-10)"),
      card(count((r) => r.band === "moderate"), "moderate (4-6)"),
      card(count((r) => r.band === "low"), "low (1-3)"),
      card(count((r) => r.rating === null), "not rated yet"),
    );
    clear(list).appendChild(table(columns, rows, {
      kind: "monitor", label: "Loans by risk rating (scrolls sideways)",
      empty: "No loans match. Loans appear here once their documents have been prepared.",
    }));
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
