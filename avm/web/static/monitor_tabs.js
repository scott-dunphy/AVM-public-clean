// Loan dashboard tabs: operating statement history, rent roll history, valuation history and the appraisal's market
// leasing assumptions and the rent roll's printed rent schedules (each loaded on first open).
"use strict";
(() => {
  const { api, el, clear, money, pct, table, showError, text } = AVM;
  const { lineChart, usdShort, pctShort } = MON;
  const loanId = decodeURIComponent(window.location.pathname.split("/").filter(Boolean)[1] || "");
  const base = `/api/monitor/loans/${encodeURIComponent(loanId)}`;
  const loaded = {};
  const TABS = ["overview", "statements", "rentrolls", "valuations", "mla", "schedule", "loan"];

  const signed = (v, d = 1) => v === null || v === undefined ? "" : (v >= 0 ? "+" : "") + (v * 100).toFixed(d) + "%";
  const usd2 = (v) => v === null || v === undefined ? "" : "$" + Number(v).toFixed(2);
  const card = (n, l) => el("div", { class: "card" }, el("div", { class: "n" }, n || "–"), el("div", { class: "l" }, l));
  const moveCls = (v, worseIfUp) => v === null || v === undefined || Math.abs(v) < 0.05 ? "num" :
    ((v > 0) !== Boolean(worseIfUp) ? "num up" : "num down") + (Math.abs(v) >= 0.15 ? " mover" : "");
  const isCost = (code, section) => section === "opex" || code === "total_opex" || ["vacancy_loss", "credit_loss", "concessions"].includes(code);
  const pretty = (code) => (code || "").split("_").join(" ");

  // ------------------------------------------------------------ tabs
  function show(tab) {
    if (!TABS.includes(tab)) tab = "overview";
    for (const t of TABS) {
      document.getElementById(`tab-${t}`).classList.toggle("hidden", t !== tab);
      document.getElementById(`t-${t}`).setAttribute("aria-selected", String(t === tab));
    }
    if (tab !== "overview" && !loaded[tab]) { loaded[tab] = true; ({ statements, rentrolls, valuations, mla, schedule, loan })[tab](); }
    history.replaceState(null, "", window.location.pathname + window.location.search + (tab === "overview" ? "" : "#" + tab));
  }

  // ------------------------------------------------------------ operating statements
  async function statements() {
    const box = document.getElementById("tab-statements");
    box.appendChild(el("p", { class: "muted" }, "Loading statements…"));
    let s;
    try { s = await api(`${base}/statements`); } catch (e) { showError(box, e); return; }
    clear(box);
    if (!s.files.length) { box.appendChild(el("p", { class: "muted" }, "Not available: this loan's batch gave no operating statement data.")); return; }
    const perSf = s.size_sf && !s.units, perUnit = Boolean(s.units);
    const last = s.ratios[s.ratios.length - 1];
    const noiLine = s.line_history.find((h) => h.line_code === "noi");
    box.appendChild(el("h2", {}, "Operating statements"));
    box.appendChild(el("div", { class: "cards" },
      card(last ? money(last.noi) : "", last ? `NOI, 12 months to ${last.period_end}` : "NOI, trailing 12"),
      card(last ? pct(last.noi_margin) : "", "NOI margin (NOI / EGI)"),
      card(last ? pct(last.expense_ratio) : "", "expense ratio (opex / EGI)"),
      card(last ? (perUnit ? money(last.noi_unit) : usd2(last.noi_psf)) : "", perUnit ? "NOI per unit a year" : "NOI per SF a year"),
      card(s.same_months && noiLine ? signed(noiLine.recent_yoy) : (last ? signed(last.noi_yoy) : ""),
        s.same_months ? `NOI, ${s.same_months.months} months to ${s.same_months.to} vs a year earlier` : "NOI, year over year"),
      card(String(s.files.length), "statement files")));

    const grid = el("div", { class: "chart-grid" });
    grid.appendChild(lineChart("NOI margin and expense ratio (trailing 12)", [
      { name: "NOI margin", cls: "s1", points: s.ratios.map((r) => ({ x: r.period_end, y: r.noi_margin })) },
      { name: "Expense ratio", cls: "s3", points: s.ratios.map((r) => ({ x: r.period_end, y: r.expense_ratio })) },
    ], pctShort, { empty: "No trailing 12 yet." }));
    if (perSf || perUnit) {
      const k = perUnit ? "_unit" : "_psf";
      grid.appendChild(lineChart(perUnit ? "Per unit a year (trailing 12)" : "Per SF a year (trailing 12)", [
        { name: "EGI", cls: "s2", points: s.ratios.map((r) => ({ x: r.period_end, y: r["egi" + k] })) },
        { name: "Expenses", cls: "s3", points: s.ratios.map((r) => ({ x: r.period_end, y: r["opex" + k] })) },
        { name: "NOI", cls: "s1", points: s.ratios.map((r) => ({ x: r.period_end, y: r["noi" + k] })) },
      ], perUnit ? usdShort : (v) => "$" + v.toFixed(0), { empty: "No trailing 12 yet." }));
    }
    box.appendChild(grid);

    // line items over time
    const ends = s.trailing_12_ends.slice(-6);
    const cols = [{ key: "line_code", label: "Line", cls: "label", fmt: (v, r) => el("span", { class: ["egi", "noi", "total_opex"].includes(v) ? "mover" : null }, pretty(v)) },
      ...ends.map((e) => ({ key: e, label: `T12 to ${e}`, num: true, fmt: (v, r) => money(r.values[e]) }))];
    if (s.same_months) {
      cols.push({ key: "recent", label: `${s.same_months.months} mo to ${s.same_months.to}`, num: true, fmt: (v) => money(v) });
      cols.push({ key: "year_earlier", label: `Same months to ${s.same_months.year_earlier_to}`, num: true, fmt: (v) => money(v) });
      cols.push({ key: "recent_yoy", label: "Change", num: true, fmt: (v) => signed(v) });
    } else {
      cols.push({ key: "yoy", label: "YoY", num: true, fmt: (v) => signed(v) });
    }
    box.appendChild(el("h3", {}, "Line items over time"));
    box.appendChild(el("p", { class: "muted" }, "Each line as coded, summed over each trailing 12. Changes of 15% or more are in bold; green is better, red worse."));
    const t = table(cols, s.line_history, { kind: "wide", label: "Line items over time" });
    // colour the change column after rendering (worse = cost up or revenue down)
    t.querySelectorAll("tbody tr").forEach((tr, i) => {
      const r = s.line_history[i]; if (!r) return;
      const v = s.same_months ? r.recent_yoy : r.yoy;
      const td = tr.lastElementChild; if (td) td.className = moveCls(v, isCost(r.line_code, r.section));
    });
    box.appendChild(t);

    box.appendChild(el("h3", {}, "Trailing-12 ratios"));
    const unitCols = perUnit
      ? [{ key: "egi_unit", label: "EGI / unit", num: true, fmt: (v) => money(v) }, { key: "opex_unit", label: "Opex / unit", num: true, fmt: (v) => money(v) }, { key: "noi_unit", label: "NOI / unit", num: true, fmt: (v) => money(v) }]
      : perSf ? [{ key: "egi_psf", label: "EGI / SF", num: true, fmt: usd2 }, { key: "opex_psf", label: "Opex / SF", num: true, fmt: usd2 }, { key: "noi_psf", label: "NOI / SF", num: true, fmt: usd2 }] : [];
    box.appendChild(table([
      { key: "period_end", label: "12 months to", cls: "nowrap" },
      { key: "egi", label: "EGI", num: true, fmt: (v) => money(v) },
      { key: "opex", label: "Expenses", num: true, fmt: (v) => money(v) },
      { key: "noi", label: "NOI", num: true, fmt: (v) => money(v) },
      { key: "noi_margin", label: "NOI margin", num: true, fmt: (v) => pct(v) },
      { key: "expense_ratio", label: "Expense ratio", num: true, fmt: (v) => pct(v) },
      ...unitCols,
      { key: "noi_yoy", label: "NOI YoY", num: true, fmt: (v) => signed(v) },
      { key: "source", label: "From" },
    ], s.ratios.slice().reverse(), { kind: "wide", label: "Trailing-12 ratios" }));

    if (s.budget_vs_actual.length) {
      box.appendChild(el("h3", {}, "Budget vs actual"));
      box.appendChild(table([
        { key: "period_end", label: "Period to", cls: "nowrap" },
        { key: "months", label: "Months", num: true },
        { key: "budget_egi", label: "Budget EGI", num: true, fmt: (v) => money(v) },
        { key: "actual_egi", label: "Actual EGI", num: true, fmt: (v) => money(v) },
        { key: "budget_opex", label: "Budget opex", num: true, fmt: (v) => money(v) },
        { key: "actual_opex", label: "Actual opex", num: true, fmt: (v) => money(v) },
        { key: "budget_noi", label: "Budget NOI", num: true, fmt: (v) => money(v) },
        { key: "actual_noi", label: "Actual NOI", num: true, fmt: (v) => money(v) },
        { key: "variance", label: "NOI vs budget", num: true, fmt: (v) => signed(v) },
      ], s.budget_vs_actual, { kind: "wide", label: "Budget vs actual" }));
    }

    box.appendChild(el("h3", {}, "Statements as read"));
    box.appendChild(el("p", { class: "muted" }, "Every column and line of each statement file, as read."));
    for (const f of s.files) {
      const periods = f.periods;
      const fcols = [
        { key: "line_label", label: "Line", cls: "label", fmt: (v, r) => el("span", { title: r.line_code }, text(v)) },
        { key: "line_code", label: "Code", fmt: (v) => pretty(v) },
        ...periods.map((p) => ({ key: "c" + p.col, num: true,
          label: `${p.label}${p.basis && p.basis !== "actual" && p.basis !== "unknown" ? " (" + p.basis.replace("_", " ") + ")" : ""}`,
          fmt: (v, r) => money(r.amounts[String(p.col)]) })),
      ];
      const end = periods.length ? periods[periods.length - 1].period_end : "";
      box.appendChild(el("details", { class: "block" },
        el("summary", {}, `${f.file_name} · ${periods.length} columns, ${f.lines.length} lines${end ? " · to " + end : ""}`),
        table(fcols, f.lines, { kind: "grid", label: `${f.file_name} (scrolls sideways)` })));
    }
  }

  // ------------------------------------------------------------ appraisal market leasing assumptions
  // As the appraisal states them (as read). v2: profiles x terms, the assignments, and the rent-roll match. The terms
  // are used by the valuation when the appraisal toggles are on (Value a Loan / batch settings); v1 rows are recorded only.
  let mlaPayload = null;  // cached only once loaded: a failed load is retried, never shown as "none"
  async function mlaFull() {
    if (mlaPayload === null) mlaPayload = await api(base);
    return mlaPayload;
  }
  async function mlaData() {
    return (await mlaFull()).appraisal_mla || [];
  }
  const MLA_LABELS = {
    market_rent: "Market rent", market_rent_growth: "Market rent growth", rent_escalation: "Rent escalation",
    renewal_probability: "Renewal probability", renewal_rent_adjustment: "Renewal rent vs market",
    term_new_months: "Term, new (months)", term_renewal_months: "Term, renewal (months)",
    downtime_months: "Downtime (months)", free_rent_new_months: "Free rent, new (months)",
    free_rent_renewal_months: "Free rent, renewal (months)", ti_new: "TI, new", ti_renewal: "TI, renewal",
    lc_new: "LC, new", lc_renewal: "LC, renewal", recovery_type: "Recoveries", recovery_structure: "Recovery structure",
    area_sf: "Area (SF)",
    general_vacancy_pct: "General vacancy", credit_loss_pct: "Credit loss", expense_growth: "Expense growth",
    tax_growth: "Tax growth", mgmt_fee_pct: "Management fee", reserves: "Reserves",
    holding_period_years: "Holding period (years)",
    market_rent_renewal: "Market rent, renewal", expense_stop_psf: "Expense stop ($/SF)", base_year: "Base year",
    absorption_months: "Absorption (months)", months_to_lease_start: "Months to lease start",
    ti_vacant: "TI, vacant space", lc_vacant: "LC, vacant space", free_rent_vacant_months: "Free rent, vacant (months)",
    stabilized_occupancy: "Stabilized occupancy", exit_cap_rate: "Exit cap rate", discount_rate: "Discount rate",
    selling_cost_pct: "Selling costs", dollar_basis_date: "Dollar basis date",
  };
  const mlaLabel = (n) => MLA_LABELS[n] || n.replace(/_/g, " ");
  const MLA_UNITS = {
    usd_psf_year: "/SF/yr", usd_psf_month: "/SF/mo", usd_unit_month: "/unit/mo", usd_unit_year: "/unit/yr",
    usd_year: "/yr", usd_month: "/mo", usd_psf: "/SF", usd: "",
  };
  function mlaValue(e) {
    if (e.unit === "text" || e.value === null || e.value === undefined) return e.text || "";
    if (e.unit === "rate") return String(Number((e.value * 100).toFixed(2))) + "%";
    if (e.unit in MLA_UNITS) return "$" + e.value.toLocaleString("en-US", { maximumFractionDigits: 2 }) + MLA_UNITS[e.unit];
    if (e.unit === "sf") return e.value.toLocaleString("en-US") + " SF";
    return e.value.toLocaleString("en-US", { maximumFractionDigits: 2 });
  }
  // v2: a suite's tooltip is the terms of the profile it was matched to (the same cells as the profile grid)
  function mlaSuiteTip(d, suite) {
    if (!d || !(d.mla_matches || []).length) return "";
    const m = d.mla_matches.find((x) => x.suite_id === suite);
    if (!m) return "";
    const how = `${matchLabel(m.status) || "unmatched"} (${m.status || "unmatched"})`;
    const p = (d.appraisal_mla_profiles || []).find((x) => x.profile_id === m.profile_id);
    if (!p) return `No appraisal profile matched (${how}): the appraisal average for the space type applies`;
    const cells = [...profileCells(p, termIndex(d)).values()].filter((c) => !IDENT_KEYS.includes(c.key));
    return [`Appraisal MLA profile: ${p.label || p.profile_id}`, `Match: ${how}`].concat(cells.map((c) => `${c.label}: ${c.text}`)).join("\n");
  }
  // A tenant's tooltip: the appraisal's assumptions for the tenant's space type (both MetIQ's classification).
  function mlaTooltip(entries, spaceType) {
    const mine = entries.filter((e) => spaceType && e.space_type === spaceType);
    if (!mine.length) return entries.length ? `No appraisal leasing assumptions for ${spaceType || "this space"}` : "";
    const labels = [...new Set(mine.map((e) => e.space_type_label))];
    return labels.map((l) => [`Appraisal MLA: ${l || spaceType}`].concat(Object.keys(MLA_LABELS).filter((n) => n !== "recovery_structure")
      .map((n) => mine.find((e) => e.space_type_label === l && e.name === n))
      .filter(Boolean).map((e) => `${MLA_LABELS[e.name]}: ${mlaValue(e)}`)).join("\n")).join("\n\n");
  }
  // one term's cell: "6% yrs 1-5 / 3% yrs 6-10" when stepped, the plain value when it covers the whole term (0 = whole term)
  function mlaStepped(rows) {
    const sorted = [...rows].sort((x, y) => (x.from_year || 0) - (y.from_year || 0));
    const whole = (e) => !e.from_year && !e.to_year;
    if (sorted.length === 1 && whole(sorted[0])) return mlaValue(sorted[0]);
    return sorted.map((e) => {
      const yrs = whole(e) ? "" : e.to_year && e.to_year !== e.from_year ? ` yrs ${e.from_year || 1}-${e.to_year}`
        : e.to_year ? ` yr ${e.to_year}` : ` yrs ${e.from_year}+`;
      return mlaValue(e) + yrs;
    }).join(" / ");
  }
  const mlaTip = (o) => (o && o.page ? `page ${o.page}${o.quote ? ": " + o.quote : ""}` : "");
  const sfText = (v) => (v === null || v === undefined || v === "" ? "" : Number(v).toLocaleString("en-US") + " SF");

  // ------------------------------------------------------------ profiles (v2: 2026-11-26 simplified)
  // Plain-English match statuses and sources (the raw value stays in the tooltip)
  const MATCH_LABELS = {
    named_suite: "Appraisal names the suite", named_tenant: "Appraisal names the tenant", floor: "By floor",
    size_band: "By suite size", space_type: "Only profile for its space type", retail_role: "By retail role",
    inferred: "Inferred by MetIQ", none: "No match: space-type average",
  };
  const matchLabel = (s) => MATCH_LABELS[s] || s || "";
  const SOURCE_LABELS = { metiq: "Matched by MetIQ", document_json: "Matched from a document JSON",
    space_type_join: "Matched by space type", none: "Not matched" };
  const sourceLabel = (s) => SOURCE_LABELS[s] || s || "";
  const BASIS_LABELS = { dcf_input: "DCF input table", conclusion: "Narrative conclusion" };
  const IDENT_KEYS = ["#space", "#floors", "#size", "#area"];  // identify a profile: never folded into "same for all"
  const IDENT_LABELS = { "#space": "Space type", "#floors": "Floors", "#size": "Suite size", "#area": "Area" };
  const termIndexCache = new WeakMap();
  function termIndex(d) {  // profile_id -> term name -> the rows (cached per payload)
    if (termIndexCache.has(d)) return termIndexCache.get(d);
    const idx = new Map();
    for (const t of d.appraisal_mla_terms || []) {
      if (!idx.has(t.profile_id)) idx.set(t.profile_id, new Map());
      const byName = idx.get(t.profile_id);
      if (!byName.has(t.name)) byName.set(t.name, []);
      byName.get(t.name).push(t);
    }
    termIndexCache.set(d, idx);
    return idx;
  }
  // One profile's cells by key: {key, label, text, tip}. Blank cells are left out. Recovery type and structure are one
  // cell: the printed text, with the normalised structure in parentheses when both exist.
  function profileCells(p, idx) {
    const byName = idx.get(p.profile_id) || new Map();
    const cells = new Map();
    const put = (key, label, txt, tip) => { if (txt) cells.set(key, { key, label, text: txt, tip: tip || "" }); };
    put("#space", IDENT_LABELS["#space"], p.space_type || (p.scope === "property" ? "Property" : ""), mlaTip(p));
    put("#basis", "Basis", BASIS_LABELS[p.basis] || p.basis || "", mlaTip(p));
    put("#floors", IDENT_LABELS["#floors"], p.floors || "", mlaTip(p));
    put("#size", IDENT_LABELS["#size"], [p.size_min_sf, p.size_max_sf].filter((v) => v !== null && v !== undefined && v !== "")
      .map((v) => Number(v).toLocaleString("en-US")).join(" to "), mlaTip(p));
    put("#area", IDENT_LABELS["#area"], sfText(p.area_sf), mlaTip(p));
    const names = [...new Set([...byName.keys()].map((n) => (n === "recovery_structure" ? "recovery_type" : n)))];
    const ordered = Object.keys(MLA_LABELS).filter((n) => names.includes(n)).concat(names.filter((n) => !(n in MLA_LABELS)));
    for (const n of ordered) {
      if (n === "recovery_type") {
        const rt = byName.get("recovery_type") || [], rs = byName.get("recovery_structure") || [];
        const a = rt.length ? mlaStepped(rt) : "", b = rs.length ? mlaStepped(rs) : "";
        const tips = [...new Set([rt.length ? mlaTip(rt[0]) : "", rs.length ? mlaTip(rs[0]) : ""].filter(Boolean))];
        put(n, mlaLabel(n), a && b ? `${a} (${b})` : a || b, tips.join("\n"));
      } else {
        const list = byName.get(n);
        put(n, mlaLabel(n), mlaStepped(list), mlaTip(list[0]));
      }
    }
    return cells;
  }
  // Profiles sort by their lowest assignment row, then floors, then label. A profile with no assignment sorts last.
  function sortProfiles(profiles, assigns) {
    const minRow = new Map();
    for (const a of assigns) {
      if (a.row_no === null || a.row_no === undefined) continue;
      if (!minRow.has(a.profile_id) || a.row_no < minRow.get(a.profile_id)) minRow.set(a.profile_id, a.row_no);
    }
    const rowOf = (p) => (minRow.has(p.profile_id) ? minRow.get(p.profile_id) : Infinity);
    const byText = (x, y) => String(x || "").localeCompare(String(y || ""), undefined, { numeric: true });
    return [...profiles].sort((x, y) => {
      const rx = rowOf(x), ry = rowOf(y);
      if (rx !== ry) return rx < ry ? -1 : 1;
      return byText(x.floors, y.floors) || byText(x.label || x.profile_id, y.label || y.profile_id);
    });
  }
  // Splits the leased profiles' rows. "Same for all": a row every leased profile states the same way, none blank (the
  // identity rows never fold). "Market rent, renewal" is "same as market rent" when it equals market rent in every
  // profile. What is left is a grid: one row per profile, one column per row that differs.
  function splitRows(leased, idx) {
    const cellsOf = new Map(leased.map((p) => [p.profile_id, profileCells(p, idx)]));
    const cell = (p, k) => cellsOf.get(p.profile_id).get(k);
    const keys = [];
    for (const p of leased) for (const k of cellsOf.get(p.profile_id).keys()) if (!keys.includes(k)) keys.push(k);
    const tipLines = (k) => leased.map((p) => `${p.label || p.profile_id}: ${(cell(p, k) || {}).tip || "no page on file"}`).join("\n");
    const renewalSame = leased.length > 0 && leased.every((p) => {
      const mr = cell(p, "market_rent"), mrr = cell(p, "market_rent_renewal");
      return Boolean(mr && mrr) && mr.text === mrr.text;
    });
    const same = [], varying = [];
    for (const k of keys) {
      if (k === "market_rent_renewal" && renewalSame) {
        same.push({ label: "Market rent, renewal", text: "same as market rent", tip: tipLines(k) });
        continue;
      }
      if (!IDENT_KEYS.includes(k)) {
        const texts = leased.map((p) => (cell(p, k) ? cell(p, k).text : ""));
        if (texts.every((t) => t !== "" && t === texts[0])) {
          same.push({ label: cell(leased[0], k).label, text: texts[0], tip: tipLines(k) });
          continue;
        }
      }
      varying.push(k);
    }
    const labelOf = (k) => IDENT_LABELS[k] || (leased.map((p) => cell(p, k)).find(Boolean) || { label: k }).label;
    const cols = varying.filter((k) => leased.some((p) => cell(p, k))).map((k) => ({ key: k, label: labelOf(k) }));
    return { same, cols, cellsOf };
  }
  // A list of rows (label, text, tip) as a two-column table; the tip is the page and quote
  function valueList(rows, label) {
    return table([
      { key: "label", label: "Assumption", cls: "label" },
      { key: "text", label: "Value", fmt: (v, r) => (r.tip ? el("span", { title: r.tip }, v) : v) },
    ], rows, { kind: "summary", label });
  }
  // Suite to profile: the rent-roll suites (mla_matches) left-joined to the appraisal's assignments on the exact suite
  // id; the assignments with no rent-roll suite follow under "In the appraisal only". Vacant, at expiry and source show
  // as columns only when they vary (a blank counts as a value); otherwise one caption says them.
  function suiteTable(box, d, tenants) {
    const profileName = new Map((d.appraisal_mla_profiles || []).map((p) => [p.profile_id, p.label || p.profile_id]));
    const pl = (id) => (id ? profileName.get(id) || id : "");
    const assigns = d.appraisal_mla_assignments || [], matches = d.mla_matches || [];
    const bySuite = new Map();
    for (const a of assigns) if (a.suite && !bySuite.has(a.suite)) bySuite.set(a.suite, a);
    const tenantOf = new Map((tenants || []).map((t) => [t.suite_id, t]));
    const onRentRoll = new Set(matches.map((m) => m.suite_id));
    const matched = matches.map((m) => {
      const a = bySuite.get(m.suite_id) || null, t = tenantOf.get(m.suite_id) || null;
      return { suite: m.suite_id, a, m, tenant: (t && t.tenant_name) || (a && a.tenant) || "",
        floor: (a && a.floor) || "", area: t && t.area_sf !== undefined && t.area_sf !== null ? t.area_sf : (a ? a.area_sf : null),
        profile: pl(m.profile_id) || "No profile", how: matchLabel(m.status), note: m.note || "" };
    });
    const only = assigns.filter((a) => !a.suite || !onRentRoll.has(a.suite)).map((a) => ({
      suite: a.suite || "", a, m: null, tenant: a.tenant || "", floor: a.floor || "", area: a.area_sf,
      profile: pl(a.profile_id) || "No profile", how: "", note: "No rent-roll suite with this id" }));
    const all = matched.concat(only);
    const distinct = (vals) => [...new Set(vals)];
    // a suite with no assignment has no value to vary: only the assigned suites count (the caption says so)
    const assigned = all.filter((r) => r.a);
    const unassigned = assigned.length < all.length;
    const where = unassigned ? " (where the appraisal assigns the suite)" : "";
    const expiry = distinct(assigned.map((r) => r.a.at_expiry || ""));
    const vacant = distinct(assigned.map((r) => (r.a.vacant ? "yes" : "no")));
    const sources = distinct(matched.map((r) => (r.m ? r.m.source || "" : "")));
    const captions = [];
    if (expiry.length === 1 && expiry[0]) captions.push(`All at expiry: ${expiry[0]}${where}`);
    if (vacant.length === 1 && vacant[0] === "yes") captions.push(`All vacant at the appraisal date${where}`);
    if (sources.length === 1 && sources[0]) captions.push(sourceLabel(sources[0]));
    const cols = [
      { key: "suite", label: "Suite", cls: "label", fmt: (v, r) => el("span", { title: r.a ? mlaTip(r.a) : "" }, v) },
      { key: "tenant", label: "Tenant", cls: "mid" },
    ];
    // Floor only when some row has one (an empty column is noise).
    if (all.some((r) => r.floor)) cols.push({ key: "floor", label: "Floor" });
    cols.push(
      { key: "area", label: "Area (SF)", num: true, fmt: (v) => (v ? Number(v).toLocaleString("en-US") : "") },
      { key: "profile", label: "Profile", cls: "mid" },
      { key: "how", label: "How matched", fmt: (v, r) => (r.m ? el("span", { title: `Match: ${r.m.status}` }, v) : v) },
      { key: "note", label: "Note", cls: "mid" },
    );
    // The appraisal's vacancy is as of its date of value, not today's rent roll: say so in the header.
    if (vacant.length > 1) cols.push({ key: "vacant", label: "Vacant at appraisal", fmt: (v, r) => (r.a ? (r.a.vacant ? "yes" : "no") : "") });
    if (expiry.length > 1) cols.push({ key: "at_expiry", label: "At expiry", fmt: (v, r) => (r.a ? r.a.at_expiry || "" : "") });
    if (sources.length > 1) cols.push({ key: "source", label: "Source", fmt: (v, r) => (r.m ? sourceLabel(r.m.source) : "") });
    box.appendChild(el("h3", {}, "Suite to profile"));
    box.appendChild(el("p", { class: "muted" }, captions.length ? `${captions.join(". ")}.` : "Each suite on the latest rent roll, and the appraisal profile it follows. A suite with no profile takes the appraisal average for its space type."));
    box.appendChild(table(cols, matched, { kind: "wide", label: "Suites on the rent roll matched to appraisal profiles (scrolls sideways)", empty: "No rent-roll suites matched." }));
    if (only.length) {
      box.appendChild(el("p", { class: "muted" }, el("strong", {}, "In the appraisal only"), " · assignments with no suite on the rent roll."));
      box.appendChild(table(cols, only, { kind: "wide", label: "Appraisal assignments with no rent-roll suite (scrolls sideways)" }));
    }
  }

  function mlaV2(box, d, tenants) {
    const profiles = d.appraisal_mla_profiles || [], assigns = d.appraisal_mla_assignments || [];
    const file = d.appraisal_mla_file;
    if (file && file.file_name) box.appendChild(el("p", { class: "muted" }, `From ${file.file_name}.`));
    box.appendChild(el("p", { class: "muted" }, "As the appraisal states them (as read). The valuation uses the leasing terms when the appraisal leasing setting is on (Value a Loan and the batch settings); this page shows what the appraisal says either way. Hover a figure for its page and quote."));
    const idx = termIndex(d);
    const propCells = profiles.filter((p) => p.scope === "property")
      .flatMap((p) => [...profileCells(p, idx).values()].filter((c) => c.key !== "#space"));
    if (propCells.length) {
      box.appendChild(el("h3", {}, "Property"));
      box.appendChild(valueList(propCells, "Property leasing assumptions"));
    }
    const leased = sortProfiles(profiles.filter((p) => p.scope !== "property"), assigns);
    const { same, cols, cellsOf } = splitRows(leased, idx);
    if (same.length) {
      box.appendChild(el("h3", {}, "Same for all profiles"));
      const who = leased.length === 1 ? "The one leased profile states" : `All ${leased.length} leased profiles state`;
      box.appendChild(el("p", { class: "muted" }, `${who} these the same way. Hover for each profile's page and quote.`));
      box.appendChild(valueList(same, "Same for all profiles"));
    }
    if (cols.length && leased.length > 1) {  // one profile: the same list already says all of it
      box.appendChild(el("h3", {}, "By profile"));
      box.appendChild(el("p", { class: "muted" }, "The figures that differ between profiles. Hover a figure for its page and quote."));
      const gridCols = [{ key: "label", label: "Profile", cls: "label" }].concat(cols.map((c) => ({
        key: c.key, label: c.label, fmt: (v, r) => {
          const cl = r.cells.get(c.key);
          return cl ? el("span", { title: cl.tip }, cl.text) : "";
        },
      })));
      box.appendChild(table(gridCols, leased.map((p) => ({ label: p.label || p.profile_id, cells: cellsOf.get(p.profile_id) })),
        { kind: "wide", label: "Appraisal market leasing assumptions by profile (scrolls sideways)" }));
    }
    suiteTable(box, d, tenants);
  }

  async function mla() {
    const box = document.getElementById("tab-mla");
    box.appendChild(el("p", { class: "muted" }, "Loading the appraisal's leasing assumptions…"));
    const rentLoad = api(`${base}/rent-rolls`).catch(() => null);  // the suite names for the suite table; without them it shows the appraisal's
    let d;
    try { d = await mlaFull(); } catch (e) { clear(box); showError(box, e); return; }
    const rr = await rentLoad;
    const tenants = rr && rr.rolls && rr.rolls.length ? rr.rolls[0].tenants : [];
    clear(box);
    box.appendChild(el("h2", {}, "Appraisal market leasing assumptions"));
    if ((d.appraisal_mla_profiles || []).length) { mlaV2(box, d, tenants); return; }
    const entries = d.appraisal_mla || [];
    if (!entries.length) {
      box.appendChild(el("p", { class: "muted" }, "Not available: this loan's batch gave no appraisal market leasing assumptions."));
      return;
    }
    if (entries[0].file_name) box.appendChild(el("p", { class: "muted" }, `From ${entries[0].file_name}.`));
    box.appendChild(el("p", { class: "muted" }, "As the appraisal states them (as read), one column per space type. This read is the earlier, one-column-per-space-type form: the valuation uses it for market rent when the appraisal market rent setting is on, and not for other leasing terms. Hover a figure for its page and quote."));
    const spaces = [...new Set(entries.map((e) => e.space_type_label))].sort((x, y) => (x === "") - (y === ""));
    const byKey = new Map(entries.map((e) => [`${e.space_type_label}\u0000${e.name}`, e]));
    const names = Object.keys(MLA_LABELS).filter((n) => n !== "recovery_structure" && entries.some((e) => e.name === n));
    const cols = [{ key: "label", label: "Assumption", cls: "label" }].concat(spaces.map((sp, i) => ({
      key: `s${i}`, label: sp || "Property", num: true,
      fmt: (v, r) => {
        const e = byKey.get(`${sp}\u0000${r.name}`);
        return e ? el("span", { title: `page ${e.page}: ${e.quote}` }, mlaValue(e)) : "";
      },
    })));
    box.appendChild(table(cols, names.map((n) => ({ name: n, label: MLA_LABELS[n] })), { kind: "wide", label: "Appraisal market leasing assumptions (scrolls sideways)" }));
  }


  // ------------------------------------------------------------ printed rent schedules (2026-11-23)
  const BASIS = { total_month: "/mo", total_year: "/yr", psf_year: "/SF/yr", psf_month: "/SF/mo" };
  async function schedule() {
    const box = document.getElementById("tab-schedule");
    box.appendChild(el("p", { class: "muted" }, "Loading the rent roll's printed schedules…"));
    let rows;
    try { rows = (await api(base)).rent_schedule || []; } catch (e) { clear(box); showError(box, e); return; }
    clear(box);
    box.appendChild(el("h2", {}, "Printed rent and recovery schedules"));
    if (!rows.length) {
      box.appendChild(el("p", { class: "muted" }, "Not available: the latest rent roll gave no future rent or recovery steps."));
      return;
    }
    if (rows[0].file_name) box.appendChild(el("p", { class: "muted" }, `From ${rows[0].file_name}.`));
    box.appendChild(el("p", { class: "muted" }, "As the rent roll prints them (as read; a charge printed for several suites split by area). The valuation uses a suite's rent steps when the step in force ties to its current rent, and recovery steps when a charge steps after the as-of date. Ambiguous entries are not used: those suites keep the default rent and escalation. Warnings V-IN-48 on the valuation say what was applied. Hover a row for its page and quote."));
    const cols = [
      { key: "suite_id", label: "Suite", cls: "label" },
      { key: "kind", label: "Kind", fmt: (v) => v === "lease_through" ? "lease runs to" : v },
      { key: "code", label: "Code" },
      { key: "start", label: "From" },
      { key: "amount", label: "Amount", num: true,
        fmt: (v, r) => v === null || v === undefined || r.kind === "lease_through" ? "" :
          el("span", { title: `page ${r.page ?? "?"}: ${r.quote || ""}` }, "$" + Number(v).toLocaleString("en-US", { maximumFractionDigits: 2 }) + (BASIS[r.basis] || "")) },
      { key: "status", label: "Status", fmt: (v) => v === "ambiguous" ? el("span", { class: "down" }, "ambiguous: not used") : v },
      { key: "note", label: "Note" },
    ];
    box.appendChild(table(cols, rows, { kind: "wide", label: "Printed rent schedules (scrolls sideways)" }));
  }

  // ------------------------------------------------------------ rent rolls
  async function rentrolls() {
    const box = document.getElementById("tab-rentrolls");
    box.appendChild(el("p", { class: "muted" }, "Loading rent rolls…"));
    let d;
    // the tooltips' data loads alongside; if it fails the tenants show without tooltips
    const mlaLoad = mlaFull().catch(() => null);
    try { d = await api(`${base}/rent-rolls`); } catch (e) { showError(box, e); return; }
    const mlaD = await mlaLoad, mlaAll = (mlaD && mlaD.appraisal_mla) || [];
    clear(box);
    if (!d.rolls.length) { box.appendChild(el("p", { class: "muted" }, "Not available: this loan's batch gave no rent roll data.")); return; }
    const latest = d.rolls[0], st = latest.stats || {}, sn = latest.snapshot;
    const units = Boolean(sn.unit_count);
    box.appendChild(el("h2", {}, "Rent rolls"));
    box.appendChild(el("div", { class: "cards" },
      card(pct(sn.occupancy), `occupancy, ${sn.as_of_date}`),
      card(money(sn.inplace_rent_annual), "in-place rent a year"),
      card(units ? money(sn.rent_unit_month) : usd2(sn.rent_psf_year), units ? "rent per occupied unit a month" : "rent per occupied SF a year"),
      st.walt_years !== undefined && st.walt_years !== null ? card(st.walt_years.toFixed(1) + " yrs", "lease term left (rent-weighted)") : "",
      st.top_tenant_share ? card(pct(st.top_tenant_share), "largest tenant's share of rent") : "",
      card(String(d.rolls.length), "rent rolls")));
    const asc = d.rolls.slice().reverse();
    const grid = el("div", { class: "chart-grid" });
    grid.appendChild(lineChart("Occupancy", [{ name: "Occupancy", cls: "s1", points: asc.map((r) => ({ x: r.snapshot.as_of_date, y: r.snapshot.occupancy })) }], pctShort, { yMax: 1 }));
    grid.appendChild(lineChart(units ? "Rent per occupied unit a month" : "Rent per occupied SF a year", [{ name: "Rent", cls: "s2",
      points: asc.map((r) => ({ x: r.snapshot.as_of_date, y: units ? r.snapshot.rent_unit_month : r.snapshot.rent_psf_year })) }],
      (v) => "$" + v.toFixed(units ? 0 : 2)));
    if (asc.some((r) => r.stats && r.stats.walt_years !== null)) {
      grid.appendChild(lineChart("Lease term left and concentration", [
        { name: "Top tenant share", cls: "s3", points: asc.map((r) => ({ x: r.snapshot.as_of_date, y: r.stats && r.stats.top_tenant_share })) },
        { name: "Top 5 share", cls: "s4", points: asc.map((r) => ({ x: r.snapshot.as_of_date, y: r.stats && r.stats.top5_share })) },
      ], pctShort, { yMin: 0, yMax: 1 }));
    }
    box.appendChild(grid);
    if (d.rolls.length < 2) box.appendChild(el("p", { class: "muted" }, "One rent roll so far: changes appear once a later rent roll is prepared."));

    box.appendChild(el("h3", {}, "Each rent roll"));
    box.appendChild(table([
      { key: "as_of", label: "As of", cls: "nowrap", fmt: (v, r) => r.snapshot.as_of_date },
      { key: "occ", label: "Occupancy", num: true, fmt: (v, r) => pct(r.snapshot.occupancy) },
      { key: "area", label: units ? "Units (occupied)" : "Occupied SF / NRA", num: true, fmt: (v, r) => units
        ? `${r.snapshot.occupied_units ?? ""} / ${r.snapshot.unit_count ?? ""}`
        : `${(r.snapshot.occupied_sf || 0).toLocaleString("en-US")} / ${(r.snapshot.nra_sf || r.snapshot.total_sf || 0).toLocaleString("en-US")}` },
      { key: "rent", label: "In-place rent a year", num: true, fmt: (v, r) => money(r.snapshot.inplace_rent_annual) },
      { key: "psf", label: units ? "$/unit/mo" : "$/SF/yr", num: true, fmt: (v, r) => units ? money(r.snapshot.rent_unit_month) : usd2(r.snapshot.rent_psf_year) },
      { key: "tenants", label: "Tenants", num: true, fmt: (v, r) => r.stats ? String(r.stats.tenants) : "" },
      { key: "walt", label: "Lease term left", num: true, fmt: (v, r) => r.stats && r.stats.walt_years !== null ? r.stats.walt_years.toFixed(1) + " yrs" : "" },
      { key: "top", label: "Top tenant", num: true, fmt: (v, r) => r.stats ? pct(r.stats.top_tenant_share) : "" },
      { key: "top5", label: "Top 5", num: true, fmt: (v, r) => r.stats ? pct(r.stats.top5_share) : "" },
      { key: "file", label: "File", cls: "path", fmt: (v, r) => r.snapshot.file_name },
    ], d.rolls, { kind: "wide", label: "Rent rolls" }));

    for (const c of d.changes) {
      box.appendChild(el("h3", {}, `Changes from ${c.from} to ${c.to}`));
      const t = (rows, cols, empty) => table(cols, rows, { kind: "summary", empty });
      const who = [{ key: "tenant_name", label: "Tenant", cls: "mid" }, { key: "suite_id", label: "Suite" },
        { key: "area_sf", label: "SF", num: true, fmt: (v) => v ? Number(v).toLocaleString("en-US") : "" },
        { key: "rent_annual", label: "Rent a year", num: true, fmt: (v) => money(v) }, { key: "lease_exp", label: "Lease ends", cls: "nowrap" }];
      box.appendChild(el("div", { class: "chart-grid" },
        el("div", {}, el("h3", {}, `New tenants (${c.new.length})`), t(c.new, who, "None.")),
        el("div", {}, el("h3", {}, `Left (${c.departed.length})`), t(c.departed, who, "None."))));
      box.appendChild(el("div", { class: "chart-grid" },
        el("div", {}, el("h3", {}, `Rent changed (${c.rent_changed.length})`), t(c.rent_changed, [
          { key: "tenant_name", label: "Tenant", cls: "mid" }, { key: "from", label: "Was", num: true, fmt: (v) => money(v) },
          { key: "to", label: "Now", num: true, fmt: (v) => money(v) }, { key: "change", label: "Change", num: true, fmt: (v) => signed(v) }], "None.")),
        el("div", {}, el("h3", {}, `Leases extended (${c.extended.length})`), t(c.extended, [
          { key: "tenant_name", label: "Tenant", cls: "mid" }, { key: "from", label: "Was ending", cls: "nowrap" }, { key: "to", label: "Now ends", cls: "nowrap" }], "None."))));
    }

    box.appendChild(el("h3", {}, "Tenants on each rent roll"));
    for (const r of d.rolls) {
      if (!r.tenants.length) continue;
      box.appendChild(el("details", { class: "block" },
        el("summary", {}, `${r.snapshot.as_of_date} · ${r.snapshot.file_name || ""} · ${r.tenants.length} suites`),
        table([
          { key: "suite_id", label: "Suite", cls: "label" },
          { key: "tenant_name", label: "Tenant", cls: "mid", fmt: (v, t) => {
            const tip = mlaSuiteTip(mlaD, t.suite_id) || mlaTooltip(mlaAll, t.space_type);
            return tip ? el("span", { class: "has-tip", title: tip }, text(v)) : text(v);
          } },
          { key: "status", label: "Status" },
          { key: "space_type", label: "Space" },
          { key: "area_sf", label: "SF", num: true, fmt: (v) => v ? Number(v).toLocaleString("en-US") : "" },
          { key: "rent_annual", label: "Rent a year", num: true, fmt: (v) => money(v) },
          { key: "rent_psf_year", label: "$/SF/yr", num: true, fmt: usd2 },
          { key: "lease_start", label: "Start", cls: "nowrap" },
          { key: "lease_exp", label: "Ends", cls: "nowrap" },
          { key: "recovery_type", label: "Recoveries" },
          { key: "market_rent_psf_year", label: "Market $/SF", num: true, fmt: usd2 },
        ], r.tenants, { kind: "grid", label: "Tenants (scrolls sideways)" })));
    }
  }

  // ------------------------------------------------------------ what a valuation used (avm/monitor/basis.py)
  const RATE_UNITS = new Set(["rate", "share", "pct"]);
  const amount = (v, unit) => {
    if (v === null || v === undefined || v === "") return "";
    if (RATE_UNITS.has(unit)) return `${(Number(v) * 100).toFixed(2)}%`;
    if (/^usd/.test(unit || "")) return `$${Number(v).toLocaleString(undefined, { maximumFractionDigits: 2 })}`;
    return Number(v).toLocaleString(undefined, { maximumFractionDigits: 4 });
  };
  const facts = (rows) => el("table", { class: "facts" }, el("tbody", {},
    ...rows.map(([k, v]) => el("tr", {}, el("th", { scope: "row" }, k), el("td", {}, v === null || v === undefined || v === "" ? "" : String(v))))));
  const approachSummary = (a, lines) => lines.filter(([, v]) => v !== null && v !== undefined && v !== "")
    .map(([k, v]) => `${k} ${v}`).join("; ");

  function runBasis(run, open) {
    const title = `${(run.run_at || "").slice(0, 16).replace("T", " ")} · ${run.source} · ${run.batch || ""} · ${money(run.value_reconciled)}`;
    const body = [];
    const b = run.basis;
    if (!b) {
      body.push(el("p", { class: "muted" }, run.basis_note || "No assumptions recorded for this run."));
      return el("details", { class: "fold", open }, el("summary", {}, title), ...body);
    }
    const p = b.property || {}, s = b.settings || {}, c = b.cbsa || {}, m = b.meta || {};
    body.push(facts([
      ["CBSA", c.code ? (c.name ? `${c.code} · ${c.name}` : `${c.code} (not in the CBSA table)`) : "none on the property"],
      ["Property type", p.property_type], ["Subtype", p.subtype || "none"], ["State", p.state],
      ["Quality score", p.quality_score], ["NRA SF", p.nra_sf ? Number(p.nra_sf).toLocaleString("en-US") : ""],
      ["Units", p.unit_count], ["Year built", p.year_built || "not provided"],
      ["Hold", s.hold_years ? `${s.hold_years} years` : ""], ["Discount timing", s.discount_timing],
      ["Terminal NOI basis", s.terminal_noi_basis], ["As of", m.as_of], ["Run status", m.status],
    ]));
    const A = b.approaches || {};
    const dcf = A.dcf || {}, cap = A.cap || {}, idx = A.index || {};
    body.push(el("h3", {}, "Approaches"));
    body.push(table([
      { key: "approach", label: "Approach", cls: "nowrap" },
      { key: "value", label: "Value", num: true, fmt: (v) => money(v) },
      { key: "weight", label: "Weight", num: true, fmt: (v) => (v === null || v === undefined ? "" : pct(v, 0)) },
      { key: "low", label: "Low", num: true, fmt: (v) => money(v) },
      { key: "high", label: "High", num: true, fmt: (v) => money(v) },
      { key: "key", label: "Key assumptions", cls: "wide" },
    ], [
      { approach: "Direct cap", ...cap, key: approachSummary(cap, [
        ["cap rate", cap.cap_rate !== undefined ? pct(cap.cap_rate, 2) : null], ["from", cap.cap_source],
        ["NOI capitalized", money(cap.noi_in_place)], ["less", cap.cap_deduct ? money(cap.cap_deduct) : null],
        ["occupancy", cap.occupancy !== undefined ? pct(cap.occupancy, 1) : null]]) },
      { approach: "DCF", ...dcf, key: approachSummary(dcf, [
        ["discount rate", dcf.discount_rate !== undefined ? pct(dcf.discount_rate, 2) : null],
        ["exit cap", dcf.exit_cap_rate !== undefined ? pct(dcf.exit_cap_rate, 2) : null],
        ["terminal NOI", money(dcf.terminal_noi)], ["going-in cap implied", dcf.implied_going_in_cap !== undefined ? pct(dcf.implied_going_in_cap, 2) : null],
        ["terminal share of value", dcf.terminal_share !== undefined ? pct(dcf.terminal_share, 1) : null],
        ["timing", dcf.timing]]) },
      { approach: "Indexed", ...idx, key: approachSummary(idx, [
        ["appraisal", idx.appraisal_value ? money(idx.appraisal_value) : null],
        ["date of value", idx.date_of_value], ["indexed by", idx.cut],
        ["basis", idx.basis], ["lag quarters", idx.lag_quarters]]) },
    ], { kind: "summary", empty: "No approach values." }));
    const rents = b.market_rents || [];
    body.push(el("h3", {}, "Market rents"));
    body.push(table([
      { key: "unit_type", label: "Unit type", cls: "nowrap", fmt: (v) => v || "" },
      { key: "value", label: "Market rent", num: true, fmt: (v, r) => amount(v, r.unit) },
      { key: "unit", label: "Unit" },
      { key: "source", label: "Source" },
      { key: "level", label: "Library level", fmt: (v) => v || "" },
      { key: "locator", label: "Where", cls: "path", fmt: (v) => v || "" },
    ], rents, { kind: "summary", empty: "No market rent recorded for this valuation." }));
    const rows = (b.assumptions || []).map((r) => ({ ...r, shown: amount(r.value, r.unit) }));
    body.push(el("details", { class: "fold" }, el("summary", {}, `Every assumption used (${rows.length})`), table([
      { key: "field", label: "Assumption", cls: "nowrap" },
      { key: "unit_type", label: "Unit type", fmt: (v) => v || "" },
      { key: "year", label: "Year", fmt: (v) => (v ? String(v) : "") },
      { key: "shown", label: "Value", num: true },
      { key: "unit", label: "Unit" },
      { key: "source", label: "Source" },
      { key: "level", label: "Library level", fmt: (v) => v || "" },
      { key: "locator", label: "Where", cls: "path", fmt: (v) => v || "" },
    ], rows, { kind: "grid", label: "Assumptions used by this valuation (scrolls sideways)" })));
    return el("details", { class: "fold", open }, el("summary", {}, title), ...body);
  }

  // ------------------------------------------------------------ input versions and comparing two valuations (2026-11-27)
  async function versionsPanel(box) {
    box.appendChild(el("h3", {}, "Input versions"));
    const holder = el("div", {});
    box.appendChild(holder);
    holder.appendChild(el("p", { class: "muted", text: "Loading the input versions…" }));
    let d2;
    try { d2 = await api(`/api/loans/${encodeURIComponent(loanId)}/versions`); } catch (e) { showError(holder, e); return; }
    clear(holder);
    if (!d2.versions.length) {
      holder.appendChild(el("p", { class: "muted" }, "No input versions yet: each loan package imported is kept here."));
      return;
    }
    holder.appendChild(el("p", { class: "muted" }, "Each loan package imported is kept as a version, time-stamped. Activate one to make it the loan's inputs again, then value the loan."));
    holder.appendChild(table([
      { key: "seq", label: "Version", num: true, fmt: (v) => `v${v}` },
      { key: "created_at", label: "Imported (UTC)", cls: "nowrap", fmt: (v) => (v || "").slice(0, 16).replace("T", " ") },
      { key: "as_of", label: "As of", cls: "nowrap" },
      { key: "active", label: "", fmt: (v) => (v ? "active" : "") },
      { key: "seq", label: "", fmt: (v, r) => (r.active ? "" : el("button", { type: "button", onclick: () => activateVersion(v, holder) }, "Activate")) },
    ], d2.versions, { kind: "summary" }));
  }

  async function activateVersion(seq, holder) {
    try {
      await api(`/api/loans/${encodeURIComponent(loanId)}/versions/${seq}/activate`, { json: {} });
      window.location.reload();
    } catch (e) { showError(holder, e); }
  }

  function comparePanel(runs) {
    const box = el("div", { class: "compare" });
    box.appendChild(el("h3", {}, "Compare two valuations"));
    if (runs.length < 2) { box.appendChild(el("p", { class: "muted" }, "Two valuations to compare.")); return box; }
    const label = (r) => `${(r.run_at || "").slice(0, 16).replace("T", " ")} · ${r.label || r.source} · ${money(r.value_reconciled)}`;
    const pick = (name, idx) => {
      const s2 = el("select", { name }, ...runs.map((r, i) => el("option", { value: String(i) }, label(r))));
      s2.selectedIndex = idx;
      return s2;
    };
    const a = pick("cmp-a", 0), b = pick("cmp-b", 1);
    const out = el("div", {});
    const show = () => { clear(out); out.appendChild(compareTable(runs[Number(a.value)], runs[Number(b.value)])); };
    a.addEventListener("change", show);
    b.addEventListener("change", show);
    show();
    box.appendChild(el("p", { class: "controls" }, "A ", a, " B ", b));
    box.appendChild(out);
    return box;
  }

  function compareTable(A, B) {
    const opt = (f, v) => (v === null || v === undefined ? "" : f(v));
    const figs = [
      ["Input version", (r) => (r.input_version_seq ? `v${r.input_version_seq}` : ""), (v) => v],
      ["Label", (r) => r.label || "", (v) => v],
      ["Reconciled value", (r) => r.value_reconciled, money],
      ["DCF", (r) => r.value_dcf, money],
      ["Direct cap", (r) => r.value_cap, money],
      ["Indexed", (r) => r.value_indexed, money],
      ["NOI used", (r) => r.noi_t12 ?? r.noi_in_place, money],
      ["Cap rate", (r) => r.cap_rate, (v) => pct(v, 2)],
      ["Discount rate", (r) => r.discount_rate, (v) => pct(v, 2)],
      ["Exit cap", (r) => r.exit_cap_rate, (v) => pct(v, 2)],
      ["MLA mode", (r) => (r.settings && r.settings.mla_mode) || "", (v) => v],
      ["Market rent from appraisal", (r) => (r.settings ? String(r.settings.market_rent_from_appraisal ?? "") : ""), (v) => v],
    ];
    const rows = figs.map(([name, get, f]) => ({ figure: name, a: opt(f, get(A)), b: opt(f, get(B)) }));
    return table([
      { key: "figure", label: "Figure", cls: "mid" },
      { key: "a", label: "A", num: true },
      { key: "b", label: "B", num: true },
    ], rows, { kind: "summary", label: "Two valuations side by side" });
  }

  // ------------------------------------------------------------ valuations
  async function valuations() {
    const box = document.getElementById("tab-valuations");
    box.appendChild(el("p", { class: "muted" }, "Loading valuations…"));
    let d;
    try { d = await api(`${base}/valuations`); } catch (e) { showError(box, e); return; }
    clear(box);
    if (!d.runs.length) { box.appendChild(el("p", { class: "muted" }, "No valuation run for this loan yet. Value it on the Value a loan page.")); return; }
    const v = d.runs[0];
    box.appendChild(el("h2", {}, "Valuations"));
    box.appendChild(el("div", { class: "cards" },
      card(money(v.value_reconciled), `latest value, as of ${v.as_of || ""}`),
      card(signed(v.change_vs_previous), "change vs the previous run"),
      card(pct(v.implied_cap, 2), "implied cap rate (NOI / value)"),
      card(String(d.runs.length), "valuation runs")));
    const asc = d.runs.slice().reverse().filter((r) => r.run_at);
    const x = (r) => r.run_at.slice(0, 16);
    const grid = el("div", { class: "chart-grid" });
    grid.appendChild(lineChart("Value by run", [
      { name: "Reconciled", cls: "s1", points: asc.map((r) => ({ x: x(r), y: r.value_reconciled })) },
      { name: "DCF", cls: "s2", points: asc.map((r) => ({ x: x(r), y: r.value_dcf })) },
      { name: "Direct cap", cls: "s3", points: asc.map((r) => ({ x: x(r), y: r.value_cap })) },
      { name: "Indexed", cls: "s4", points: asc.map((r) => ({ x: x(r), y: r.value_indexed })) },
    ], usdShort));
    grid.appendChild(lineChart("Implied cap rate by run (NOI / value)", [
      { name: "Implied cap", cls: "s3", points: asc.map((r) => ({ x: x(r), y: r.implied_cap })) },
    ], (v) => (v * 100).toFixed(1) + "%"));
    box.appendChild(grid);
    box.appendChild(el("h3", {}, "What each valuation used"));
    box.appendChild(el("p", { class: "muted" }, "Each run as it was valued: the CBSA, every approach's value and key assumptions, the market rents, and every assumption with its source and library level. Newest first."));
    d.runs.forEach((r, i) => box.appendChild(runBasis(r, i === 0)));
    box.appendChild(comparePanel(d.runs));
    versionsPanel(box);  // its own list loads after this page's; it appends its heading now
    box.appendChild(el("h3", {}, "Every valuation run"));
    box.appendChild(table([
      { key: "run_at", label: "Run (UTC)", cls: "nowrap", fmt: (v) => (v || "").slice(0, 16).replace("T", " ") },
      { key: "source", label: "Kind", cls: "nowrap" },
      { key: "as_of", label: "As of", cls: "nowrap" },
      { key: "value_reconciled", label: "Value", num: true, fmt: (v) => money(v) },
      { key: "change_vs_previous", label: "vs previous", num: true, fmt: (v) => signed(v) },
      { key: "value_dcf", label: "DCF", num: true, fmt: (v) => money(v) },
      { key: "value_cap", label: "Direct cap", num: true, fmt: (v) => money(v) },
      { key: "value_indexed", label: "Indexed", num: true, fmt: (v) => money(v) },
      { key: "value_psf", label: "$/SF", num: true, fmt: (v) => v ? "$" + Number(v).toFixed(0) : "" },
      { key: "noi_t12", label: "NOI used", num: true, fmt: (v, r) => money(v ?? r.noi_in_place) },
      { key: "implied_cap", label: "Implied cap", num: true, fmt: (v) => pct(v, 2) },
      { key: "cap_rate", label: "Cap rate", num: true, fmt: (v) => pct(v, 2) },
      { key: "discount_rate", label: "Discount", num: true, fmt: (v) => pct(v, 2) },
      { key: "exit_cap_rate", label: "Exit cap", num: true, fmt: (v) => pct(v, 2) },
      { key: "label", label: "Label", cls: "mid", fmt: (v) => v || "" },
      { key: "input_version_seq", label: "Inputs", num: true, fmt: (v) => (v ? `v${v}` : "") },
      { key: "n_flags", label: "Flags", num: true },
      { key: "link", label: "", fmt: (v, r) => r.workbook_url ? el("a", { href: r.workbook_url }, "xlsx") : r.run_url ? el("a", { href: r.run_url }, "run") : "" },
    ], d.runs, { kind: "grid", label: "Valuation runs (scrolls sideways)" }));
  }

  // ------------------------------------------------------------ loan: terms and forecast schedule (plan 5.2)
  async function loan() {
    const box = document.getElementById("tab-loan");
    box.appendChild(el("p", { class: "muted" }, "Loading the loan terms…"));
    let d;
    try { d = await api(`${base}/loan`); } catch (e) { clear(box); showError(box, e); return; }
    clear(box);
    box.appendChild(el("h2", {}, "Loan terms and schedule"));
    if (!d.batches.length) {
      box.appendChild(el("p", { class: "muted" }, "No loan schedule recorded. Enter the terms on the Value a loan page, then run the batch."));
      return;
    }
    const b = d.batches[0];
    const t = b.terms || {};
    const val = (k) => (t[k] && t[k].value !== undefined) ? t[k].value : "";
    box.appendChild(table([
      { key: "batch", label: "Batch" }, { key: "status", label: "Debt status" },
      { key: "rate", label: "Note rate" }, { key: "payment", label: "Payment" },
      { key: "balloon", label: "Balloon" }, { key: "maturity", label: "Maturity" },
      { key: "reviewed", label: "Reviewed by" },
    ], [{ batch: b.batch, status: b.debt_status, rate: val("note_rate") !== "" ? pct(val("note_rate"), 3) : "",  // 0% is a rate, not blank; 6.25% keeps its decimals
          payment: b.payment !== null && b.payment !== undefined ? usd2(b.payment)
            : (b.schedule && b.schedule.length ? "interest only" : ""), balloon: usd2(b.balloon), maturity: b.maturity || "",
          reviewed: b.reviewed_by || "" }], { kind: "summary" }));
    if (!b.schedule.length) {
      box.appendChild(el("p", { class: "muted" }, `No schedule rows: the loan is ${b.debt_status}.`));
      return;
    }
    box.appendChild(table([
      { key: "k", label: "Period" }, { key: "due", label: "Due" }, { key: "days", label: "Days" },
      { key: "begin", label: "Begin balance" }, { key: "interest", label: "Interest" }, { key: "principal", label: "Principal" },
      { key: "balloon", label: "Balloon" }, { key: "payment", label: "Payment" }, { key: "end", label: "End balance" },
    ], b.schedule, { kind: "grid", label: "Schedule (scrolls sideways)" }));
  }

  for (const t of TABS) document.getElementById(`t-${t}`).addEventListener("click", () => show(t));
  show((window.location.hash || "").slice(1));
})();
