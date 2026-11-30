// Loan workspace tabs: Tenancy & rollover hub (rollover wall, WALT/MTM/concentration trends,
// period-pair tenancy diffs, searchable/sortable rent roll explorer, printed schedules, appraisal MLA),
// Operating statements, Valuations, and Loan terms & schedule (each loaded on first open).
"use strict";
(() => {
  const { api, el, clear, money, pct, table, showError, text } = AVM;
  const { lineChart, rolloverWallChart, usdShort, pctShort } = MON;
  const loanId = decodeURIComponent(window.location.pathname.split("/").filter(Boolean)[1] || "");
  const base = `/api/monitor/loans/${encodeURIComponent(loanId)}`;
  const loaded = {};
  const TABS = ["overview", "tenancy", "statements", "valuations", "loan"];
  const LEGACY_TAB = { rentrolls: "tenancy", mla: "tenancy", schedule: "tenancy" };

  const signed = (v, d = 1) => v === null || v === undefined ? "" : (v >= 0 ? "+" : "") + (v * 100).toFixed(d) + "%";
  const signedPts = (v, d = 1) => v === null || v === undefined ? "" : (v >= 0 ? "+" : "") + (v * 100).toFixed(d) + " pts";
  const signedMoney = (v) => v === null || v === undefined ? "" : (Math.abs(v) < 0.5 ? "$0" : (v > 0 ? "+" : "-") + money(Math.abs(v)));
  const signedSf = (v) => v === null || v === undefined ? "" : (Math.abs(v) < 0.5 ? "0 SF" : (v > 0 ? "+" : "-") + Math.round(Math.abs(v)).toLocaleString("en-US") + " SF");
  const usd2 = (v) => v === null || v === undefined ? "" : "$" + Number(v).toFixed(2);
  const sfFmt = (v) => (v === null || v === undefined || v === "" ? "" : Math.round(Number(v)).toLocaleString("en-US"));
  const card = (n, l, sub, cls) => el("div", { class: "card" },
    el("div", { class: cls ? `n ${cls}` : "n" }, n || "–"),
    el("div", { class: "l" }, l),
    sub ? el("div", { class: "sub" }, sub) : null);
  const moveCls = (v, worseIfUp) => v === null || v === undefined || Math.abs(v) < 0.05 ? "num" :
    ((v > 0) !== Boolean(worseIfUp) ? "num up" : "num down") + (Math.abs(v) >= 0.15 ? " mover" : "");
  const isCost = (code, section) => section === "opex" || code === "total_opex" || code === "reserves" || ["vacancy_loss", "credit_loss", "concessions"].includes(code);
  const pretty = (code, hotel) => {
    if (hotel) {
      if (code === "ebitda") return "EBITDA (before FF&E)";
      if (code === "reserves") return "FF&E reserve";
      if (code === "noi") return "Hotel NOI (after FF&E)";
    }
    return (code || "").split("_").join(" ");
  };

  function yearsBetween(a, b) {
    if (!a || !b) return null;
    const da = Date.parse(String(a).slice(0, 10)), db = Date.parse(String(b).slice(0, 10));
    if (Number.isNaN(da) || Number.isNaN(db)) return null;
    return (db - da) / (365.25 * 86400000);
  }

  let overviewCache = null;
  async function mlaFull() {
    if (overviewCache === null) {
      overviewCache = await (window.AVM_LOAN_OVERVIEW || api(base));
    }
    return overviewCache;
  }

  // ------------------------------------------------------------ tabs
  let pendingAnchor = null;
  function show(rawTab) {
    let tab = rawTab;
    if (rawTab in LEGACY_TAB) {
      pendingAnchor = rawTab === "mla" ? "sec-mla" : rawTab === "schedule" ? "sec-schedule" : null;
      tab = LEGACY_TAB[rawTab];
    }
    if (!TABS.includes(tab)) tab = "overview";
    for (const t of TABS) {
      const panel = document.getElementById(`tab-${t}`);
      const btn = document.getElementById(`t-${t}`);
      if (panel) panel.classList.toggle("hidden", t !== tab);
      if (btn) btn.setAttribute("aria-selected", String(t === tab));
    }
    if (tab !== "overview" && !loaded[tab]) {
      loaded[tab] = true;
      ({ tenancy, statements, valuations, loan })[tab]();
    } else if (pendingAnchor) {
      openSection(pendingAnchor);
      pendingAnchor = null;
    }
    history.replaceState(null, "", window.location.pathname + window.location.search + (tab === "overview" ? "" : "#" + tab));
  }

  function openSection(id) {
    const node = document.getElementById(id);
    if (!node) return;
    if (node.tagName === "DETAILS") node.open = true;
    node.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  // ------------------------------------------------------------ operating statements
  async function statements() {
    const box = document.getElementById("tab-statements");
    box.appendChild(el("p", { class: "muted" }, "Loading statements…"));
    let s;
    try { s = await api(`${base}/statements`); } catch (e) { showError(box, e); return; }
    clear(box);
    if (!s.files.length) { box.appendChild(el("p", { class: "muted" }, "Not available: this loan's batch gave no operating statement data.")); return; }
    const isHotel = Boolean(s.is_hotel);
    const perSf = s.size_sf && !s.units, perUnit = Boolean(s.units);
    const unitNoun = isHotel ? "key" : "unit";
    const noiLabel = isHotel ? "Hotel NOI (after FF&E)" : "NOI";
    const last = s.ratios[s.ratios.length - 1];
    const noiLine = s.line_history.find((h) => h.line_code === "noi");
    box.appendChild(el("h2", {}, "Operating statements"));
    if (s.hotel_ffe_missing) {
      box.appendChild(el("div", { class: "msg warn" },
        "No FF&E reserve line was found on one or more hotel statements — NOI shown may be before FF&E reserves (EBITDA)."));
    }
    box.appendChild(el("div", { class: "cards" },
      card(last ? money(last.noi) : "", last ? `${noiLabel}, 12 mo to ${last.period_end}` : `${noiLabel}, T12`,
        isHotel && last && last.ebitda !== null && last.ebitda !== undefined ? `EBITDA ${money(last.ebitda)}` : null),
      isHotel && last && last.ffe_reserve !== null && last.ffe_reserve !== undefined
        ? card(money(last.ffe_reserve), "FF&E reserve (T12)",
            last.ffe_pct_egi !== null && last.ffe_pct_egi !== undefined ? `${pct(last.ffe_pct_egi, 1)} of revenue` : null) : null,
      card(last ? pct(last.noi_margin) : "", isHotel ? "Hotel NOI margin" : "NOI margin (NOI / EGI)"),
      card(last ? pct(last.expense_ratio) : "", "expense ratio (opex / EGI)"),
      card(last ? (perUnit ? money(last.noi_unit) : usd2(last.noi_psf)) : "", perUnit ? `NOI per ${unitNoun} / yr` : "NOI per SF / yr"),
      card(s.same_months && noiLine ? signed(noiLine.recent_yoy) : (last ? signed(last.noi_yoy) : ""),
        s.same_months ? `NOI, ${s.same_months.months} mo to ${s.same_months.to} YoY` : "NOI, year over year"),
      card(String(s.files.length), "statement files")));

    const grid = el("div", { class: "chart-grid" });
    grid.appendChild(lineChart(isHotel ? "Hotel NOI margin and expense ratio (trailing 12)" : "NOI margin and expense ratio (trailing 12)", [
      { name: isHotel ? "Hotel NOI margin" : "NOI margin", cls: "s1", points: s.ratios.map((r) => ({ x: r.period_end, y: r.noi_margin })) },
      { name: "Expense ratio", cls: "s3", points: s.ratios.map((r) => ({ x: r.period_end, y: r.expense_ratio })) },
    ], pctShort, { empty: "No trailing 12 yet." }));
    if (perSf || perUnit) {
      const k = perUnit ? "_unit" : "_psf";
      grid.appendChild(lineChart(perUnit ? `Per ${unitNoun} a year (trailing 12)` : "Per SF a year (trailing 12)", [
        { name: "EGI", cls: "s2", points: s.ratios.map((r) => ({ x: r.period_end, y: r["egi" + k] })) },
        { name: "Expenses", cls: "s3", points: s.ratios.map((r) => ({ x: r.period_end, y: r["opex" + k] })) },
        { name: noiLabel, cls: "s1", points: s.ratios.map((r) => ({ x: r.period_end, y: r["noi" + k] })) },
      ], perUnit ? usdShort : (v) => "$" + v.toFixed(0), { empty: "No trailing 12 yet." }));
    }
    box.appendChild(grid);

    const ends = s.trailing_12_ends.slice(-6);
    const cols = [{ key: "line_code", label: "Line", cls: "label", fmt: (v) => el("span", { class: ["egi", "noi", "ebitda", "total_opex"].includes(v) ? "mover" : null }, pretty(v, isHotel)) },
      ...ends.map((e) => ({ key: e, label: `T12 to ${e}`, num: true, fmt: (v, r) => money(r.values[e]) }))];
    if (s.same_months) {
      cols.push({ key: "recent", label: `${s.same_months.months} mo to ${s.same_months.to}`, num: true, fmt: (v) => money(v) });
      cols.push({ key: "year_earlier", label: `Same months to ${s.same_months.year_earlier_to}`, num: true, fmt: (v) => money(v) });
      cols.push({ key: "recent_yoy", label: "Change", num: true, fmt: (v) => signed(v) });
    } else {
      cols.push({ key: "yoy", label: "YoY", num: true, fmt: (v) => signed(v) });
    }
    box.appendChild(el("h3", {}, "Line items over time"));
    box.appendChild(el("p", { class: "muted" },
      (isHotel ? "Hotel NOI is shown after backing out FF&E reserves (USALI EBITDA less Replacement Reserve). " : "")
      + "Each line as coded, summed over each trailing 12. Changes of 15% or more are in bold; green is better, red worse."));
    const t = table(cols, s.line_history, { kind: "wide", label: "Line items over time" });
    t.querySelectorAll("tbody tr").forEach((tr, i) => {
      const r = s.line_history[i]; if (!r) return;
      const v = s.same_months ? r.recent_yoy : r.yoy;
      const td = tr.lastElementChild; if (td) td.className = moveCls(v, isCost(r.line_code, r.section));
    });
    box.appendChild(t);

    box.appendChild(el("h3", {}, "Trailing-12 ratios"));
    const unitCols = perUnit
      ? [{ key: "egi_unit", label: `EGI / ${unitNoun}`, num: true, fmt: (v) => money(v) }, { key: "opex_unit", label: `Opex / ${unitNoun}`, num: true, fmt: (v) => money(v) }, { key: "noi_unit", label: `NOI / ${unitNoun}`, num: true, fmt: (v) => money(v) }]
      : perSf ? [{ key: "egi_psf", label: "EGI / SF", num: true, fmt: usd2 }, { key: "opex_psf", label: "Opex / SF", num: true, fmt: usd2 }, { key: "noi_psf", label: "NOI / SF", num: true, fmt: usd2 }] : [];
    box.appendChild(table([
      { key: "period_end", label: "12 months to", cls: "nowrap" },
      { key: "egi", label: "EGI", num: true, fmt: (v) => money(v) },
      { key: "opex", label: "Expenses", num: true, fmt: (v) => money(v) },
      ...(isHotel ? [
        { key: "ebitda", label: "EBITDA", num: true, fmt: (v) => money(v) },
        { key: "ffe_reserve", label: "FF&E reserve", num: true, fmt: (v) => money(v) },
      ] : []),
      { key: "noi", label: noiLabel, num: true, fmt: (v) => money(v) },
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

  // ------------------------------------------------------------ appraisal market leasing assumptions (v2 + v1)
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
  function mlaTooltip(entries, spaceType) {
    const mine = entries.filter((e) => spaceType && e.space_type === spaceType);
    if (!mine.length) return entries.length ? `No appraisal leasing assumptions for ${spaceType || "this space"}` : "";
    const labels = [...new Set(mine.map((e) => e.space_type_label))];
    return labels.map((l) => [`Appraisal MLA: ${l || spaceType}`].concat(Object.keys(MLA_LABELS).filter((n) => n !== "recovery_structure")
      .map((n) => mine.find((e) => e.space_type_label === l && e.name === n))
      .filter(Boolean).map((e) => `${MLA_LABELS[e.name]}: ${mlaValue(e)}`)).join("\n")).join("\n\n");
  }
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
  const IDENT_KEYS = ["#space", "#floors", "#size", "#area"];
  const IDENT_LABELS = { "#space": "Space type", "#floors": "Floors", "#size": "Suite size", "#area": "Area" };
  const termIndexCache = new WeakMap();
  function termIndex(d) {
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
  function valueList(rows, label) {
    return table([
      { key: "label", label: "Assumption", cls: "label" },
      { key: "text", label: "Value", fmt: (v, r) => (r.tip ? el("span", { title: r.tip }, v) : v) },
    ], rows, { kind: "summary", label });
  }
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
    if (all.some((r) => r.floor)) cols.push({ key: "floor", label: "Floor" });
    cols.push(
      { key: "area", label: "Area (SF)", num: true, fmt: (v) => (v ? Number(v).toLocaleString("en-US") : "") },
      { key: "profile", label: "Profile", cls: "mid" },
      { key: "how", label: "How matched", fmt: (v, r) => (r.m ? el("span", { title: `Match: ${r.m.status}` }, v) : v) },
      { key: "note", label: "Note", cls: "mid" },
    );
    if (vacant.length > 1) cols.push({ key: "vacant", label: "Vacant at appraisal", fmt: (v, r) => (r.a ? (r.a.vacant ? "yes" : "no") : "") });
    if (expiry.length > 1) cols.push({ key: "at_expiry", label: "At expiry", fmt: (v, r) => (r.a ? r.a.at_expiry || "" : "") });
    if (sources.length > 1) cols.push({ key: "source", label: "Source", fmt: (v, r) => (r.m ? sourceLabel(r.m.source) : "") });
    box.appendChild(el("h4", {}, "Suite to profile"));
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
      box.appendChild(el("h4", {}, "Property"));
      box.appendChild(valueList(propCells, "Property leasing assumptions"));
    }
    const leased = sortProfiles(profiles.filter((p) => p.scope !== "property"), assigns);
    const { same, cols, cellsOf } = splitRows(leased, idx);
    if (same.length) {
      box.appendChild(el("h4", {}, "Same for all profiles"));
      const who = leased.length === 1 ? "The one leased profile states" : `All ${leased.length} leased profiles state`;
      box.appendChild(el("p", { class: "muted" }, `${who} these the same way. Hover for each profile's page and quote.`));
      box.appendChild(valueList(same, "Same for all profiles"));
    }
    if (cols.length && leased.length > 1) {
      box.appendChild(el("h4", {}, "By profile"));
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
  function renderMlaContent(box, d, tenants) {
    if ((d.appraisal_mla_profiles || []).length) { mlaV2(box, d, tenants); return; }
    const entries = d.appraisal_mla || [];
    if (!entries.length) {
      box.appendChild(el("p", { class: "muted" }, "No appraisal market leasing assumptions recorded for this loan."));
      return;
    }
    if (entries[0].file_name) box.appendChild(el("p", { class: "muted" }, `From ${entries[0].file_name}.`));
    box.appendChild(el("p", { class: "muted" }, "As the appraisal states them (as read), one column per space type. Hover a figure for its page and quote."));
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

  const BASIS = { total_month: "/mo", total_year: "/yr", psf_year: "/SF/yr", psf_month: "/SF/mo" };
  function renderScheduleContent(box, rows) {
    if (!rows.length) {
      box.appendChild(el("p", { class: "muted" }, "The latest rent roll did not print future rent or recovery steps."));
      return;
    }
    if (rows[0].file_name) box.appendChild(el("p", { class: "muted" }, `From ${rows[0].file_name}.`));
    box.appendChild(el("p", { class: "muted" }, "As the rent roll prints them (as read; a charge printed for several suites split by area). Ambiguous entries are not used. Hover a row for its page and quote."));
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

  // ------------------------------------------------------------ Tenancy & Rollover Hub (Phase 2)
  function mtmBadge(v) {
    if (v === null || v === undefined) return "";
    const txt = signed(v);
    const cls = v > 0.10 ? "down mover" : v < -0.05 ? "up" : null;
    return cls ? el("span", { class: cls, title: v > 0 ? "Above market (roll-down risk)" : "Below market (mark-to-market upside)" }, txt) : txt;
  }

  function poolTenantsClient(rows, asOf, totalNra, totalRent) {
    const groups = new Map();
    rows.forEach((t, idx) => {
      if (t.status !== "occupied") return;
      const key = (t.tenant_name || "").trim().toLowerCase().replace(/\s+/g, " ") || `__suite_${t.suite_id || idx}`;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(t);
    });
    const out = [];
    for (const ts of groups.values()) {
      const name = (ts.find((x) => x.tenant_name) || {}).tenant_name || "(unnamed)";
      const suites = [...new Set(ts.map((x) => x.suite_id).filter(Boolean))].sort();
      const area = ts.reduce((a, x) => a + (x.area_sf || 0), 0);
      const rent = ts.reduce((a, x) => a + (x.rent_annual || 0), 0);
      const exps = ts.map((x) => x.lease_exp).filter(Boolean).sort();
      const rentPsf = area > 0 && rent > 0 ? rent / area : (ts.length === 1 ? ts[0].rent_psf_year : null);
      const mktRows = ts.filter((x) => (x.market_rent_psf_year || 0) > 0);
      let mktPsf = null;
      if (mktRows.length) {
        const w = mktRows.reduce((a, x) => a + (x.area_sf || 0), 0);
        mktPsf = w > 0
          ? mktRows.reduce((a, x) => a + x.market_rent_psf_year * (x.area_sf || 0), 0) / w
          : mktRows.reduce((a, x) => a + x.market_rent_psf_year, 0) / mktRows.length;
      }
      const mtm = rentPsf !== null && mktPsf ? (rentPsf - mktPsf) / mktPsf : null;
      const exp = exps[0] || null;
      const remYrs = exp ? Math.max(0, yearsBetween(asOf, exp) ?? 0) : null;
      const recov = [...new Set(ts.map((x) => [x.recovery_type, x.recovery_structure].filter(Boolean).join(" / ")).filter(Boolean))].join("; ");
      out.push({
        tenant_name: name, suite_id: suites.join(", "), suite_count: ts.length, status: "occupied",
        area_sf: area || null, nra_share: totalNra > 0 && area > 0 ? area / totalNra : null,
        rent_annual: rent || null, rent_share: totalRent > 0 && rent > 0 ? rent / totalRent : null,
        rent_psf_year: rentPsf, market_rent_psf_year: mktPsf, mtm_spread: mtm,
        lease_exp: exp, rem_years: remYrs, recovery: recov,
      });
    }
    return out;
  }

  async function tenancy() {
    const box = document.getElementById("tab-tenancy");
    box.appendChild(el("p", { class: "muted" }, "Loading tenancy and rollover data…"));
    const ovLoad = mlaFull().catch(() => null);
    let d;
    try { d = await api(`${base}/rent-rolls`); } catch (e) { clear(box); showError(box, e); return; }
    const ov = await ovLoad;
    const mlaAll = (ov && ov.appraisal_mla) || [];
    const maturity = ov && ov.loan_summary ? ov.loan_summary.maturity : null;
    clear(box);

    if (!d.rolls.length) {
      box.appendChild(el("h2", {}, "Tenancy & rollover"));
      box.appendChild(el("p", { class: "muted" }, "Not available: no rent roll data recorded for this loan yet."));
      if (ov && ((ov.appraisal_mla_profiles || []).length || (ov.appraisal_mla || []).length)) {
        const det = el("details", { class: "block", id: "sec-mla" }, el("summary", {}, "Appraisal market leasing assumptions (MLA)"));
        renderMlaContent(det, ov, []);
        box.appendChild(det);
      }
      if (pendingAnchor) { openSection(pendingAnchor); pendingAnchor = null; }
      return;
    }

    const latest = d.rolls[0], st = latest.stats || {}, sn = latest.snapshot, roll = latest.rollover;
    const units = Boolean(sn.unit_count);
    let activeComparison = d.comparison || null;

    box.appendChild(el("h2", {}, "Tenancy & rollover"));

    // --- KPI Strip
    const prevRoll = d.rolls.length > 1 ? d.rolls[1] : null;
    const occDelta = prevRoll && sn.occupancy !== null && prevRoll.snapshot.occupancy !== null
      ? signedPts(sn.occupancy - prevRoll.snapshot.occupancy) + ` vs ${prevRoll.snapshot.as_of_date}` : null;
    const mtmSub = st.wtd_market_psf ? `Mkt ${usd2(st.wtd_market_psf)}/SF` : null;
    const waltSub = [
      st.expired_count ? `${st.expired_count} expired` : null,
      st.mtm_or_undated ? `${st.mtm_or_undated} MTM` : null,
    ].filter(Boolean).join(" · ") || null;

    box.appendChild(el("div", { class: "cards" },
      card(pct(sn.occupancy), `occupancy (${sn.as_of_date})`, occDelta),
      card(money(sn.inplace_rent_annual), "in-place rent / yr",
        st.tenants ? `${st.tenants} tenants · ${st.occupied_suites}/${st.suites} suites` : null),
      card(units ? money(sn.rent_unit_month) : usd2(sn.rent_psf_year),
        units ? "rent / occupied unit / mo" : "rent / occupied SF / yr", mtmSub),
      st.walt_years !== undefined && st.walt_years !== null
        ? card(`${st.walt_years.toFixed(1)} yrs`, "WALT (rent-weighted)", waltSub) : null,
      st.mtm_spread !== undefined && st.mtm_spread !== null
        ? card(signed(st.mtm_spread), "mark-to-market vs mkt",
            st.mtm_spread > 0.05 ? "above market (roll-down risk)" : st.mtm_spread < -0.05 ? "below market (upside)" : "near market",
            st.mtm_spread > 0.10 ? "span-down" : st.mtm_spread < -0.05 ? "span-up" : null) : null,
      st.top_tenant_share !== undefined && st.top_tenant_share !== null
        ? card(pct(st.top_tenant_share), "largest tenant (pooled)",
            st.top5_share ? `Top 5: ${pct(st.top5_share)}` : null) : null,
      roll && roll.total_rent
        ? card(pct(roll.share_12m), "rollover 12m (rent)",
            roll.share_24m !== null && roll.share_24m !== undefined ? `24m: ${pct(roll.share_24m)}` : null) : null,
    ));

    // --- Section 1: Lease Rollover & Expiration Wall
    let rerenderRolloverWall = () => {};
    if (roll && (roll.by_year || []).length) {
      let wallMode = "rent_share";
      let wallCompare = Boolean(activeComparison);
      let openYear = null;

      const wallControls = el("div", { class: "pill-bar" });
      const modeBtns = [
        ["rent_share", "% of Rent"],
        ...(roll.total_sf ? [["sf_share", "% of SF"]] : []),
        ["rent", "Annual $"],
      ].map(([m, lbl]) => {
        const b = el("button", { type: "button", class: "pill", "aria-pressed": String(m === wallMode) }, lbl);
        b.addEventListener("click", () => {
          wallMode = m;
          modeBtns.forEach(([mm, bb]) => bb.setAttribute("aria-pressed", String(mm === wallMode)));
          rerenderRolloverWall();
        });
        wallControls.appendChild(b);
        return [m, b];
      });

      const cmpChk = el("input", { type: "checkbox", checked: wallCompare || null });
      const cmpWrap = el("label", { class: "check-inline" }, cmpChk, "Compare with prior roll");
      cmpChk.addEventListener("change", () => { wallCompare = cmpChk.checked; rerenderRolloverWall(); });
      if (d.rolls.filter((r) => r.tenants.length).length >= 2) wallControls.appendChild(cmpWrap);

      box.appendChild(el("div", { class: "section-bar" }, el("h3", {}, "Lease expiration wall & rollover schedule"), wallControls));

      const wallMount = el("div", {});
      box.appendChild(wallMount);

      rerenderRolloverWall = () => {
        clear(wallMount);
        // Only apply the user's period-pair comparison to the latest rollover wall when its target roll IS the latest roll.
        const wallCmp = (activeComparison && activeComparison.to === sn.as_of_date) ? activeComparison : d.comparison;
        const shift = wallCmp ? wallCmp.rollover_shift : null;
        const priorLabel = wallCmp ? `Prior roll (${wallCmp.from})` : "Prior roll";
        const sfTitle = (roll.vacant_sf || 0) > 0 ? "% of NRA" : "% of leased SF";
        const modeTitle = wallMode === "sf_share" ? sfTitle : wallMode === "rent" ? "Annual $" : "% of Rent";

        wallMount.appendChild(rolloverWallChart(`Lease expiration wall (${modeTitle})`, roll, {
          mode: wallMode, shift, compare: wallCompare && Boolean(shift), priorLabel, maturity,
        }));

        // Maturity & holdover callout strip
        const notes = [];
        if (maturity && roll.total_rent) {
          const matIso = String(maturity).slice(0, 10);
          const beforeMat = (latest.tenants || [])
            .filter((t) => t.status === "occupied" && (t.rent_annual || 0) > 0 && t.lease_exp && t.lease_exp.slice(0, 10) <= matIso)
            .reduce((a, t) => a + t.rent_annual, 0);
          notes.push(`Maturity rollover: ${pct(beforeMat / roll.total_rent)} of in-place rent expires on or before loan maturity (${matIso}).`);
        }
        if ((roll.expired_rent || 0) > 0) {
          notes.push(`Holdover / already expired: ${money(roll.expired_rent)}/yr (${pct(roll.expired_share)} of rent).`);
        }
        if ((roll.mtm_rent || 0) > 0) {
          notes.push(`MTM / no expiry date: ${money(roll.mtm_rent)}/yr (${pct(roll.mtm_share)} of rent).`);
        }
        if (notes.length) wallMount.appendChild(el("p", { class: "callout-info" }, notes.join(" ")));

        // Rollover breakdown table with cumulative %, shift vs prior (including cleared prior years), MTM by year, and tenant drill-down
        const shiftBy = new Map((shift || []).map((s) => [s.year, s]));
        const hasSf = Boolean(roll.total_sf);
        const hasMtm = roll.by_year.some((r) => r.mtm_spread !== null && r.mtm_spread !== undefined);
        const baseMap = new Map(roll.by_year.map((r) => [r.year, r]));
        if (wallCompare && shift) {
          for (const sh of shift) {
            if ((sh.prior_share || 0) > 0 && !baseMap.has(sh.year)) {
              baseMap.set(sh.year, {
                year: sh.year, rent: 0, share: 0, sf: 0, sf_share: 0,
                in_place_psf: null, market_psf: null, mtm_spread: null,
                bucket: sh.year === "no date" ? "mtm" : "future", has_expired: false,
                tenant_count: 0, tenants: [],
              });
            }
          }
        }
        let cumRent = 0;
        const yearRows = [...baseMap.values()].sort((a, b) => {
          const rank = (r) => (r.year === "no date" ? 0 : r.bucket === "expired" ? 1 : 2);
          if (rank(a) !== rank(b)) return rank(a) - rank(b);
          return String(a.year).localeCompare(String(b.year));
        }).map((r) => {
          cumRent += r.share || 0;
          const sh = shiftBy.get(r.year);
          return { ...r, cum_share: cumRent, delta_share: sh ? sh.delta_share : null };
        });

        const drillBox = el("div", {});
        const showDrill = (yrRow) => {
          clear(drillBox);
          if (!yrRow || openYear !== yrRow.year) return;
          drillBox.appendChild(el("div", { class: "sub-panel" },
            el("div", { class: "section-bar" },
              el("h4", {}, `Leases in ${yrRow.year === "no date" ? "MTM / no date" : yrRow.year} (${yrRow.tenant_count} tenant(s))`),
              el("button", { type: "button", class: "link", onclick: () => { openYear = null; rerenderRolloverWall(); } }, "Close")),
            table([
              { key: "tenant_name", label: "Tenant", cls: "mid" },
              { key: "suite_id", label: "Suite(s)" },
              { key: "area_sf", label: "SF", num: true, fmt: sfFmt },
              { key: "rent_annual", label: "Rent / yr", num: true, fmt: (v) => money(v) },
              { key: "share", label: "% Rent", num: true, fmt: (v) => pct(v) },
              { key: "rent_psf_year", label: "$/SF", num: true, fmt: usd2 },
              { key: "market_rent_psf_year", label: "Mkt $/SF", num: true, fmt: usd2 },
              { key: "mtm_spread", label: "MTM %", num: true, fmt: mtmBadge },
              { key: "lease_exp", label: "Expires", cls: "nowrap" },
            ], yrRow.tenants || [], { kind: "summary", label: `Tenants expiring in ${yrRow.year}` })));
        };

        wallMount.appendChild(table([
          { key: "year", label: "Expires", cls: "nowrap", fmt: (v, r) => (v === "no date" ? "MTM / no date" : r.bucket === "expired" ? `${v} (expired)` : r.has_expired ? `${v} (incl. expired)` : v) },
          { key: "rent", label: "Rent / yr", num: true, fmt: (v) => money(v) },
          { key: "share", label: "% Rent", num: true, fmt: (v) => pct(v) },
          ...(wallCompare && shift && wallCmp ? [{ key: "delta_share", label: `Δ vs ${wallCmp.from}`, num: true,
            fmt: (v) => {
              if (v === null || v === undefined || Math.abs(v) < 0.0005) return "0.0 pts";
              const cls = v > 0.03 ? "down" : v < -0.03 ? "up" : null;
              return cls ? el("span", { class: cls }, signedPts(v)) : signedPts(v);
            } }] : []),
          { key: "cum_share", label: "Cumul. %", num: true, fmt: (v) => pct(v) },
          ...(hasSf ? [
            { key: "sf", label: "SF", num: true, fmt: sfFmt },
            { key: "sf_share", label: "% SF", num: true, fmt: (v) => pct(v) },
          ] : []),
          { key: "in_place_psf", label: "Exp $/SF", num: true, fmt: usd2 },
          ...(hasMtm ? [
            { key: "market_psf", label: "Mkt $/SF", num: true, fmt: usd2 },
            { key: "mtm_spread", label: "MTM %", num: true, fmt: mtmBadge },
          ] : []),
          { key: "tenant_count", label: "Tenants", cls: "nowrap", fmt: (v, r) => (r.tenants && r.tenants.length
            ? el("button", { type: "button", class: "link", onclick: () => { openYear = openYear === r.year ? null : r.year; rerenderRolloverWall(); } },
                `${v} tenant${v === 1 ? "" : "s"} ${openYear === r.year ? "▾" : "▸"}`)
            : String(v || 0)) },
        ], yearRows, { kind: "wide", label: "Lease rollover breakdown by year" }));
        wallMount.appendChild(drillBox);
        if (openYear) showDrill(yearRows.find((r) => r.year === openYear));
      };
      rerenderRolloverWall();
    }

    // --- Section 2: Tenancy Metrics Over Time (4 charts, including fixed WALT trend!)
    box.appendChild(el("h3", {}, "Tenancy metrics over time"));
    const asc = d.rolls.slice().reverse();
    const grid = el("div", { class: "chart-grid" });
    const appOccRef = ov && ov.appraisal && ov.appraisal.occupancy !== null && ov.appraisal.occupancy !== undefined
      ? { value: ov.appraisal.occupancy, label: `Appraisal ${pct(ov.appraisal.occupancy)}` } : null;
    grid.appendChild(lineChart("Occupancy over time", [
      { name: "Occupancy", cls: "s1", points: asc.map((r) => ({ x: r.snapshot.as_of_date, y: r.snapshot.occupancy })) },
    ], pctShort, { yMax: 1, refLine: appOccRef }));

    const hasMarketSeries = !units && asc.some((r) => r.stats && r.stats.wtd_market_psf);
    const rentSeries = [{ name: "In-place rent", cls: "s2",
      points: asc.map((r) => ({ x: r.snapshot.as_of_date, y: units ? r.snapshot.rent_unit_month
        : (hasMarketSeries && r.stats && r.stats.wtd_inplace_psf_matched != null ? r.stats.wtd_inplace_psf_matched : r.snapshot.rent_psf_year) })) }];
    if (hasMarketSeries) {
      rentSeries.push({ name: "Market rent", cls: "s3",
        points: asc.map((r) => ({ x: r.snapshot.as_of_date, y: r.stats && r.stats.wtd_market_psf })) });
    }
    grid.appendChild(lineChart(units ? "In-place rent / occupied unit / month" : (hasMarketSeries ? "In-place vs. market rent ($/SF/yr)" : "In-place rent ($/SF/yr)"),
      rentSeries, (v) => "$" + v.toFixed(units ? 0 : 2)));

    if (asc.some((r) => r.stats && r.stats.walt_years !== null && r.stats.walt_years !== undefined)) {
      const remLoanYrs = maturity && sn.as_of_date ? Math.max(0, yearsBetween(sn.as_of_date, maturity) ?? 0) : null;
      const matRef = remLoanYrs !== null && remLoanYrs > 0
        ? { value: remLoanYrs, label: `Loan term left (${remLoanYrs.toFixed(1)} yrs)` } : null;
      grid.appendChild(lineChart("WALT over time (rent-weighted years)", [
        { name: "WALT (yrs)", cls: "s1", points: asc.map((r) => ({ x: r.snapshot.as_of_date, y: r.stats && r.stats.walt_years })) },
      ], (v) => v.toFixed(1) + "y", { yMin: 0, refLine: matRef }));
    }

    if (asc.some((r) => r.stats && r.stats.top_tenant_share !== null && r.stats.top_tenant_share !== undefined)) {
      grid.appendChild(lineChart("Tenant concentration over time (pooled)", [
        { name: "Top tenant share", cls: "s3", points: asc.map((r) => ({ x: r.snapshot.as_of_date, y: r.stats && r.stats.top_tenant_share })) },
        { name: "Top 5 share", cls: "s4", points: asc.map((r) => ({ x: r.snapshot.as_of_date, y: r.stats && r.stats.top5_share })) },
      ], pctShort, { yMin: 0, yMax: 1 }));
    }
    box.appendChild(grid);

    // --- Section 3: Tenancy Changes Between Rent Rolls (Interactive Period-Pair Selector)
    const rollsWithTenants = d.rolls.filter((r) => r.tenants && r.tenants.length);
    if (rollsWithTenants.length >= 2) {
      const diffSec = el("section", {});
      box.appendChild(diffSec);
      const datesDesc = rollsWithTenants.map((r) => r.snapshot.as_of_date);
      const fromSel = el("select", { id: "rr-from" }, ...datesDesc.map((dt) => el("option", { value: dt }, dt)));
      const toSel = el("select", { id: "rr-to" }, ...datesDesc.map((dt) => el("option", { value: dt }, dt)));
      if (activeComparison) {
        fromSel.value = activeComparison.from;
        toSel.value = activeComparison.to;
      } else {
        fromSel.value = datesDesc[1];
        toSel.value = datesDesc[0];
      }

      const diffBody = el("div", {});
      function renderDiff(c) {
        clear(diffBody);
        if (!c) { diffBody.appendChild(el("p", { class: "muted" }, "Choose two different rent roll dates to compare.")); return; }
        const sm = c.summary || {};
        const netAbsCls = (sm.net_absorption_sf || 0) > 0 ? "span-up" : (sm.net_absorption_sf || 0) < 0 ? "span-down" : null;
        const netRentCls = (sm.net_rent_delta || 0) > 0 ? "span-up" : (sm.net_rent_delta || 0) < 0 ? "span-down" : null;
        diffBody.appendChild(el("div", { class: "cards" },
          card(signedSf(sm.net_absorption_sf || 0), "net absorption",
            `+${sfFmt(sm.new_sf + sm.expansion_sf)} / -${sfFmt(sm.departed_sf + sm.contraction_sf)} SF`, netAbsCls),
          card(signedMoney(sm.net_rent_delta || 0), "net rent change / yr",
            `New ${money(sm.new_rent)} · Left -${money(sm.departed_rent)}`, netRentCls),
          card(sm.retention_rate_rent !== null && sm.retention_rate_rent !== undefined ? pct(sm.retention_rate_rent) : "n/a",
            "scheduled expiry retention",
            sm.expiring_in_window_rent > 0 ? `${money(sm.renewed_in_window_rent)} of ${money(sm.expiring_in_window_rent)} retained` : "No scheduled expiries in window"),
          card(`${c.new.length} / ${c.departed.length}`, "new / departed tenants",
            `${(c.area_changed || []).length} exp/con · ${c.extended.length} extended`),
        ));

        if ((c.possible_renames || []).length) {
          const items = c.possible_renames.map((p) => `Suite ${p.suite_id}: "${p.from_tenant}" → "${p.to_tenant}"`).join("; ");
          diffBody.appendChild(el("div", { class: "msg warn" },
            `Possible tenant rename on the same suite (verify before treating as turnover): ${items}.`));
        }

        const who = [
          { key: "tenant_name", label: "Tenant", cls: "mid" },
          { key: "suite_id", label: "Suite(s)" },
          { key: "area_sf", label: "SF", num: true, fmt: sfFmt },
          { key: "rent_annual", label: "Rent / yr", num: true, fmt: (v) => money(v) },
          { key: "rent_psf_year", label: "$/SF", num: true, fmt: usd2 },
          { key: "lease_exp", label: "Lease ends", cls: "nowrap" },
        ];
        diffBody.appendChild(el("div", { class: "chart-grid" },
          el("div", {}, el("h4", {}, `New tenants (${c.new.length})`), table(who, c.new, { kind: "summary", empty: "None." })),
          el("div", {}, el("h4", {}, `Departed tenants (${c.departed.length})`), table(who, c.departed, { kind: "summary", empty: "None." }))));

        if ((c.area_changed || []).length || (c.shortened || []).length) {
          const panels = [];
          if ((c.area_changed || []).length) {
            panels.push(el("div", {}, el("h4", {}, `Expansions & contractions (${c.area_changed.length})`), table([
              { key: "tenant_name", label: "Tenant", cls: "mid" },
              { key: "kind", label: "Move", fmt: (v) => el("span", { class: v === "expansion" ? "badge st-OK" : "badge sev-fail" }, v) },
              { key: "from_sf", label: "Was SF", num: true, fmt: sfFmt },
              { key: "to_sf", label: "Now SF", num: true, fmt: sfFmt },
              { key: "delta_sf", label: "Δ SF", num: true, fmt: (v) => el("span", { class: v > 0 ? "up" : "down" }, signedSf(v)) },
              { key: "rent_delta", label: "Δ Rent", num: true, fmt: (v) => signedMoney(v) },
            ], c.area_changed, { kind: "summary", empty: "None." })));
          }
          if ((c.shortened || []).length) {
            panels.push(el("div", {}, el("h4", {}, `Early terminations / shortened (${c.shortened.length})`), table([
              { key: "tenant_name", label: "Tenant", cls: "mid" },
              { key: "suite_id", label: "Suite(s)" },
              { key: "from", label: "Was ending", cls: "nowrap" },
              { key: "to", label: "Now ends", cls: "nowrap" },
            ], c.shortened, { kind: "summary", empty: "None." })));
          }
          diffBody.appendChild(el("div", { class: "chart-grid" }, panels));
        }

        diffBody.appendChild(el("div", { class: "chart-grid" },
          el("div", {}, el("h4", {}, `Rent changed (${c.rent_changed.length})`), table([
            { key: "tenant_name", label: "Tenant", cls: "mid" },
            { key: "from", label: "Was", num: true, fmt: (v) => money(v) },
            { key: "to", label: "Now", num: true, fmt: (v) => money(v) },
            { key: "delta", label: "Δ $", num: true, fmt: (v) => signedMoney(v) },
            { key: "change", label: "Δ %", num: true, fmt: (v) => signed(v) },
          ], c.rent_changed, { kind: "summary", empty: "None." })),
          el("div", {}, el("h4", {}, `Leases extended (${c.extended.length})`), table([
            { key: "tenant_name", label: "Tenant", cls: "mid" },
            { key: "from", label: "Was ending", cls: "nowrap" },
            { key: "to", label: "Now ends", cls: "nowrap" },
            { key: "rent_spread", label: "Rent chg", num: true, fmt: (v) => signed(v) },
          ], c.extended, { kind: "summary", empty: "None." }))));
      }

      let pairSeq = 0;  // guard against slower earlier period-pair responses overwriting newer picks
      async function loadPair(aDate, bDate) {
        const seq = ++pairSeq;
        if (!aDate || !bDate || aDate === bDate) {
          activeComparison = null;
          renderDiff(null);
          rerenderRolloverWall();
          return;
        }
        clear(diffBody).appendChild(el("p", { class: "muted" }, `Comparing ${aDate} to ${bDate}…`));
        try {
          const res = await api(`${base}/rent-rolls?from_date=${encodeURIComponent(aDate)}&to_date=${encodeURIComponent(bDate)}`);
          if (seq !== pairSeq) return;
          activeComparison = res.comparison;
          if (activeComparison) {
            fromSel.value = activeComparison.from;
            toSel.value = activeComparison.to;
          }
          renderDiff(activeComparison);
          rerenderRolloverWall();
        } catch (e) { if (seq === pairSeq) showError(diffBody, e); }
      }

      fromSel.addEventListener("change", () => loadPair(fromSel.value, toSel.value));
      toSel.addEventListener("change", () => loadPair(fromSel.value, toSel.value));

      const presets = el("div", { class: "pill-bar" },
        el("button", { type: "button", class: "pill", onclick: () => {
          const def = d.comparison;
          if (def) loadPair(def.from, def.to);
        } }, "YoY / default"),
        el("button", { type: "button", class: "pill", onclick: () => loadPair(datesDesc[1], datesDesc[0]) }, "Prior roll"),
        el("button", { type: "button", class: "pill", onclick: () => loadPair(datesDesc[datesDesc.length - 1], datesDesc[0]) }, "Earliest → Latest"),
      );

      diffSec.appendChild(el("div", { class: "section-bar" }, el("h3", {}, "Tenancy changes between rent rolls"), presets));
      diffSec.appendChild(el("div", { class: "controls" },
        el("label", {}, "From roll", fromSel),
        el("label", {}, "To roll", toSel)));
      diffSec.appendChild(diffBody);
      renderDiff(activeComparison);
    } else if (d.rolls.length < 2) {
      box.appendChild(el("p", { class: "muted" }, "One rent roll on file: tenancy changes and rollover shifts appear once a second rent roll is uploaded."));
    }

    // --- Section 4: Interactive Current Rent Roll Explorer
    if (latest.tenants && latest.tenants.length) {
      const totalNra = sn.nra_sf || sn.total_sf || ((st.occupied_sf || 0) + (st.vacant_sf || 0)) || 0;
      const totalRent = st.rent_total || sn.inplace_rent_annual || 0;
      const asOfIso = sn.as_of_date || "";
      const h24Iso = roll ? roll.horizon_24m : "";

      const suiteRows = latest.tenants.map((t) => {
        const ip = t.rent_psf_year || (t.rent_annual && t.area_sf ? t.rent_annual / t.area_sf : null);
        const mk = t.market_rent_psf_year || null;
        const mtm = ip !== null && mk && mk > 0 ? (ip - mk) / mk : null;
        const rem = t.lease_exp ? Math.max(0, yearsBetween(asOfIso, t.lease_exp) ?? 0) : null;
        const recov = [t.recovery_type, t.recovery_structure].filter(Boolean).join(" / ");
        return {
          ...t,
          nra_share: totalNra > 0 && t.area_sf ? t.area_sf / totalNra : null,
          rent_share: totalRent > 0 && t.rent_annual ? t.rent_annual / totalRent : null,
          rent_psf_year: ip, mtm_spread: mtm, rem_years: rem, recovery: recov,
        };
      });
      const tenantRows = poolTenantsClient(latest.tenants, asOfIso, totalNra, totalRent);

      let viewMode = "tenant"; // "tenant" | "suite"
      let quickFilter = "all";
      let query = "";
      let sortCol = "rent_annual";
      let sortDesc = true;

      let filterBtns = [];
      const viewBtns = [["tenant", "By tenant (pooled)"], ["suite", "By suite"]].map(([vm, lbl]) => {
        const b = el("button", { type: "button", class: "pill", "aria-pressed": String(vm === viewMode) }, lbl);
        b.addEventListener("click", () => {
          viewMode = vm;
          if (vm === "tenant" && quickFilter === "vacant") {
            quickFilter = "all";
            filterBtns.forEach(([k, bb]) => bb.setAttribute("aria-pressed", String(k === quickFilter)));
          }
          viewBtns.forEach(([m, bb]) => bb.setAttribute("aria-pressed", String(m === viewMode)));
          renderExplorer();
        });
        return [vm, b];
      });

      const filterDefs = [
        ["all", "All"], ["occupied", "Occupied"], ["vacant", "Vacant"],
        ["exp24", "Expiring ≤ 24m"], ["mtm", "MTM / Expired"], ["overmkt", "Above market (>10%)"],
      ];
      filterBtns = filterDefs.map(([fk, lbl]) => {
        const b = el("button", { type: "button", class: "pill", "aria-pressed": String(fk === quickFilter) }, lbl);
        b.addEventListener("click", () => {
          quickFilter = fk;
          if (fk === "vacant" && viewMode === "tenant") {
            viewMode = "suite";
            viewBtns.forEach(([m, bb]) => bb.setAttribute("aria-pressed", String(m === viewMode)));
          }
          filterBtns.forEach(([k, bb]) => bb.setAttribute("aria-pressed", String(k === quickFilter)));
          renderExplorer();
        });
        return [fk, b];
      });

      const searchIn = el("input", { type: "search", placeholder: "Search tenant or suite…", "aria-label": "Search tenant or suite" });
      searchIn.addEventListener("input", () => { query = searchIn.value.trim().toLowerCase(); renderExplorer(); });

      const countNote = el("p", { class: "muted" });
      const tableMount = el("div", {});

      function matchesFilter(r) {
        if (query) {
          const hay = `${r.tenant_name || ""} ${r.suite_id || ""} ${r.space_type || ""}`.toLowerCase();
          if (!hay.includes(query)) return false;
        }
        if (quickFilter === "occupied") return r.status === "occupied";
        if (quickFilter === "vacant") return r.status !== "occupied";
        if (quickFilter === "exp24") return r.status === "occupied" && r.lease_exp && h24Iso && r.lease_exp <= h24Iso;
        if (quickFilter === "mtm") return r.status === "occupied" && (!r.lease_exp || (asOfIso && r.lease_exp.slice(0, 10) < asOfIso.slice(0, 10)));
        if (quickFilter === "overmkt") return r.mtm_spread !== null && r.mtm_spread !== undefined && r.mtm_spread > 0.10;
        return true;
      }

      function renderExplorer() {
        const src = viewMode === "tenant" ? tenantRows : suiteRows;
        const filtered = src.filter(matchesFilter).sort((a, b) => {
          const va = a[sortCol], vb = b[sortCol];
          const na = va === null || va === undefined || va === "";
          const nb = vb === null || vb === undefined || vb === "";
          if (na !== nb) return na ? 1 : -1;
          let cmp = typeof va === "number" && typeof vb === "number"
            ? va - vb : String(va).localeCompare(String(vb), undefined, { numeric: true, sensitivity: "base" });
          return sortDesc ? -cmp : cmp;
        });
        const fSf = filtered.reduce((acc, r) => acc + (r.area_sf || 0), 0);
        const fRent = filtered.reduce((acc, r) => acc + (r.rent_annual || 0), 0);
        countNote.textContent = `Showing ${filtered.length} of ${src.length} ${viewMode === "tenant" ? "tenants" : "suites"} · ${sfFmt(fSf)} SF · ${money(fRent)}/yr (${sn.as_of_date})`;

        const onSort = (key) => {
          if (sortCol === key) sortDesc = !sortDesc;
          else { sortCol = key; sortDesc = ["area_sf", "rent_annual", "rent_share", "rent_psf_year", "mtm_spread"].includes(key); }
          renderExplorer();
        };

        const cols = viewMode === "tenant" ? [
          { key: "tenant_name", label: "Tenant", cls: "label", sortable: true },
          { key: "suite_id", label: "Suite(s)", sortable: true },
          { key: "area_sf", label: "SF", num: true, sortable: true, fmt: sfFmt },
          { key: "nra_share", label: "% NRA", num: true, sortable: true, fmt: (v) => pct(v) },
          { key: "rent_annual", label: "Rent / yr", num: true, sortable: true, fmt: (v) => money(v) },
          { key: "rent_share", label: "% Rent", num: true, sortable: true, fmt: (v) => pct(v) },
          { key: "rent_psf_year", label: "$/SF", num: true, sortable: true, fmt: usd2 },
          { key: "market_rent_psf_year", label: "Mkt $/SF", num: true, sortable: true, fmt: usd2 },
          { key: "mtm_spread", label: "MTM %", num: true, sortable: true, fmt: mtmBadge },
          { key: "lease_exp", label: "Earliest exp", cls: "nowrap", sortable: true },
          { key: "rem_years", label: "Rem. yrs", num: true, sortable: true, fmt: (v) => (v === null || v === undefined ? "" : v.toFixed(1)) },
          { key: "recovery", label: "Recoveries" },
        ] : [
          { key: "suite_id", label: "Suite", cls: "label", sortable: true },
          { key: "tenant_name", label: "Tenant", cls: "mid", sortable: true, fmt: (v, t) => {
            const tip = mlaSuiteTip(ov, t.suite_id) || mlaTooltip(mlaAll, t.space_type);
            return tip ? el("span", { class: "has-tip", title: tip }, text(v)) : text(v);
          } },
          { key: "status", label: "Status", sortable: true },
          { key: "space_type", label: "Space", sortable: true },
          { key: "area_sf", label: "SF", num: true, sortable: true, fmt: sfFmt },
          { key: "nra_share", label: "% NRA", num: true, sortable: true, fmt: (v) => pct(v) },
          { key: "rent_annual", label: "Rent / yr", num: true, sortable: true, fmt: (v) => money(v) },
          { key: "rent_share", label: "% Rent", num: true, sortable: true, fmt: (v) => pct(v) },
          { key: "rent_psf_year", label: "$/SF", num: true, sortable: true, fmt: usd2 },
          { key: "market_rent_psf_year", label: "Mkt $/SF", num: true, sortable: true, fmt: usd2 },
          { key: "mtm_spread", label: "MTM %", num: true, sortable: true, fmt: mtmBadge },
          { key: "lease_start", label: "Start", cls: "nowrap", sortable: true },
          { key: "lease_exp", label: "Ends", cls: "nowrap", sortable: true },
          { key: "rem_years", label: "Rem. yrs", num: true, sortable: true, fmt: (v) => (v === null || v === undefined ? "" : v.toFixed(1)) },
          { key: "recovery", label: "Recoveries" },
        ];

        clear(tableMount).appendChild(table(cols, filtered, {
          kind: "grid", label: "Current rent roll (scrolls sideways)",
          empty: "No suites or tenants match this filter.",
          sort: sortCol, desc: sortDesc, onSort,
        }));
      }

      box.appendChild(el("div", { class: "section-bar" },
        el("h3", {}, `Current rent roll (${sn.as_of_date})`),
        el("div", { class: "pill-bar" }, viewBtns.map(([, b]) => b))));
      box.appendChild(el("div", { class: "explorer-bar" },
        searchIn,
        el("div", { class: "pill-bar" }, filterBtns.map(([, b]) => b))));
      box.appendChild(countNote);
      box.appendChild(tableMount);
      renderExplorer();
    }

    // --- Historical Rent Roll Summary & Earlier Rolls
    box.appendChild(el("h3", {}, "Rent roll history"));
    box.appendChild(table([
      { key: "as_of", label: "As of", cls: "nowrap", fmt: (v, r) => r.snapshot.as_of_date },
      { key: "occ", label: "Occupancy", num: true, fmt: (v, r) => pct(r.snapshot.occupancy) },
      { key: "area", label: units ? "Units (occupied)" : "Occupied SF / NRA", num: true, fmt: (v, r) => units
        ? `${r.snapshot.occupied_units ?? ""} / ${r.snapshot.unit_count ?? ""}`
        : `${(r.snapshot.occupied_sf || 0).toLocaleString("en-US")} / ${(r.snapshot.nra_sf || r.snapshot.total_sf || 0).toLocaleString("en-US")}` },
      { key: "rent", label: "In-place rent / yr", num: true, fmt: (v, r) => money(r.snapshot.inplace_rent_annual) },
      { key: "psf", label: units ? "$/unit/mo" : "$/SF/yr", num: true, fmt: (v, r) => units ? money(r.snapshot.rent_unit_month) : usd2(r.snapshot.rent_psf_year) },
      { key: "tenants", label: "Tenants", num: true, fmt: (v, r) => r.stats ? String(r.stats.tenants) : "" },
      { key: "walt", label: "WALT", num: true, fmt: (v, r) => r.stats && r.stats.walt_years !== null ? r.stats.walt_years.toFixed(1) + " yrs" : "" },
      { key: "mtm", label: "MTM %", num: true, fmt: (v, r) => (r.stats ? mtmBadge(r.stats.mtm_spread) : "") },
      { key: "top", label: "Top tenant", num: true, fmt: (v, r) => r.stats ? pct(r.stats.top_tenant_share) : "" },
      { key: "top5", label: "Top 5", num: true, fmt: (v, r) => r.stats ? pct(r.stats.top5_share) : "" },
      { key: "file", label: "File", cls: "path", fmt: (v, r) => r.snapshot.file_name },
    ], d.rolls, { kind: "wide", label: "Rent roll history" }));

    if (d.rolls.length > 1) {
      for (const r of d.rolls.slice(1)) {
        if (!r.tenants.length) continue;
        box.appendChild(el("details", { class: "block" },
          el("summary", {}, `Prior roll · ${r.snapshot.as_of_date} · ${r.snapshot.file_name || ""} · ${r.tenants.length} suites`),
          table([
            { key: "suite_id", label: "Suite", cls: "label" },
            { key: "tenant_name", label: "Tenant", cls: "mid" },
            { key: "status", label: "Status" },
            { key: "space_type", label: "Space" },
            { key: "area_sf", label: "SF", num: true, fmt: sfFmt },
            { key: "rent_annual", label: "Rent / yr", num: true, fmt: (v) => money(v) },
            { key: "rent_psf_year", label: "$/SF/yr", num: true, fmt: usd2 },
            { key: "lease_start", label: "Start", cls: "nowrap" },
            { key: "lease_exp", label: "Ends", cls: "nowrap" },
            { key: "recovery_type", label: "Recoveries" },
            { key: "market_rent_psf_year", label: "Mkt $/SF", num: true, fmt: usd2 },
          ], r.tenants, { kind: "grid", label: `Tenants as of ${r.snapshot.as_of_date} (scrolls sideways)` })));
      }
    }

    // --- Section 5: Supporting Lease Data (Printed Rent Schedule + Appraisal MLA)
    box.appendChild(el("h3", {}, "Supporting lease terms & appraisal MLA"));
    const schedRows = (ov && ov.rent_schedule) || [];
    const schedDet = el("details", { class: "block", id: "sec-schedule" },
      el("summary", {}, `Printed rent & recovery schedules (${schedRows.length} rows)`));
    renderScheduleContent(schedDet, schedRows);
    box.appendChild(schedDet);

    const mlaCount = ov ? ((ov.appraisal_mla_profiles || []).length || (ov.appraisal_mla || []).length) : 0;
    const mlaDet = el("details", { class: "block", id: "sec-mla" },
      el("summary", {}, `Appraisal market leasing assumptions (${mlaCount ? mlaCount + (ov && (ov.appraisal_mla_profiles || []).length ? " profiles" : " entries") : "none"})`));
    if (ov) renderMlaContent(mlaDet, ov, latest.tenants || []);
    else mlaDet.appendChild(el("p", { class: "muted" }, "Appraisal MLA could not be loaded."));
    box.appendChild(mlaDet);

    if (pendingAnchor) { openSection(pendingAnchor); pendingAnchor = null; }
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
        ["NOI capitalized", money(cap.noi_in_place)],
        ["FF&E / reserves deducted", cap.reserves_deducted ? money(cap.reserves_deducted) : null],
        ["less", cap.cap_deduct ? money(cap.cap_deduct) : null],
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
    if (runs.length < 2) { box.appendChild(el("p", { class: "muted" }, "Run at least two valuations to compare them side by side.")); return box; }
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
    const deltaMoney = (va, vb) => {
      if (va === null || va === undefined || vb === null || vb === undefined) return "";
      const d = va - vb;
      const p = vb ? ` (${signed(d / Math.abs(vb))})` : "";
      return `${signedMoney(d)}${p}`;
    };
    const deltaBps = (va, vb) => {
      if (va === null || va === undefined || vb === null || vb === undefined) return "";
      const bps = Math.round((va - vb) * 10000);
      return `${bps >= 0 ? "+" : ""}${bps} bps`;
    };
    const figs = [
      ["Input version", (r) => (r.input_version_seq ? `v${r.input_version_seq}` : ""), (v) => v, null],
      ["Label", (r) => r.label || "", (v) => v, null],
      ["Reconciled value", (r) => r.value_reconciled, money, deltaMoney],
      ["DCF", (r) => r.value_dcf, money, deltaMoney],
      ["Direct cap", (r) => r.value_cap, money, deltaMoney],
      ["Indexed", (r) => r.value_indexed, money, deltaMoney],
      ["NOI used", (r) => r.noi_t12 ?? r.noi_in_place, money, deltaMoney],
      ["Cap rate", (r) => r.cap_rate, (v) => pct(v, 2), deltaBps],
      ["Discount rate", (r) => r.discount_rate, (v) => pct(v, 2), deltaBps],
      ["Exit cap", (r) => r.exit_cap_rate, (v) => pct(v, 2), deltaBps],
      ["MLA mode", (r) => (r.settings && r.settings.mla_mode) || "", (v) => v, null],
      ["Market rent from appraisal", (r) => (r.settings ? String(r.settings.market_rent_from_appraisal ?? "") : ""), (v) => v, null],
    ];
    const rows = figs.map(([name, get, f, df]) => {
      const va = get(A), vb = get(B);
      return { figure: name, a: opt(f, va), b: opt(f, vb), diff: df ? df(va, vb) : "" };
    });
    return table([
      { key: "figure", label: "Figure", cls: "mid" },
      { key: "a", label: "A (selected)", num: true },
      { key: "b", label: "B (baseline)", num: true },
      { key: "diff", label: "Change (A vs B)", num: true },
    ], rows, { kind: "summary", label: "Two valuations side by side" });
  }

  // ------------------------------------------------------------ valuations
  async function valuations() {
    const box = document.getElementById("tab-valuations");
    box.appendChild(el("p", { class: "muted" }, "Loading valuations…"));
    let d;
    try { d = await api(`${base}/valuations`); } catch (e) { showError(box, e); return; }
    clear(box);
    if (!d.runs.length) {
      box.appendChild(el("p", { class: "muted" }, "No valuation run for this loan yet. ",
        el("a", { href: `/valuate?loan=${encodeURIComponent(loanId)}` }, "Value this loan"), "."));
      return;
    }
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
    versionsPanel(box);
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

  // ------------------------------------------------------------ loan: terms, credit coverage & forecast schedule
  async function loan() {
    const box = document.getElementById("tab-loan");
    box.appendChild(el("p", { class: "muted" }, "Loading the loan terms…"));
    const ovLoad = mlaFull().catch(() => null);
    let d;
    try { d = await api(`${base}/loan`); } catch (e) { clear(box); showError(box, e); return; }
    const ov = await ovLoad;
    clear(box);
    box.appendChild(el("h2", {}, "Loan terms & coverage"));
    if (!d.batches.length) {
      box.appendChild(el("p", { class: "muted" }, "No loan schedule recorded. ",
        el("a", { href: `/valuate?loan=${encodeURIComponent(loanId)}` }, "Enter loan terms on Value a loan"),
        ", then value the loan or run the batch."));
      return;
    }
    const b = d.batches[0];
    const t = b.terms || {};
    const val = (k) => (t[k] && t[k].value !== undefined) ? t[k].value : "";
    const ls = (ov && ov.loan_summary) || {};
    const lv = (ov && ov.latest_valuation) || {};
    const noi = ov && ov.latest ? ov.latest.noi_t12 : null;
    const upb = ls.balance;
    const annDs = ls.annual_debt_service;

    // Credit coverage KPI cards
    const kpis = [];
    if (upb) kpis.push(card(money(upb), "loan balance (UPB)", b.maturity ? `matures ${b.maturity}` : null));
    if (annDs) kpis.push(card(money(annDs), "annual debt service", b.payment ? `${usd2(b.payment)} / mo` : "interest only"));
    if (upb && lv.value_reconciled) kpis.push(card(pct(upb / lv.value_reconciled, 1), "LTV", `vs ${money(lv.value_reconciled)} value`));
    if (noi && annDs) {
      const dscr = noi / annDs;
      kpis.push(card(`${dscr.toFixed(2)}x`, "DSCR (T12 NOI / DS)", null, dscr < 1.15 ? "span-down" : dscr >= 1.35 ? "span-up" : null));
    }
    if (noi && upb) kpis.push(card(pct(noi / upb, 2), "debt yield (NOI / UPB)"));
    if (kpis.length) box.appendChild(el("div", { class: "cards" }, kpis));

    box.appendChild(table([
      { key: "batch", label: "Batch" }, { key: "status", label: "Debt status" },
      { key: "rate", label: "Note rate", num: true }, { key: "payment", label: "Payment", num: true },
      { key: "balloon", label: "Balloon", num: true }, { key: "maturity", label: "Maturity", cls: "nowrap" },
      { key: "reviewed", label: "Reviewed by" },
    ], [{ batch: b.batch, status: b.debt_status, rate: val("note_rate") !== "" ? pct(val("note_rate"), 3) : "",
          payment: b.payment !== null && b.payment !== undefined ? usd2(b.payment)
            : (b.schedule && b.schedule.length ? "interest only" : ""), balloon: money(b.balloon), maturity: b.maturity || "",
          reviewed: b.reviewed_by || "" }], { kind: "summary" }));
    if (!b.schedule.length) {
      box.appendChild(el("p", { class: "muted" }, `No schedule rows: the loan is ${b.debt_status}.`));
      return;
    }
    box.appendChild(el("h3", {}, `Amortization schedule (${b.schedule.length} periods)`));
    box.appendChild(table([
      { key: "k", label: "Period", num: true },
      { key: "due_date", label: "Due", cls: "nowrap", fmt: (v, r) => v || r.due || "" },
      { key: "days", label: "Days", num: true },
      { key: "rate", label: "Rate", num: true, fmt: (v) => (v !== null && v !== undefined ? pct(v, 3) : "") },
      { key: "begin_balance", label: "Begin balance", num: true, fmt: (v, r) => usd2(v ?? r.begin) },
      { key: "interest", label: "Interest", num: true, fmt: usd2 },
      { key: "principal", label: "Principal", num: true, fmt: usd2 },
      { key: "balloon", label: "Balloon", num: true, fmt: usd2 },
      { key: "payment", label: "Payment", num: true, fmt: usd2 },
      { key: "end_balance", label: "End balance", num: true, fmt: (v, r) => usd2(v ?? r.end) },
    ], b.schedule, { kind: "grid", label: "Loan schedule (scrolls sideways)" }));
  }

  for (const t of TABS) {
    const btn = document.getElementById(`t-${t}`);
    if (btn) btn.addEventListener("click", () => show(t));
  }
  show((window.location.hash || "").slice(1));
})();
