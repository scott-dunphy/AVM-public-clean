// Assumption library: Excel template download / upload (preview, then save as a new revision) and the revision list.
"use strict";
(() => {
  const { api, el, clear, num, table, showError } = AVM;
  const result = document.getElementById("xlsx-result");
  const form = document.getElementById("xlsx-form");
  const saveBtn = document.getElementById("xlsx-save");
  const revSel = document.getElementById("f-rev");
  const link = document.getElementById("xlsx-download");
  let pending = null; // the request body last previewed

  function savedEditor() { try { return localStorage.getItem("avm.editor") || ""; } catch (e) { return ""; } }
  function rememberEditor(v) { try { localStorage.setItem("avm.editor", v); } catch (e) { /* storage unavailable */ } }

  function syncLink() {
    const rev = revSel.value;
    link.href = "/api/assumptions/template.xlsx" + (rev ? `?revision=${encodeURIComponent(rev)}` : "");
    link.textContent = rev ? `Download Excel template (revision ${rev})` : "Download Excel template (latest)";
  }

  function readBase64(file) {
    return new Promise((resolve, reject) => {
      const r = new FileReader();
      r.onload = () => resolve(String(r.result).split(",", 2)[1] || "");
      r.onerror = () => reject(r.error);
      r.readAsDataURL(file);
    });
  }

  const key = (r) => [r.property_type || "house", r.cbsa_code || "all CBSAs", r.state, r.unit_type, r.quality ? `quality ${r.quality}` : "",
    r.year_index ? `year ${r.year_index}` : ""].filter(Boolean).join(" / ");

  function showDiff(d) {
    clear(result);
    if (d.stale) {
      result.appendChild(el("div", { class: "msg warn", role: "status" },
        `This template was downloaded at revision ${d.based_on_revision}; the library is now at revision ${d.latest_revision}. ` +
        "Only the rows you edited in the sheet are saved; rows left as downloaded keep their current library values."));
    }
    if (d.conflicts && d.conflicts.length) {
      result.appendChild(el("div", { class: "msg error", role: "alert" },
        `${d.conflicts.length} row(s) you edited were also changed in the library since you downloaded the template. ` +
        "Download the latest template and make your change again. Nothing can be saved from this file."));
      const vals = (o) => o ? `${num(o.low)} / ${num(o.base)} / ${num(o.high)} ${o.unit || ""}` : "(new row)";
      result.appendChild(table([
        { key: "field", label: "Field", cls: "mid" },
        { key: "k", label: "Row", cls: "mid", fmt: (v, r) => key(r) },
        { key: "downloaded", label: "Downloaded (low / base / high)", fmt: vals },
        { key: "library_now", label: "Library now", fmt: vals },
        { key: "your_sheet", label: "Your sheet", fmt: vals },
      ], d.conflicts, { kind: "summary", label: "Conflicts" }));
    }
    result.appendChild(el("p", {}, `${d.rows} rows read: ${d.new.length} new, ${d.changed.length} changed, ${d.unchanged} unchanged` +
      (d.not_in_upload ? `; ${d.not_in_upload} library rows not in the file keep their values` : "") + "."));
    if (d.changed.length) {
      const rows = d.changed.flatMap((c) => Object.entries(c.changes).map(([col, v]) =>
        ({ field: c.field, key: key(c), col, from: v.from, to: v.to })));
      result.appendChild(el("h3", {}, "Changed"));
      result.appendChild(table([
        { key: "field", label: "Field", cls: "mid" },
        { key: "key", label: "Row", cls: "mid" },
        { key: "col", label: "Column" },
        { key: "from", label: "Now", num: true, fmt: (v) => typeof v === "number" ? num(v) : (v ?? "") },
        { key: "to", label: "New", num: true, fmt: (v) => typeof v === "number" ? num(v) : (v ?? "") },
      ], rows, { kind: "summary", label: "Changed rows" }));
    }
    if (d.new.length) {
      result.appendChild(el("h3", {}, "New rows"));
      result.appendChild(table([
        { key: "field", label: "Field", cls: "mid" },
        { key: "k", label: "Row", cls: "mid", fmt: (v, r) => key(r) },
        { key: "low", label: "Low", num: true, fmt: num },
        { key: "base", label: "Base", num: true, fmt: num },
        { key: "high", label: "High", num: true, fmt: num },
        { key: "unit", label: "Unit" },
        { key: "as_of", label: "As of", cls: "nowrap" },
      ], d.new, { kind: "summary", label: "New rows" }));
    }
  }

  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    saveBtn.disabled = true;
    pending = null;
    const file = document.getElementById("xlsx-file").files[0];
    if (!file) return;
    const editor = document.getElementById("xlsx-editor").value.trim();
    rememberEditor(editor);
    try {
      const body = { editor, reason: document.getElementById("xlsx-reason").value.trim(), file_name: file.name,
        content_base64: await readBase64(file), dry_run: true };
      const d = await api("/api/assumptions/upload", { json: body });
      showDiff(d);
      if ((d.new.length || d.changed.length) && !(d.conflicts && d.conflicts.length)) { pending = body; saveBtn.disabled = false; }
      else if (d.conflicts && d.conflicts.length) { /* nothing saveable */ }
      else result.appendChild(el("div", { class: "msg ok", role: "status" }, "Nothing to save: every row equals the library."));
    } catch (e) { showError(result, e); }
  });

  saveBtn.addEventListener("click", async () => {
    if (!pending) return;
    saveBtn.disabled = true;
    try {
      const d = await api("/api/assumptions/upload", { json: { ...pending, reason: document.getElementById("xlsx-reason").value.trim(),
        editor: document.getElementById("xlsx-editor").value.trim(), dry_run: false } });
      pending = null;
      clear(result).appendChild(el("div", { class: "msg ok", role: "status" },
        `Saved as library revision ${d.revision}: ${d.created} new, ${d.updated} changed, ${d.unchanged} unchanged. The workbook is kept (${d.kept_as}).`));
      revSel.dispatchEvent(new Event("change"));
      loadRevisions();
    } catch (e) { showError(result, e); saveBtn.disabled = false; }
  });

  async function loadRevisions() {
    try {
      const f = await api("/api/assumptions/facets");
      clear(document.getElementById("revisions")).appendChild(table([
        { key: "revision", label: "Revision", fmt: (v) => `#${v}` },
        { key: "created_at", label: "Saved (UTC)", cls: "nowrap" },
        { key: "kind", label: "Kind" },
        { key: "editor", label: "By" },
        { key: "note", label: "Note", cls: "wide" },
        { key: "source_path", label: "Source file", cls: "path" },
        { key: "dl", label: "", fmt: (v, r) => el("a", { href: `/api/assumptions/template.xlsx?revision=${r.revision}` }, "xlsx") },
      ], f.revisions, { kind: "history", label: "Library revisions" }));
    } catch (e) { showError(document.getElementById("revisions"), e); }
  }

  // a different file after a preview: the earlier preview no longer applies
  document.getElementById("xlsx-file").addEventListener("change", () => { pending = null; saveBtn.disabled = true; clear(result); });
  document.getElementById("xlsx-editor").value = savedEditor();
  revSel.addEventListener("change", syncLink);
  setTimeout(syncLink, 300); // after the main script fills the revision picker
  loadRevisions();
})();
