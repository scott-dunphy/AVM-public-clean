// Rent growth index: template download, upload (dry run, then save as a vintage) and a factor check. Vanilla JS.
"use strict";
(() => {
  const { api, el, clear, table, showError } = AVM;
  const $ = (id) => document.getElementById(id);
  let pending = null; // the request body last previewed

  function readBase64(file) {
    return new Promise((resolve, reject) => {
      const r = new FileReader();
      r.onload = () => resolve(String(r.result).split(",", 2)[1] || "");
      r.onerror = () => reject(r.error);
      r.readAsDataURL(file);
    });
  }

  // A refused upload arrives as {"errors": [...]} in the error detail; show each line.
  function errorLines(e) {
    try {
      const d = JSON.parse(e.message);
      if (d && Array.isArray(d.errors)) return d.errors;
    } catch (x) { /* plain message */ }
    return null;
  }

  function showUploadError(container, e) {
    const lines = errorLines(e);
    if (!lines) return showError(container, e);
    clear(container).appendChild(el("div", { class: "msg error", role: "alert" }, "The file was refused. Nothing was saved:"));
    container.appendChild(el("ul", {}, lines.map((l) => el("li", {}, l))));
  }

  function showPreview(d) {
    const result = clear($("u-result"));
    result.appendChild(el("p", {}, `${d.rows} rows (${d.cbsas} CBSAs, quarters ${d.first_quarter}..${d.last_quarter}) from ${d.file_format}` +
      (d.template_version ? `, template ${d.template_version}` : "") + ". " +
      Object.entries(d.by_property_type).map(([k, v]) => `${k}: ${v}`).join("; ") + "."));
    if (d.conflict) {
      result.appendChild(el("div", { class: "msg error", role: "alert" },
        `Vintage ${d.vintage} is already on file with different rows. Vintages are immutable: use a new vintage label.`));
    } else if (d.already_on_file) {
      result.appendChild(el("div", { class: "msg ok", role: "status" }, `Vintage ${d.vintage} is already on file with these rows; nothing to save.`));
    }
    if (d.warnings && d.warnings.length) {
      result.appendChild(el("h3", {}, "Warnings (saved anyway)"));
      result.appendChild(el("ul", {}, d.warnings.map((w) => el("li", {}, w))));
    }
  }

  $("u-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    $("u-save").disabled = true;
    pending = null;
    const file = $("u-file").files[0];
    if (!file) return;
    try {
      const body = {
        vintage: $("u-vintage").value.trim(), source: $("u-source").value.trim(), file_name: file.name,
        content_base64: await readBase64(file), dry_run: true,
        editor: $("u-editor").value.trim(), reason: $("u-reason").value.trim(),
      };
      const d = await api("/api/rent-index/upload", { json: body });
      showPreview(d);
      if (!d.conflict && !d.already_on_file) { pending = body; $("u-save").disabled = false; }
    } catch (e) { showUploadError($("u-result"), e); }
  });

  $("u-save").addEventListener("click", async () => {
    if (!pending) return;
    $("u-save").disabled = true;
    try {
      const d = await api("/api/rent-index/upload", { json: { ...pending, dry_run: false } });
      pending = null;
      clear($("u-result")).appendChild(el("div", { class: "msg ok", role: "status" },
        `Saved vintage ${d.vintage}: ${d.rows} rows, quarters ${d.first_quarter}..${d.last_quarter}.`));
      loadVintages();
    } catch (e) { showUploadError($("u-result"), e); $("u-save").disabled = false; }
  });

  $("f-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const q = new URLSearchParams({
      property_type: $("f-type").value.trim(), d0: $("f-d0").value, d1: $("f-d1").value,
    });
    const cbsa = $("f-cbsa").value.trim();
    if (cbsa) q.set("cbsa", cbsa);
    if ($("f-ext").value !== "") q.set("extension_rate", $("f-ext").value);
    const result = clear($("f-result"));
    try {
      const g = await api(`/api/rent-index/factor?${q.toString()}`);
      if (g.factor === null) {
        result.appendChild(el("div", { class: "msg warn", role: "status" }, "No factor: no series covers this window."));
      } else {
        // the series actually used (its level and code), not the CBSA asked for; a window with no time elapsed uses none
        const used = g.source ? `, from ${g.source} at ${g.series_level} ${g.series_code}` : "";
        result.appendChild(el("p", {}, `Factor ${g.factor} (exact ${g.factor_exact})${used}: ${g.cut}. ` +
          `Quarters ${g.first_quarter}..${g.last_quarter}; extended ${g.extended_quarters} quarter(s); vintage ${g.vintage}.`));
      }
      if (g.skipped_cuts.length) result.appendChild(el("ul", {}, g.skipped_cuts.map((s) => el("li", {}, `Skipped: ${s}`))));
      if (g.warnings.length) result.appendChild(el("ul", {}, g.warnings.map((w) => el("li", {}, w))));
    } catch (e) { showError(result, e); }
  });

  async function loadVintages() {
    try {
      const d = await api("/api/rent-index");
      const sel = $("t-vintage");
      const keep = sel.value;
      clear(sel).appendChild(el("option", { value: "" }, "(blank)"));
      for (const m of d.vintages) sel.appendChild(el("option", { value: m.vintage }, m.vintage));
      sel.value = keep;
      clear($("vintage-list")).appendChild(d.vintages.length ? table([
        { key: "vintage", label: "Vintage" },
        { key: "rows", label: "Rows", num: true },
        { key: "first_quarter", label: "First quarter", cls: "nowrap" },
        { key: "last_quarter", label: "Last quarter", cls: "nowrap" },
        { key: "source", label: "Source" },
        { key: "imported_at", label: "Saved (UTC)", cls: "nowrap" },
        { key: "editor", label: "By" },
      ], d.vintages, { kind: "summary", label: "Vintages" }) : el("p", { class: "muted" }, "No vintages on file yet."));
    } catch (e) { showError($("vintage-list"), e); }
  }

  function syncTemplateLink() {
    const v = $("t-vintage").value;
    $("t-download").href = "/api/rent-index/template.xlsx" + (v ? `?vintage=${encodeURIComponent(v)}` : "");
    $("t-download").textContent = v ? `Download template prefilled from ${v}` : "Download blank template";
  }
  $("t-vintage").addEventListener("change", syncTemplateLink);

  loadVintages().then(syncTemplateLink);
})();
