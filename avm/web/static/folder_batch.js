// Batch from a folder: settings kept in the app, scan (free), approve MetIQ reads, run, follow progress.
"use strict";
(() => {
  const { api, el, clear, money, table, badge, showError } = AVM;
  const $ = (id) => document.getElementById(id);
  const form = $("fb-form"), pick = $("fb-pick"), scanBox = $("fb-scan"), jobBox = $("fb-job");
  const f = { label: $("fb-label"), folder: $("fb-folder"), as_of: $("fb-asof"), hold_years: $("fb-hold"),
    frequency: $("fb-freq"), discount_timing: $("fb-timing"), ncreif_vintage: $("fb-vintage"),
    recovery_mode: $("fb-recovery") };
  const useSel = $("fb-use"), mmBox = $("fb-mm-box");
  const mmRadios = () => [...document.querySelectorAll('input[name="fb-mm"]')];
  let batches = [], defaults = {}, polling = null;
  const enc = encodeURIComponent;
  const LABELS = { annual: "Annual", quarterly: "Quarterly", end: "End of period", mid: "Mid period",
    modeled: "Modeled structure", t12_ratio: "Trailing-12 ratio" };
  // "Use the appraisal for": the select's pairs (market rent, leasing terms); "default" is null and null
  const USE_PAIRS = { none: [false, false], mr: [true, false], lt: [false, true], both: [true, true] };
  const USE_LABELS = { default: "Saved setting (or Config default)", none: "Nothing (library)", mr: "Market rent only",
    lt: "Leasing terms only", both: "Market rent and leasing terms" };
  const MLA_MODE_LABELS = { by_suite: "By suite", average: "Average" };
  const isSet = (v) => v === true || v === false;
  // a stored toggle as true/false/null: the API sends booleans, but a raw SQLite INTEGER 1/0 is read the same way
  const asFlag = (v) => (v === true || v === 1 ? true : v === false || v === 0 ? false : null);
  const side = (v) => (v === null || v === undefined ? "Config default" : v ? "from the appraisal" : "library");
  const keyOfPair = (mr, lt) => {  // the select's key for a saved pair; "mixed" when only one of the two is set
    if (!isSet(mr) && !isSet(lt)) return "default";
    return Object.keys(USE_PAIRS).find((k) => USE_PAIRS[k][0] === mr && USE_PAIRS[k][1] === lt) || "mixed";
  };
  const mixedLabel = (mr, lt) => `Market rent ${side(mr)}, leasing terms ${side(lt)} (kept as saved)`;
  // a run's settings in words, the same labels as the select (null on both: the Config default)
  const useSummary = (mr0, lt0) => {
    const mr = asFlag(mr0), lt = asFlag(lt0);
    const k = keyOfPair(mr, lt);
    if (k === "default") return "Config default";
    return k === "mixed" ? mixedLabel(mr, lt) : USE_LABELS[k];
  };
  // the one option that names a saved mixed state; it is temporary and saves the original values unchanged
  const mixedOpt = document.createElement("option");
  mixedOpt.value = "mixed";
  let mixedPair = [null, null];
  const syncMla = () => mmBox.classList.toggle("hidden", useSel.value === "none");
  useSel.addEventListener("change", () => { if (useSel.value !== "mixed") mixedOpt.remove(); syncMla(); });

  function fill(b) {
    f.label.value = b ? b.label : "";
    f.label.readOnly = Boolean(b);
    f.folder.value = b ? b.folder : "";
    f.as_of.value = b ? b.as_of : (f.as_of.value || "");
    f.hold_years.value = b ? b.hold_years : defaults.hold_years;
    f.frequency.value = b ? b.frequency : defaults.frequency;
    f.discount_timing.value = b ? b.discount_timing : defaults.discount_timing;
    f.ncreif_vintage.value = b ? b.ncreif_vintage : defaults.ncreif_vintage;
    f.recovery_mode.value = b ? (b.recoveries_t12_ratio ? "t12_ratio" : "modeled") : defaults.recovery_mode;
    const mr = b ? asFlag(b.market_rent_from_appraisal) : null;
    const lt = b ? asFlag(b.leasing_terms_from_appraisal) : null;
    const key = keyOfPair(mr, lt);
    mixedOpt.remove();  // a previous batch's mixed state goes
    if (key === "mixed") { mixedPair = [mr, lt]; mixedOpt.textContent = mixedLabel(mr, lt); useSel.appendChild(mixedOpt); }
    useSel.value = key;
    syncMla();
    const mm = b && (b.mla_mode === "by_suite" || b.mla_mode === "average") ? b.mla_mode : "default";
    for (const r of mmRadios()) r.checked = r.value === mm;
  }

  async function load(selected) {
    const d = await api("/api/folder-batches");
    batches = d.batches; defaults = d.defaults;
    for (const [k, sel] of [["frequency", f.frequency], ["discount_timing", f.discount_timing],
      ["recovery_mode", f.recovery_mode]]) {
      if (!sel.options.length) for (const v of d.choices[k]) sel.appendChild(el("option", { value: v }, LABELS[v] || v));
    }
    clear(pick).appendChild(el("option", { value: "" }, "New folder batch"));
    for (const b of batches) pick.appendChild(el("option", { value: b.label }, b.label));
    pick.value = selected || "";
    fill(batches.find((b) => b.label === pick.value));
  }

  function fileRows(p) {
    return table([
      { key: "file", label: "Document", cls: "mid" },
      { key: "status", label: "In the app", fmt: (v, r) => v === "skipped" ? `skipped: ${r.reason}` :
        v === "saved" ? "already saved" : v === "changed" ? `new version, saved as ${r.saved_as}` : "new" },
      { key: "read_before", label: "MetIQ", fmt: (v, r) => r.status === "skipped" ? "" : v ? "read before (free)" : "to read (paid)" },
      { key: "size", label: "Size", num: true, fmt: (v) => v >= 1048576 ? (v / 1048576).toFixed(1) + " MB" : Math.ceil(v / 1024) + " KB" },
    ], p.files, { kind: "summary", label: `${p.folder_name} documents`, empty: "No files." });
  }

  function retryNote(s) {
    if (!s.kept) return;
    scanBox.appendChild(el("div", { class: "msg ok" }, `Retry: only the ${s.properties.length} propert${s.properties.length === 1 ? "y" : "ies"} the last run did not value. The ${s.kept.length} valued before are kept (not read again) and valued again with them.`));
  }

  function showScan(s) {
    clear(scanBox);
    retryNote(s);
    if (!s.properties.length) {
      scanBox.appendChild(el("div", { class: "msg warn" }, `No property subfolders in ${s.folder}. Put each property's documents in its own subfolder.`));
      return;
    }
    if (s.loose_files.length) {
      scanBox.appendChild(el("div", { class: "msg warn" }, `${s.loose_files.length} file(s) directly in the folder are not in a property subfolder and are left out: ${s.loose_files.slice(0, 5).join(", ")}${s.loose_files.length > 5 ? "…" : ""}`));
    }
    scanBox.appendChild(el("h3", {}, `${s.properties.length} propert${s.properties.length === 1 ? "y" : "ies"} in ${s.folder}`));
    scanBox.appendChild(table([
      { key: "folder_name", label: "Subfolder", cls: "mid" },
      { key: "loan_id", label: "Property id", cls: "nowrap", fmt: (v) => el("a", { href: `/monitor/${enc(v)}` }, v) },
      { key: "documents", label: "Documents", num: true },
      { key: "new", label: "New to the app", num: true },
      { key: "to_read", label: "MetIQ reads", num: true },
    ], s.properties, { kind: "summary", label: "Properties" }));
    for (const p of s.properties) {
      scanBox.appendChild(el("details", { class: "block" }, el("summary", {}, `${p.folder_name}: ${p.documents} document(s)`), fileRows(p)));
    }
    const run = el("button", { class: "primary", type: "button" }, s.kept ? "Retry these properties" : "Run batch");
    let approve = null;
    if (s.to_read > 0) {
      approve = el("input", { type: "checkbox", id: "fb-approve" });
      scanBox.appendChild(el("label", { class: "approve", for: "fb-approve" }, approve,
        el("span", {}, `Approve MetIQ reading ${s.to_read} document(s) it has not read before. This is a paid AI step; documents read before are reused at no cost.`)));
      run.disabled = true;
      approve.addEventListener("change", () => { run.disabled = !approve.checked; });
    } else {
      scanBox.appendChild(el("p", { class: "muted" }, "MetIQ has read every document before: no paid reads."));
    }
    run.addEventListener("click", async () => {
      run.disabled = true;
      try {
        const j = await api(`/api/folder-batches/${enc(s.label)}/run`, { json: { approve_sha256: s.to_read_sha256, retry_failed: Boolean(s.kept) } });
        showJob(j); follow(s.label);
      } catch (e) { showError(jobBox, e); run.disabled = false; }
    });
    scanBox.appendChild(el("div", { class: "controls" }, run,
      el("span", { class: "muted" }, `Values at ${s.settings.as_of}, ${s.settings.hold_years}-year hold, ${LABELS[s.settings.frequency]}, ${LABELS[s.settings.discount_timing]} discounting, NCREIF ${s.settings.ncreif_vintage}, recoveries: ${LABELS[s.settings.recovery_mode] || "Modeled structure"}, use the appraisal for: ${useSummary(s.settings.market_rent_from_appraisal, s.settings.leasing_terms_from_appraisal)}, MLA mode: ${MLA_MODE_LABELS[s.settings.mla_mode] || "Config default"}.`)));
  }

  function showJson(s) {
    clear(scanBox);
    if (!s.properties.length) {
      scanBox.appendChild(el("div", { class: "msg warn" }, `No property subfolders in ${s.folder}. Put each property's documents and their JSON files in its own subfolder.`));
      return;
    }
    retryNote(s);
    scanBox.appendChild(el("div", { class: "msg ok" }, "JSON files: MetIQ is off for this run. Each read comes from a document JSON, or the property's loan package is imported."));
    scanBox.appendChild(el("h3", {}, `${s.ready} of ${s.properties.length} propert${s.properties.length === 1 ? "y is" : "ies are"} ready in ${s.folder}`));
    const MODE = { document_json: "document JSONs", package: "loan package" };
    const kinds = (r) => r.reads.map((x) => x.kind.replace("_", " ")).join(", ");
    scanBox.appendChild(table([
      { key: "folder_name", label: "Subfolder", cls: "mid" },
      { key: "loan_id", label: "Property id", cls: "nowrap", fmt: (v) => el("a", { href: `/monitor/${enc(v)}` }, v) },
      { key: "mode", label: "From", fmt: (v) => (v ? MODE[v] : "not ready") },
      { key: "reads", label: "Contents", cls: "mid", fmt: (v, r) => r.mode === "package"
        ? `${r.package.file} (as of ${r.package.as_of}; ${r.package.rent_roll_rows} rent roll rows, ${r.package.operations_rows} statement rows${r.package.appraisal ? ", appraisal" : ""})`
        : (v.length ? `${v.length} JSON: ${kinds(r)}` : "") },
      { key: "documents", label: "Documents used", num: true },
      { key: "problems", label: "Notes", cls: "wide", fmt: (v, r) => [...v, ...r.notes].join(" · ") },
    ], s.properties, { kind: "summary", label: "JSON files" }));
    for (const p of s.properties) {
      const rows = [...p.reads.map((r) => ({ file: r.file, status: r.kind.replace("_", " "), reason: r.document ? `read of ${r.document}${r.as_of_date ? ` (as of ${r.as_of_date})` : ""}` : `document ${r.source_file} not in the folder` })),
        ...p.other_json];
      if (rows.length) {
        scanBox.appendChild(el("details", { class: "block" }, el("summary", {}, `${p.folder_name}: JSON files`),
          table([{ key: "file", label: "File", cls: "mid" }, { key: "status", label: "Kind / status" }, { key: "reason", label: "Detail", cls: "wide" }],
            rows, { kind: "summary", label: `${p.folder_name} JSON files` })));
      }
    }
    const run = el("button", { class: "primary", type: "button" }, s.kept ? "Retry from JSON files" : "Run from JSON files");
    run.disabled = !s.ready;
    run.addEventListener("click", async () => {
      run.disabled = true;
      try {
        const j = await api(`/api/folder-batches/${enc(s.label)}/run-json`, { json: s.kept ? { retry_failed: true } : {} });
        showJob(j); follow(s.label);
      } catch (e) { showError(jobBox, e); run.disabled = false; }
    });
    scanBox.appendChild(el("div", { class: "controls" }, run,
      el("span", { class: "muted" }, `Values at ${s.settings.as_of}, ${s.settings.hold_years}-year hold, ${LABELS[s.settings.frequency]}, ${LABELS[s.settings.discount_timing]} discounting, NCREIF ${s.settings.ncreif_vintage}, recoveries: ${LABELS[s.settings.recovery_mode] || "Modeled structure"}, use the appraisal for: ${useSummary(s.settings.market_rent_from_appraisal, s.settings.leasing_terms_from_appraisal)}, MLA mode: ${MLA_MODE_LABELS[s.settings.mla_mode] || "Config default"}.`)));
  }

  function showJob(j) {
    clear(jobBox);
    const cls = j.state === "failed" ? "error" : j.state === "done" ? "ok" : "warn";
    const head = j.state === "running" ? `Running: ${j.step}…` : j.state === "done"
      ? `Done. Run ${j.run_id}: ${Object.entries(j.counts || {}).map(([k, v]) => `${k} ${v}`).join(", ")}.`
      : `Stopped: ${j.error || j.step}`;
    jobBox.appendChild(el("div", { class: `msg ${cls}` }, head));
    jobBox.appendChild(table([
      { key: "folder_name", label: "Property", cls: "mid" },
      { key: "status", label: "Status", fmt: (v) => el("span", { class: `st-${v}` }, v) },
      { key: "warnings", label: "Prepare warnings", num: true },
      { key: "message", label: "Message", cls: "wide" },
    ], j.properties, { kind: "summary", label: "Progress" }));
    if (j.state !== "running" && j.properties.some((p) => p.status !== "valued")) {
      const n = j.properties.filter((p) => p.status !== "valued").length;
      const retry = el("button", { type: "button" }, `Retry ${n} not valued`);
      retry.addEventListener("click", () => retryScan(j, retry));
      jobBox.appendChild(el("div", { class: "controls" }, retry,
        el("span", { class: "muted" }, "Fix the documents (or JSON files) in the folder first if needed. Only these properties are prepared again; the valued ones are kept.")));
    }
    if (j.state === "done" && j.loans.length) {
      jobBox.appendChild(el("h3", {}, "Values"));
      jobBox.appendChild(table([
        { key: "loan_id", label: "Property", cls: "nowrap", fmt: (v) => el("a", { href: `/monitor/${enc(v)}#valuations` }, v) },
        { key: "status", label: "Status", fmt: (v) => badge(v, "st") },
        { key: "value_reconciled", label: "Value", num: true, fmt: money },
        { key: "value_dcf", label: "DCF", num: true, fmt: money },
        { key: "value_cap", label: "Direct cap", num: true, fmt: money },
        { key: "value_indexed", label: "Indexed", num: true, fmt: money },
        { key: "n_fail", label: "Fail", num: true },
        { key: "n_warn", label: "Warn", num: true },
        { key: "workbook_url", label: "Workbook", fmt: (v) => (v ? el("a", { href: v }, "xlsx") : "") },
      ], j.loans, { kind: "valuations", label: "Values" }));
      jobBox.appendChild(el("p", {}, el("a", { href: `/flags?batch=${enc(j.label)}&run=${j.run_id}` }, "Open the checks for this run"),
        " · ", el("a", { href: `/api/runs/${j.run_id}/valuations.xlsx`, download: "" }, "Download Excel")));
    }
  }

  async function retryScan(j, btn) {
    btn.disabled = true;
    clear(scanBox).appendChild(el("p", { class: "muted" }, "Scanning the properties not valued…"));
    try {
      if (j.mode === "json") showJson(await api(`/api/folder-batches/${enc(j.label)}/scan-json`, { json: { retry_failed: true } }));
      else showScan(await api(`/api/folder-batches/${enc(j.label)}/scan`, { json: { retry_failed: true } }));
      scanBox.scrollIntoView({ behavior: "smooth", block: "start" });
    } catch (e) { clear(scanBox); showError(scanBox, e); }
    btn.disabled = false;
  }

  function follow(label) {
    if (polling) clearInterval(polling);
    polling = setInterval(async () => {
      try {
        const j = await api(`/api/folder-batches/${enc(label)}/job`);
        showJob(j);
        if (j.state !== "running") { clearInterval(polling); polling = null; }
      } catch (e) { clearInterval(polling); polling = null; showError(jobBox, e); }
    }, 2000);
  }

  // the pair the select stands for: null and null for the saved setting, the original pair for a mixed state
  function usePair() {
    const u = useSel.value;
    if (u === "mixed") return mixedPair;
    return USE_PAIRS[u] || [null, null];
  }
  function mmValue() {
    const v = (mmRadios().find((r) => r.checked) || {}).value;
    return v === "by_suite" || v === "average" ? v : null;
  }

  async function saveThen(kind) {
    clear(scanBox); clear(jobBox);
    const label = f.label.value.trim();
    const [mr, lt] = usePair();
    const body = { folder: f.folder.value.trim(), as_of: f.as_of.value, hold_years: Number(f.hold_years.value),
      frequency: f.frequency.value, discount_timing: f.discount_timing.value, ncreif_vintage: f.ncreif_vintage.value.trim(),
      recovery_mode: f.recovery_mode.value, market_rent_from_appraisal: mr,
      leasing_terms_from_appraisal: lt, mla_mode: mmValue() };
    try {
      await api(`/api/folder-batches/${enc(label)}`, { json: body });
      await load(label);
      if (kind === "packages") {
        scanBox.appendChild(el("p", { class: "muted" }, "Looking for JSON files…"));
        showJson(await api(`/api/folder-batches/${enc(label)}/scan-json`, { json: {} }));
      } else {
        scanBox.appendChild(el("p", { class: "muted" }, "Scanning the folder…"));
        showScan(await api(`/api/folder-batches/${enc(label)}/scan`, { json: {} }));
      }
    } catch (e) { clear(scanBox); showError(scanBox, e); }
  }

  form.addEventListener("submit", (ev) => { ev.preventDefault(); saveThen("documents"); });
  $("fb-pkg").addEventListener("click", () => { if (form.reportValidity()) saveThen("packages"); });

  pick.addEventListener("change", async () => {
    if (polling) { clearInterval(polling); polling = null; }  // the old batch's progress must stop repainting
    fill(batches.find((b) => b.label === pick.value));
    clear(scanBox); clear(jobBox);
    if (!pick.value) return;
    try { showJob(await api(`/api/folder-batches/${enc(pick.value)}/job`)); follow(pick.value); } catch (e) { /* no run this session */ }
  });

  load().catch((e) => showError(scanBox, e));
})();
