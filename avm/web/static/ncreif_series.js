// Assumption library page: NCREIF series (the index approach's data). Vintages on file, Excel download,
// and a manual upload: "Check upload" shows what would change, "Save upload" replaces the vintages in the file.
"use strict";
(() => {
  const { api, el, clear, num, table, showError } = AVM;
  const result = document.getElementById("ncreif-result");
  const vintages = document.getElementById("ncreif-vintages");
  const form = document.getElementById("ncreif-form");
  const saveBtn = document.getElementById("ncreif-save");
  const checkBtn = document.getElementById("ncreif-check");
  const fileInput = document.getElementById("ncreif-file");
  const ERROR_ROWS = 200; // rows of the error list drawn on the page (the count shown is always the full count)
  let pending = null; // the request body last checked, with the stored file's sha256 at that time

  function savedEditor() { try { return localStorage.getItem("avm.editor") || ""; } catch (e) { return ""; } }
  function rememberEditor(v) { try { localStorage.setItem("avm.editor", v); } catch (e) { /* storage unavailable */ } }
  const count = (n) => Number(n || 0).toLocaleString("en-US");

  function readBase64(file) {
    return new Promise((resolve, reject) => {
      const r = new FileReader();
      r.onload = () => resolve(String(r.result).split(",", 2)[1] || "");
      r.onerror = () => reject(r.error);
      r.readAsDataURL(file);
    });
  }

  async function loadVintages() {
    try {
      const d = await api("/api/ncreif/series");
      clear(vintages);
      if (d.error) vintages.appendChild(el("div", { class: "msg error", role: "alert" }, `The stored series cannot be read: ${d.error}`));
      vintages.appendChild(table([
        { key: "vintage", label: "Vintage", cls: "nowrap" },
        { key: "quarters", label: "Quarters", cls: "nowrap", fmt: (v, r) => `${r.first_quarter} to ${r.last_quarter} (${v})` },
        { key: "cuts", label: "Cuts", num: true, fmt: count },
        { key: "rows", label: "Rows", num: true, fmt: count },
        { key: "dl", label: "", fmt: (v, r) => el("a", { href: `/api/ncreif/series.xlsx?vintage=${encodeURIComponent(r.vintage)}` }, "xlsx") },
      ], d.vintages, { kind: "summary", label: "NCREIF vintages on file", empty: "No NCREIF series on file. The index approach is not used until one is uploaded." }));
    } catch (e) { showError(vintages, e); }
  }

  function errorList(errors, total) {
    const box = el("div", {});
    box.appendChild(el("div", { class: "msg error", role: "alert" },
      `${count(total)} problem(s) in the file. Nothing can be saved until every one is fixed.` +
      (total > ERROR_ROWS ? ` The first ${ERROR_ROWS} are listed.` : "")));
    box.appendChild(table([
      { key: "row", label: "Row", num: true, fmt: (v) => v === null || v === undefined ? "file" : String(v) },
      { key: "message", label: "Problem", cls: "wide" },
    ], errors.slice(0, ERROR_ROWS), { kind: "summary", label: "Problems in the upload" }));
    return box;
  }

  // a refused request carries {errors: [{row, message}]} as its detail (JSON text in the Error message)
  function showFailure(e) {
    let detail = null;
    try { detail = JSON.parse(e.message); } catch (x) { detail = null; }
    if (detail && Array.isArray(detail.errors)) clear(result).appendChild(errorList(detail.errors, detail.error_count || detail.errors.length));
    else showError(result, e);
  }

  const cut = (r) => [r.property_subtype || r.property_type, r.geo_level, r.geo_code, `CBSA ${r.cbsa_vintage}`].join(" / ");
  const quarter = (q) => `${Math.floor(q / 10)}Q${q % 10}`;

  function showCheck(d) {
    clear(result);
    if (d.error_count) { result.appendChild(errorList(d.errors, d.error_count)); return; }
    result.appendChild(el("p", {}, `${count(d.rows)} rows read` +
      (d.format === "export" ? " from a NCREIF query-tool export" : "") +
      `: ${count(d.added)} added, ${count(d.changed)} changed, ${count(d.removed)} removed, ${count(d.unchanged)} unchanged. ` +
      `${count(d.kept_rows)} stored rows of other vintages are kept.`));
    if (d.removed) {
      result.appendChild(el("div", { class: "msg warn", role: "status" },
        `${count(d.removed)} stored row(s) of the vintage(s) in this file are not in the file and will be removed when you save. ` +
        "Saving replaces each uploaded vintage in full."));
    }
    result.appendChild(table([
      { key: "vintage", label: "Vintage", cls: "nowrap", fmt: (v, r) => r.new_vintage ? `${v} (new)` : v },
      { key: "quarters", label: "Quarters", cls: "nowrap", fmt: (v, r) => `${r.first_quarter} to ${r.last_quarter} (${v})` },
      { key: "rows", label: "Rows in file", num: true, fmt: count },
      { key: "added", label: "Added", num: true, fmt: count },
      { key: "changed", label: "Changed", num: true, fmt: count },
      { key: "removed", label: "Removed", num: true, fmt: count },
      { key: "unchanged", label: "Unchanged", num: true, fmt: count },
    ], d.vintages, { kind: "summary", label: "Upload by vintage" }));
    if (d.changed_sample.length) {
      const rows = d.changed_sample.flatMap((c) => Object.entries(c.changes).map(([col, v]) =>
        ({ row: c.row, vintage: c.vintage, q: quarter(c.yyyyq), cut: cut(c), col, from: v.from, to: v.to })));
      result.appendChild(el("h3", {}, d.changed > d.changed_sample.length ? `Changed (first ${d.changed_sample.length} of ${count(d.changed)} rows)` : "Changed"));
      const val = (v) => typeof v === "number" ? num(v) : (v ?? "");
      result.appendChild(table([
        { key: "row", label: "Row", num: true },
        { key: "vintage", label: "Vintage", cls: "nowrap" },
        { key: "q", label: "Quarter", cls: "nowrap" },
        { key: "cut", label: "Cut", cls: "mid" },
        { key: "col", label: "Column" },
        { key: "from", label: "Now", num: true, fmt: val },
        { key: "to", label: "New", num: true, fmt: val },
      ], rows, { kind: "summary", label: "Changed rows" }));
    }
    if (d.removed_sample.length) {
      result.appendChild(el("h3", {}, d.removed > d.removed_sample.length ? `Removed (first ${d.removed_sample.length} of ${count(d.removed)} rows)` : "Removed"));
      result.appendChild(table([
        { key: "vintage", label: "Vintage", cls: "nowrap" },
        { key: "yyyyq", label: "Quarter", cls: "nowrap", fmt: quarter },
        { key: "cut", label: "Cut", cls: "mid", fmt: (v, r) => cut(r) },
      ], d.removed_sample, { kind: "summary", label: "Removed rows" }));
    }
    if (!d.can_save) result.appendChild(el("div", { class: "msg ok", role: "status" }, "Nothing to save: every row equals the stored series."));
  }

  function body(file, content, dryRun) {
    const b = { file_name: file.name, content_base64: content, dry_run: dryRun,
      editor: document.getElementById("ncreif-editor").value.trim(), reason: document.getElementById("ncreif-reason").value.trim() };
    const vintage = document.getElementById("ncreif-vintage").value.trim();
    if (vintage) b.vintage = vintage;
    return b;
  }

  function reset() { pending = null; saveBtn.disabled = true; }

  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    reset();
    const file = fileInput.files[0];
    if (!file) return;
    rememberEditor(document.getElementById("ncreif-editor").value.trim());
    checkBtn.disabled = true;
    clear(result).appendChild(el("div", { class: "msg", role: "status" }, "Reading the file. A full series takes a few seconds."));
    try {
      const content = await readBase64(file);
      const d = await api("/api/ncreif/upload", { json: body(file, content, true) });
      showCheck(d);
      if (d.can_save) { pending = { file, content, sha: d.stored_sha256 }; saveBtn.disabled = false; }
    } catch (e) { showFailure(e); }
    checkBtn.disabled = false;
  });

  saveBtn.addEventListener("click", async () => {
    if (!pending) return;
    if (!form.reportValidity()) return;
    const b = body(pending.file, pending.content, false);
    if (!b.editor || b.reason.length < 3) {
      showError(result, new Error("Enter your name and a reason (at least 3 characters) to save."));
      return;
    }
    if (pending.sha) b.expected_sha256 = pending.sha;
    saveBtn.disabled = true;
    try {
      const d = await api("/api/ncreif/upload", { json: b });
      reset();
      clear(result).appendChild(el("div", { class: "msg ok", role: "status" },
        `Saved: ${count(d.added)} added, ${count(d.changed)} changed, ${count(d.removed)} removed. The series now has ${count(d.series_rows)} rows. ` +
        `The uploaded file is kept (${d.kept_as}). New valuations use it from now on.`));
      loadVintages();
    } catch (e) {
      if (e.status === 409) {  // the stored series changed since the check: that check no longer applies
        reset();
        clear(result).appendChild(el("div", { class: "msg error", role: "alert" },
          "The stored NCREIF series changed since this file was checked. Click \u201cCheck upload\u201d again, then save."));
        return;
      }
      showFailure(e); saveBtn.disabled = false;
    }
  });

  // a different file or vintage after a check: the earlier check no longer applies
  fileInput.addEventListener("change", () => { reset(); clear(result); });
  document.getElementById("ncreif-vintage").addEventListener("input", reset);
  document.getElementById("ncreif-editor").value = savedEditor();
  loadVintages();
})();
