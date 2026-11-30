// Value a loan: loan ID and as-of date, upload its documents, then read them and value. No batch to pick: the
// server keeps a single loan's inputs in its own batch. Results render on this screen; warnings and details are
// collapsed. Vanilla JS; all data is written with textContent.
"use strict";
(() => {
  const { api, el, clear, money, num, table, badge, params, showError } = AVM;
  const LOAN_RE = /^[A-Za-z0-9_-]{1,64}$/;
  const NAME_RE = /^[A-Za-z0-9_-][A-Za-z0-9 ._-]{0,119}$/;
  const EXTS = [".pdf", ".xlsx", ".xls", ".csv", ".docx", ".txt", ".png", ".jpg"];
  const MAX_BYTES = 20 * 1024 * 1024;
  const MAX_FILES = 10;

  const $ = (id) => document.getElementById(id);
  const loanIn = $("loan"), loanList = $("loan-list"), loanNote = $("loan-note"), asof = $("asof");
  const uForm = $("u-form"), uFiles = $("u-files"), uStatus = $("u-status"), uList = $("u-list");
  const prRun = $("pr-run"), sRun = $("s-run"), pRun = $("p-run"), pAppDate = $("p-appdate");
  const sStatus = $("s-status"), result = $("result"), sResult = $("s-result"), pResult = $("p-result");
  const pkgFile = $("pkg-file"), jrRun = $("jr-run"), jsonList = $("json-list");
  let jsonReads = [];
  const MAX_PACKAGE_BYTES = 5000000;

  let info = null; // GET /api/loans/{id}: {batch, has_inputs, files}
  let busy = false;
  let lookup = 0;

  const loanOk = () => LOAN_RE.test(loanIn.value);
  const numOrText = (v) => (typeof v === "number" ? num(v) : v === null || v === undefined ? "" : String(v));
  const short = (v) => el("span", { title: v }, String(v).slice(0, 12));

  function refresh() {
    const ready = Boolean(asof.value) && loanOk() && info && info.loan_id === loanIn.value && !busy;
    const hasDocs = ready && info.files.length > 0;
    prRun.disabled = !hasDocs;
    pRun.disabled = !hasDocs;
    sRun.disabled = !(ready && info.has_inputs);
    uFiles.disabled = busy || !loanOk();
    pkgFile.disabled = busy || !loanOk();
    jrRun.disabled = !(hasDocs && jsonReads.some((r) => r.document));
    try { localStorage.setItem("avm.asof", asof.value); } catch (e) { /* private window: not remembered */ }
  }

  // ---- loan lookup

  async function loadLoans() {
    const d = await api("/api/loans");
    clear(loanList);
    for (const l of d.loans) loanList.appendChild(el("option", { value: l.loan_id }, `${l.loan_id}: ${l.property_name}`));
  }

  async function loadLoan() {
    const loan = loanIn.value;
    const mine = ++lookup;
    info = null;
    clear(uList); clear(uStatus);
    loadJsonReads();  // its own guard against a reply for an earlier loan
    if (!loanOk()) {
      loanNote.textContent = loan ? "Loan ID: letters, digits, dash and underscore only." : "Enter a loan ID.";
      refresh();
      return;
    }
    try {
      const d = await api(`/api/loans/${encodeURIComponent(loan)}`);
      if (mine !== lookup) return;
      info = d;
      clear(loanNote);
      if (d.has_inputs) {
        loanNote.append(
          `Inputs on file for ${loan}. Upload new documents to read them again, or value with the inputs on file. `,
          el("a", { href: `/monitor/${encodeURIComponent(loan)}` }, "Open loan dashboard")
        );
      } else {
        loanNote.append(`New loan: upload its documents below.`);
      }
      showDocs(d.files);
    } catch (e) { showError(uStatus, e); }
    refresh();
  }

  function showDocs(files) {
    clear(uList);
    if (!files.length) { uList.appendChild(el("p", { class: "muted" }, "No documents uploaded yet.")); return; }
    uList.appendChild(el("ul", { class: "doclist" }, files.map((f) => el("li", {}, f.name))));
  }

  // ---- upload

  function problem(files) {
    if (!files.length) return "Choose at least one file.";
    if (files.length > MAX_FILES) return `At most ${MAX_FILES} files per upload.`;
    for (const f of files) {
      const ext = f.name.includes(".") ? f.name.slice(f.name.lastIndexOf(".")).toLowerCase() : "";
      if (!NAME_RE.test(f.name) || /[ .]$/.test(f.name)) return `File name not allowed: ${f.name}.`;
      if (!EXTS.includes(ext)) return `File type not allowed: ${f.name} (allowed: ${EXTS.join(" ")}).`;
      if (f.size === 0) return `File is empty: ${f.name}`;
      if (f.size > MAX_BYTES) return `File is larger than 20 MB: ${f.name}`;
    }
    return null;
  }

  function readBase64(file) {
    return new Promise((resolve, reject) => {
      const r = new FileReader();
      r.onload = () => { const s = String(r.result); resolve(s.slice(s.indexOf(",") + 1)); };
      r.onerror = () => reject(new Error(`could not read ${file.name}`));
      r.readAsDataURL(file);
    });
  }

  async function upload() {
    const loan = loanIn.value;
    const files = Array.from(uFiles.files || []);
    const bad = !loanOk() ? "Enter a valid loan ID first." : problem(files);
    if (bad) { clear(uStatus).appendChild(el("div", { class: "msg error" }, bad)); return; }
    busy = true; refresh();
    clear(uStatus).appendChild(el("div", { class: "msg warn" }, `Uploading ${files.length} file(s)...`));
    try {
      const payload = { files: await Promise.all(files.map(async (f) => ({ name: f.name, content_base64: await readBase64(f) }))) };
      const d = await api(`/api/loans/${encodeURIComponent(loan)}/documents`, { json: payload });
      clear(uStatus).appendChild(el("div", { class: "msg ok" }, `Uploaded ${d.saved.length} file(s).`));
      uFiles.value = "";
      await loadLoan();
    } catch (e) { showError(uStatus, e); }
    finally { busy = false; refresh(); }
  }
  uForm.addEventListener("submit", (ev) => { ev.preventDefault(); upload(); });
  uFiles.addEventListener("change", () => { if (uFiles.files && uFiles.files.length) upload(); });

  // ---- results

  const STATUS = {
    OK: "Valued", OK_WITH_WARNINGS: "Valued, with warnings", FAILED_INPUT: "Not valued: input problem",
    FAILED_ENGINE: "Not valued: calculation error", NEEDS_MAPPING: "Not valued: file layout not recognised",
    NEEDS_REVIEW: "Needs review", FINAL: "Final", FINAL_PLACEHOLDERS: "Final, on placeholder assumptions",
  };
  // V-IN-34 placeholder rates or V-IN-36 market rent from in-place rents (avm.validation.review_gate.uses_placeholders)
  const onPlaceholders = (flags) => (flags || []).some((f) => f.rule_code === "V-IN-36"
    || (f.rule_code === "V-IN-34" && /placeholder/.test(f.message || "")));
  const plain = (v, prefix) => (v ? el("span", { class: `badge ${prefix}-${v}`, title: v }, STATUS[v] || v) : "");

  function card(label, value, main = false) {
    return el("div", { class: main ? "card main" : "card" },
      el("div", { class: "n" }, value === null || value === undefined || value === "" ? "n/a" : money(value)),
      el("div", { class: "l" }, label));
  }

  function fold(title, count, ...body) {
    return el("details", { class: "fold" }, el("summary", {}, count === null ? title : `${title} (${count})`), ...body);
  }

  // what the valuation used: property type and subtype, CBSA, run settings and every assumption with its source
  const PCT_UNITS = new Set(["rate", "share", "pct"]);
  function assumptionValue(v, r) {
    if (v === null || v === undefined) return "";
    if (PCT_UNITS.has(r.unit)) return `${(v * 100).toFixed(2)}%`;
    return Number(v).toLocaleString(undefined, { maximumFractionDigits: 4 });
  }

  function renderBasis(b) {
    const p = b.property || {}, s = b.settings || {};
    const facts = [
      ["Property type", p.property_type], ["Subtype", p.subtype || "none"],
      ["CBSA code", p.cbsa_code || "none"], ["CBSA name", p.cbsa_name || (p.cbsa_code ? "not in the CBSA table" : "none")],
      ["State", p.state], ["Quality score", p.quality_score],
      ["Year built", p.year_built ? String(p.year_built) : "not provided (all ages used for the benchmark)"],
      ["Hold", s.hold_extension_years
        ? `${s.hold_years + s.hold_extension_years} years (set ${s.hold_years}, extended ${s.hold_extension_years}: rollover in year ${s.hold_years + 1})`
        : `${s.hold_years} years`],
      ["Terminal NOI year", s.terminal_noi_year ? `year ${s.terminal_noi_year} (${s.terminal_noi_basis === "forward" ? "year after the hold" : "last hold year"})` : ""],
      ["Terminal NOI", s.terminal_noi === null || s.terminal_noi === undefined ? "" : money(s.terminal_noi)],
      ["Exit cap rate", s.exit_cap_rate ? `${(s.exit_cap_rate * 100).toFixed(2)}%` : ""],
      ["Frequency", s.frequency], ["Discount timing", s.discount_timing],
      ["Recoveries", s.recoveries],
    ];
    const factTable = el("table", { class: "facts" }, el("tbody", {},
      ...facts.map(([k, v]) => el("tr", {}, el("th", { scope: "row" }, k), el("td", {}, v === null || v === undefined ? "" : String(v))))));
    const rows = (b.assumptions || []).map((r) => ({ ...r, shown: assumptionValue(r.value, r) }));
    return [
      el("h3", {}, "Property and market used"), factTable,
      fold("Assumptions used", rows.length, table(
        [{ key: "field", label: "Assumption", cls: "nowrap" },
         { key: "unit_type", label: "Unit type", fmt: (v) => v || "" },
         { key: "year", label: "Year", fmt: (v) => (v ? String(v) : "") },
         { key: "shown", label: "Value", num: true },
         { key: "unit", label: "Unit" },
         { key: "source", label: "Source" },
         { key: "level", label: "Library level", fmt: (v) => v || "" },
         { key: "locator", label: "Where", cls: "path", fmt: (v) => v || "" }],
        rows, { kind: "grid", label: "Assumptions used by this valuation" })),
    ];
  }

  // Market value benchmark (docs/VALUE_BENCHMARK_PLAN 5.4): the figures the engine step wrote; nothing is recomputed here.
  function renderBenchmark(b) {
    const head = el("h3", {}, "Market value benchmark (cross-check; not in the reconciled value)");
    if (b.status !== "ok") {
      const none = [head, el("p", { class: "muted" }, `No benchmark: ${b.note || b.status}. No range or DCF test is shown.`)];
      if ((b.trail || []).length) {
        none.push(fold("CBSA cells tried", b.trail.length, table(
          [{ key: "what", label: "Cell" }, { key: "age", label: "Age band" }, { key: "reason", label: "Why not used" },
           { key: "count", label: "Properties", num: true, fmt: (v) => (v === null || v === undefined ? "" : String(v)) }],
          b.trail, { kind: "grid", label: "CBSA cells tried" })));
      }
      return none;
    }
    const pct = (v) => (v === null || v === undefined ? "" : `${(v * 100).toFixed(1)}%`);
    const x = (v) => (v === null || v === undefined ? "" : `${Number(v).toFixed(2)}x`);
    const basisText = b.basis === "sf" ? "per SF (NRA)" : "per unit";
    const unitText = b.basis === "sf" ? "per SF" : "per unit";
    const facts = [
      ["Basis", `${basisText}, ${num(b.quantity)} ${b.basis === "sf" ? "SF" : "units"} (${b.quantity_source})`],
      ["NCREIF cell", b.cut || ""],
      ["Year built", b.year_built ? `${b.year_built} (${b.year_built_source})` : "not provided: all ages"],
      ["Properties in cell", b.prop_count],
      ["Quarter", `${b.quarter}${b.lag_quarters ? ` (${b.lag_quarters} quarter(s) before the as-of quarter)` : ""}`],
      ["Benchmark median", `${money(b.value)} (${b.per_quantity_median !== null && b.per_quantity_median !== undefined ? `${money(b.per_quantity_median)} ${unitText}` : "cell figure not shown"})`],
      ["Range P10 to P90", `${money(b.low)} to ${money(b.high)}`],
      ["DCF value", b.dcf_value === null || b.dcf_value === undefined ? "no DCF value" : money(b.dcf_value)],
      ["DCF / median", x(b.ratio)],
      ["DCF percentile in cell", pct(b.percentile)],
      ["Position", b.position === null || b.position === undefined ? "" : (b.position === "inside" ? "inside P10 to P90 (pass)" : `${b.position} P10 to P90 (warn, V-EN-21)`)],
      ["Reconciled / median", x(b.ratio_reconciled)],
      ["Property occupancy", pct(b.occupancy)],
    ];
    const factTable = el("table", { class: "facts" }, el("tbody", {},
      ...facts.map(([k, v]) => el("tr", {}, el("th", { scope: "row" }, k), el("td", {}, v === null || v === undefined ? "" : String(v))))));
    const out = [head, factTable];
    if (b.note) out.push(el("p", { class: "muted" }, b.note));
    if ((b.trail || []).length) {
      out.push(fold("Fallback trail (levels passed over)", b.trail.length, table(
        [{ key: "rank", label: "Step" }, { key: "what", label: "Cell" }, { key: "level", label: "Level" },
         { key: "age", label: "Age band" }, { key: "reason", label: "Why passed over" },
         { key: "count", label: "Properties", num: true, fmt: (v) => (v === null || v === undefined ? "" : String(v)) }],
        b.trail, { kind: "grid", label: "Benchmark fallback trail" })));
    }
    return out;
  }

  function renderLoan(d) {
    const out = [
      el("div", { class: "controls" }, el("span", {}, `Loan ${d.loan_id} at ${d.as_of}`), " ", plain(d.status, "st"),
        d.review_status ? plain(d.review_status === "FINAL" && onPlaceholders(d.flags) ? "FINAL_PLACEHOLDERS" : d.review_status, "sev") : ""),
      el("div", { class: "result-hero" },
        card("Value", d.value_reconciled, true),
        card("DCF", d.value_dcf), card("Direct cap", d.value_cap), card("Indexed", d.value_indexed)),
    ];
    const links = [
      el("a", { href: `/monitor/${encodeURIComponent(d.loan_id)}` }, "Open loan dashboard"),
    ];
    if (d.workbook_url) links.push(el("a", { href: d.workbook_url }, "Valuation workbook (xlsx)"));
    if (d.json_url) links.push(el("a", { href: d.json_url, target: "_blank", rel: "noopener" }, "JSON"));
    out.push(el("p", {}, links.flatMap((a, i) => (i ? [" | ", a] : [a]))));
    if (d.errors && d.errors.length) out.push(el("div", { class: "msg error" }, d.errors.join("; ")));
    const flags = d.flags || [];
    const fails = flags.filter((f) => f.severity === "fail");
    if (d.status === "FAILED_INPUT" || d.status === "FAILED_ENGINE") {
      out.push(el("div", { class: "msg error" }, `No value. ${fails.map((f) => f.message).join("; ") || `${d.n_fail} failing check(s).`}`));
    } else if (d.value_indexed === null || d.value_indexed === undefined) {
      const app = flags.some((f) => f.rule_code === "V-APP-01");
      const why = app ? ["the appraisal extract is incomplete or not approved, so the appraised value cannot be rolled forward (see Document warnings)"]
        : flags.filter((f) => f.severity !== "info" && /index|ncreif/i.test(f.message)).map((f) => f.message);
      out.push(el("p", { class: "muted" }, `No indexed value${why.length ? `: ${why.join("; ")}` : "."}`));
    }
    if (d.basis) out.push(...renderBasis(d.basis));
    if (d.basis && d.basis.benchmark) out.push(...renderBenchmark(d.basis.benchmark));
    if (flags.length) {
      out.push(fold("Valuation checks", flags.length, table(
        [{ key: "rule_code", label: "Rule", cls: "nowrap" },
         { key: "severity", label: "Severity", fmt: (v) => badge(v, "sev") },
         { key: "message", label: "Message", cls: "wide" }],
        flags, { kind: "flags", label: "Checks for this loan" })));
    }
    clear(sResult).append(...out);
    result.classList.remove("hidden");
    result.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function renderPrepare(d) {
    const w = d.warnings || [];
    const out = [];
    if (w.length) {
      out.push(fold("Document warnings", w.length, table(
        [{ key: "code", label: "Code", cls: "nowrap" }, { key: "message", label: "Message", cls: "wide" },
         { key: "document", label: "Document", cls: "path" },
         { key: "expected", label: "Expected", num: true, fmt: numOrText },
         { key: "extracted", label: "Extracted", num: true, fmt: numOrText },
         { key: "difference", label: "Difference", num: true, fmt: num }],
        w, { kind: "flags", label: "Document warnings" })));
    }
    const ph = d.placeholders || [];
    if (ph.length) {
      out.push(fold("Assumed values (not in the documents)", ph.length, table(
        [{ key: "field", label: "Field", cls: "nowrap" },
         { key: "value", label: "Value", fmt: (v) => (v === null || v === undefined ? "" : String(v)) },
         { key: "reason", label: "Why", cls: "wide" }, { key: "file", label: "File", cls: "path" }],
        ph, { kind: "files", label: "Assumed values" })));
    }
    const read = (d.read || []).map((r) => ({ ...r, used: r.used ? "yes" : "no" }));
    out.push(fold("Documents read and files written", null,
      table([{ key: "file", label: "File", cls: "path" }, { key: "kind", label: "Read as" }, { key: "used", label: "Used" }],
        read, { kind: "files", label: "Documents read" }),
      table([{ key: "action", label: "Action", cls: "nowrap" }, { key: "path", label: "File", cls: "path" },
             { key: "sha256", label: "SHA-256", cls: "mono", fmt: short }],
        d.written || [], { kind: "files", label: "Files written" }),
      el("p", { class: "muted" }, `Inputs kept for this loan.`
        + (d.appraisal_approval ? ` Appraisal extract: ${d.appraisal_approval.note}.` : ""))));
    const links = [];
    if (loanIn.value) links.push(el("a", { href: `/monitor/${encodeURIComponent(loanIn.value)}` }, "Open loan dashboard"), " | ");
    if (d.workbook_url) links.push(el("a", { href: d.workbook_url }, "Prepared inputs (xlsx)"), " | ");
    links.push(el("a", { href: d.report_url, target: "_blank", rel: "noopener" }, "Prepare report (JSON)"));
    out.push(el("p", {}, ...links));
    clear(pResult).append(...out);
    result.classList.remove("hidden");
  }

  // ---- actions

  function say(text) { clear(sStatus).appendChild(el("div", { class: "msg warn" }, text)); }

  async function prepare() {
    say(`Reading the documents for ${loanIn.value} (AI step; this can take a minute)...`);
    const body = { as_of: asof.value };
    if (pAppDate.value) body.appraisal_date = pAppDate.value;
    const d = await api(`/api/loans/${encodeURIComponent(loanIn.value)}/prepare`, { json: body });
    renderPrepare(d);
    return d;
  }

  async function prepareFromJson() {
    say(`Preparing ${loanIn.value} from its document JSONs (MetIQ off)...`);
    const body = { as_of: asof.value, reads: "json" };
    if (pAppDate.value) body.appraisal_date = pAppDate.value;
    const d = await api(`/api/loans/${encodeURIComponent(loanIn.value)}/prepare`, { json: body });
    renderPrepare(d);
    return d;
  }

  let jsonLookup = 0;
  async function loadJsonReads() {
    const mine = ++jsonLookup, loan = loanIn.value;
    jsonReads = [];
    clear(jsonList);
    try {
      if (!loanOk()) return;
      let got = [];
      try { got = (await api(`/api/loans/${encodeURIComponent(loan)}/document-json`)).reads; } catch (e) { got = []; }
      if (mine !== jsonLookup || loan !== loanIn.value) return;  // another loan was chosen meanwhile
      jsonReads = got;
      if (jsonReads.length) {
        jsonList.appendChild(table([
          { key: "source_file", label: "Document", cls: "path" }, { key: "kind", label: "Read as" },
          { key: "as_of_date", label: "As of", cls: "nowrap" },
          { key: "document", label: "Uploaded", fmt: (v) => (v ? "yes" : "no: upload it") },
        ], jsonReads, { kind: "files", label: "Document JSONs" }));
      }
    } finally {
      if (mine === jsonLookup) refresh();
    }
  }


  // "Use the appraisal for" (section 3): the saved setting sends neither key; the others send both keys. The MLA mode
  // control is hidden only when nothing from the appraisal is used. Keys left out: the run takes the saved setting.
  const USE_PAIRS = { none: [false, false], mr: [true, false], lt: [false, true], both: [true, true] };
  const useSel = $("v-use"), mmBox = $("v-mm-box");
  const syncMla = () => mmBox.classList.toggle("hidden", useSel.value === "none");
  useSel.addEventListener("change", syncMla);
  syncMla();
  function mrRunValue() {
    const u = useSel.value, pair = USE_PAIRS[u];
    const mm = ([...document.querySelectorAll('input[name="v-mm"]')].find((r) => r.checked) || {}).value;
    const cap = ([...document.querySelectorAll('input[name="v-cap"]')].find((r) => r.checked) || {}).value;
    return { ...(pair ? { market_rent_from_appraisal: pair[0], leasing_terms_from_appraisal: pair[1] } : {}),
      ...(cap === "osar" || cap === "operating_statement" ? { cap_noi_source: cap } : {}),
      ...(u !== "none" && (mm === "by_suite" || mm === "average") ? { mla_mode: mm } : {}) };
  }

  async function value() {
    say(`Valuing ${loanIn.value} at ${asof.value}...`);
    const name = (document.getElementById("v-label").value || "").trim();  // optional run label (2026-11-27)
    const d = await api("/api/runs/single", { json: { loan_id: loanIn.value, as_of: asof.value, ...mrRunValue(),
      ...(name ? { label: name } : {}) } });
    renderLoan(d);
  }

  async function guarded(fn) {
    busy = true; refresh();
    try { await fn(); clear(sStatus); } catch (e) { showError(sStatus, e); }
    finally { busy = false; await loadLoan(); loadLoans().catch(() => {}); }
  }

  function reset() { clear(sResult); clear(pResult); result.classList.add("hidden"); }

  // ---- JSON files made with the skill: document JSONs (one document's read each) or a loan package
  async function uploadJson(file) {
    const text = await file.text();
    let obj;
    try { obj = JSON.parse(text); } catch (e) { throw new Error(`${file.name} is not JSON.`); }
    if (obj && obj.format === "avm.document_read.v1") {
      say(`Keeping ${file.name}...`);
      await api(`/api/loans/${encodeURIComponent(loanIn.value)}/document-json`, { json: obj });
      return null;
    }
    return importPackage(file, text);
  }

  async function importPackage(file, text) {
    if (file.size > MAX_PACKAGE_BYTES) throw new Error("The package is larger than 5 MB.");
    let pkg;
    try { pkg = JSON.parse(text); } catch (e) { throw new Error("The file is not JSON."); }
    if (!pkg || typeof pkg !== "object") throw new Error("The file is not a loan package.");
    say(`Importing the loan package for ${loanIn.value}...`);
    const d = await api(`/api/loans/${encodeURIComponent(loanIn.value)}/package`, { json: pkg });
    if (!asof.value && d.as_of) asof.value = d.as_of;
    renderPrepare(d);
    return d;
  }
  pkgFile.addEventListener("change", () => {
    const files = Array.from(pkgFile.files || []);
    if (!files.length) return;
    guarded(async () => { reset(); for (const f of files) await uploadJson(f); })
      .finally(() => { pkgFile.value = ""; loadJsonReads(); });
  });
  jrRun.addEventListener("click", () => guarded(async () => { reset(); await prepareFromJson(); await value(); }));

  prRun.addEventListener("click", () => guarded(async () => { reset(); await prepare(); await value(); }));
  sRun.addEventListener("click", () => guarded(async () => { clear(sResult); await value(); }));
  pRun.addEventListener("click", () => guarded(async () => { reset(); await prepare(); }));

  let timer = null;
  loanIn.addEventListener("input", () => { clearTimeout(timer); info = null; refresh(); timer = setTimeout(() => { reset(); loadLoan(); }, 300); });
  asof.addEventListener("input", refresh);
  asof.addEventListener("change", refresh);

  // ------------------------------------------------------------ loan terms (plan 5.2)
  const tSec = $("terms-sec"), tFile = $("t-file"), tStore = $("t-store"),
    tUp = $("t-up-status"), tFields = $("t-fields"), tReviewer = $("t-reviewer"), tSave = $("t-save"),
    tPreview = $("t-preview"), tOut = $("t-out");
  const TERM_FIELDS = [
    ["note_rate", "Note rate (decimal, 0.06 = 6%)", "rate"],
    ["current_balance", "Balance", "num"], ["balance_date", "Balance date", "date"],
    ["funding_date", "Funding date", "date"], ["first_payment_date", "First payment date", "date"],
    ["maturity_date", "Maturity date", "date"], ["amort_months", "Amortization months", "int"],
    ["payment_months", "Months per payment", "int"],
    ["day_count", "Day count", "select", ["thirty_360", "actual_360", "actual_365f"]],
    ["amort_type", "Amortization", "select", ["level_payment", "interest_only"]],
    ["payment_sizing", "Payment sizing", "select", ["thirty_360", "actual_365_360"]],
    ["rate_type", "Rate type", "select", ["fixed", "floating"]],
    ["index", "Index (floating)", "select", ["term_sofr_1m", "term_sofr_3m", "sofr_30d_avg", "sofr_compounded", "prime", "other"]],
    ["spread", "Spread (decimal, floating)", "rate"],
    ["index_floor", "Index floor (decimal)", "rate"],
    ["all_in_floor", "All-in floor (decimal)", "rate"],
    ["rate_cap", "Rate cap (decimal)", "rate"],
  ];
  let touched = new Set();  // fields the user edited on this page: the only ones a save sends (review finding 2)
  const termVal = (key) => tFields.querySelector(`[data-field="${key}"]`);

  function buildFields() {
    clear(tFields);
    touched = new Set();
    for (const [key, label, kind, opts] of TERM_FIELDS) {
      const input = kind === "select"
        ? el("select", { "data-field": key }, el("option", { value: "" }, "not set"), ...opts.map((o) => el("option", { value: o }, o)))
        : el("input", { "data-field": key, type: kind === "date" ? "date" : "number", step: kind === "rate" ? "0.0001" : "any" });
      input.addEventListener("input", () => touched.add(key));
      input.addEventListener("change", () => touched.add(key));
      tFields.appendChild(el("label", {}, label, input, el("span", { class: "muted", "data-prov": key }, "")));
    }
  }

  // The preview sends the whole form (template values included, as the batch would see them).  A save sends only the
  // fields the user touched: the PUT merges them into the override, and a touched field left blank is sent as null,
  // which clears it.  Untouched fields keep whatever override they had, so template values never become overrides.
  function readTerms(wholeForm) {
    const out = {};
    for (const [key, , kind] of TERM_FIELDS) {
      if (!wholeForm && !touched.has(key)) continue;
      const v = termVal(key).value;
      if (v !== "") out[key] = kind === "select" || kind === "date" ? v : Number(v);
      else if (!wholeForm) out[key] = null;
    }
    return out;
  }

  function markProvenance(d) {
    for (const [key] of TERM_FIELDS) {
      const o = d.override && d.override.overrides && d.override.overrides[key];
      const t = d.template && d.template[key];
      const txt = o ? `override${o.prov && o.prov.reviewed_by ? ` (reviewed by ${o.prov.reviewed_by})` : ""}`
        : t ? "template" : "";
      const span = tFields.querySelector(`[data-prov="${key}"]`);
      if (span) span.textContent = txt;
      if (o && !termVal(key).value) termVal(key).value = o.value ?? "";
      else if (!o && t && !termVal(key).value) termVal(key).value = t.value ?? "";
    }
  }

  async function loadTerms() {
    const loan = loanIn.value.trim();
    if (!loan) return;
    buildFields();  // review finding 3: the form of the previous loan never carries over to this one
    try {
      const d = await api(`/api/loans/${encodeURIComponent(loan)}/loan-terms`);
      markProvenance(d);
      if (d.template_errors && d.template_errors.length) say(d.template_errors.join("; "));
    } catch (e) { showError(tOut, e); }
  }

  function grid(cols, rows) {
    return el("table", { class: "grid" },
      el("thead", {}, el("tr", {}, ...cols.map((c) => el("th", { scope: "col" }, c)))),
      el("tbody", {}, ...rows.map((r) => el("tr", {}, ...r.map((v) => el("td", {}, typeof v === "number" ? v.toFixed(2) : String(v ?? ""))))))
    );
  }

  function renderPreview(d) {
    clear(tOut);
    if (d.status !== "ok") {
      tOut.appendChild(el("div", { class: "msg warn" }, `Schedule ${d.status}: missing ${(d.missing || []).join(", ") || "terms"}.`));
    }
    if (!d.rows) return;
    // "interest only" only when a schedule exists and it has no level payment (review finding 9)
    const pay = d.payment !== null && d.payment !== undefined ? d.payment.toFixed(2) : (d.rows.length ? "interest only" : "none");
    tOut.appendChild(el("p", {}, `Payment ${pay}  |  balloon ${d.balloon.toFixed(2)}  |  maturity ${d.maturity}  |  total interest ${d.total_interest.toFixed(2)}`));
    tOut.appendChild(el("h3", {}, "Annual debt"));
    tOut.appendChild(grid(["Year", "Debt service", "Interest", "Principal", "Balloon", "End balance"],
      d.annual.map((a) => [a.t, a.debt_service, a.interest, a.principal, a.balloon, a.end_balance])));
    tOut.appendChild(el("details", {}, el("summary", {}, `Full schedule (${d.rows.length} periods)`),
      grid(["Period", "Due", "Days", "Rate", "Begin", "Interest", "Principal", "Balloon", "Payment", "End"],
        d.rows.map((r) => [r.k, r.due, r.days, r.rate, r.begin, r.interest, r.principal, r.balloon, r.payment, r.end]))));
  }

  async function previewTerms() {
    clear(tOut);
    try {
      const d = await api(`/api/loans/${encodeURIComponent(loanIn.value.trim())}/loan-schedule/preview`,
        { json: { terms: readTerms(true), as_of: asof.value } });
      renderPreview(d);
    } catch (e) { showError(tOut, e); }
  }

  async function saveTerms() {
    const reviewer = tReviewer.value.trim();
    if (!reviewer) { clear(tOut).appendChild(el("div", { class: "msg warn" }, "Enter who reviewed the terms.")); return; }
    try {
      await api(`/api/loans/${encodeURIComponent(loanIn.value.trim())}/loan-terms`,
        { method: "PUT", json: { reviewed_by: reviewer, as_of: asof.value, terms: readTerms(false) } });
      clear(tOut).appendChild(el("div", { class: "msg" }, "Terms saved. The next value run uses them."));
      await loadTerms();
    } catch (e) { showError(tOut, e); }
  }

  async function checkTemplate(store) {
    const loan = loanIn.value.trim(), file = tFile.files && tFile.files[0];
    if (!loan || !file) { clear(tUp).appendChild(el("div", { class: "msg warn" }, "Enter a loan ID and choose a template file.")); return; }
    try {
      const d = await api(`/api/loans/${encodeURIComponent(loan)}/loan-terms/upload?dry_run=${store ? "false" : "true"}`,
        { json: { content_base64: await readBase64(file) } });
      const msg = d.in_template ? "This loan is in the template." : "This loan is not in the template.";
      clear(tUp).appendChild(el("div", { class: "msg" }, msg + (store ? " Stored." : " Not stored yet: check, then store.")));
      tStore.classList.toggle("hidden", store || !d.in_template);
      if (store) await loadTerms();
    } catch (e) { showError(tUp, e); }
  }

  tFile.addEventListener("change", () => checkTemplate(false));
  tStore.addEventListener("click", () => checkTemplate(true));
  tSave.addEventListener("click", () => guarded(saveTerms));
  tPreview.addEventListener("click", () => guarded(previewTerms));
  loanIn.addEventListener("change", loadTerms);
  buildFields();
  // The section shows only where the server has the loan terms routes (an older running server has none).
  fetch("/api/loan-terms/template.xlsx", { method: "GET" })
    .then((r) => { if (r.ok) tSec.hidden = false; })
    .catch(() => { /* no route: the section stays hidden */ });

  try {
    const saved = localStorage.getItem("avm.asof");
    if (saved) asof.value = saved;
  } catch (e) { /* not remembered */ }
  const initialLoan = (params().get("loan") || "").trim();
  if (initialLoan && LOAN_RE.test(initialLoan)) {
    loanIn.value = initialLoan;
    loadLoan();
    loadTerms();
  } else {
    loanNote.textContent = "Enter a loan ID.";
    refresh();
  }
  loadLoans().catch((e) => showError(sStatus, e));
})();
