// Assumption library grid: filter, edit (new version), version history.
"use strict";
(() => {
  const { api, el, clear, num, text, params, setParams, select, showError, table } = AVM;
  const grid = document.getElementById("grid");
  const status = document.getElementById("status");
  const editor = document.getElementById("editor");
  const historyBox = document.getElementById("history");
  let facets = null;
  let current = null; // last /api/assumptions response

  function savedEditor() { try { return localStorage.getItem("avm.editor") || ""; } catch (e) { return ""; } }
  function rememberEditor(v) { try { localStorage.setItem("avm.editor", v); } catch (e) { /* storage unavailable */ } }

  function filters() {
    return {
      property_type: document.getElementById("f-type").value,
      cbsa_code: document.getElementById("f-cbsa").value,
      field: document.getElementById("f-field").value,
      revision: document.getElementById("f-rev").value,
    };
  }

  async function populateFilters() {
    facets = await api("/api/assumptions/facets");
    const p = params();
    select("f-type", [["__house__", "house default (all types)"], ...facets.property_types], p.get("property_type") || "", "any");
    select("f-cbsa", [["__none__", "not market-specific"], ...facets.cbsa_codes], p.get("cbsa_code") || "", "any");
    select("f-field", facets.fields, p.get("field") || "", "any");
    select("f-rev", facets.revisions.map((r) => [r.revision, `#${r.revision} ${r.kind} by ${r.editor}, ${r.created_at.slice(0, 10)}`]),
      p.get("revision") || "", "latest");
  }

  async function init() {
    try { await populateFilters(); } catch (e) { showError(status, e); return; }
    for (const id of ["f-type", "f-cbsa", "f-field", "f-rev"]) {
      document.getElementById(id).addEventListener("change", () => { setParams(filters()); load(); });
    }
    document.getElementById("new-row").addEventListener("click", () => openNew());
    load();
  }

  async function refresh(message) {
    try { await populateFilters(); await load(); } catch (e) { showError(status, e); return; }
    status.appendChild(el("div", { class: "msg ok", role: "status" }, message));
  }

  async function load() {
    const f = filters();
    const qs = new URLSearchParams(Object.entries(f).filter(([, v]) => v !== "")).toString();
    try {
      current = await api("/api/assumptions" + (qs ? "?" + qs : ""));
    } catch (e) { showError(status, e); return; }
    clear(status);
    if (!current.editable) {
      status.appendChild(el("p", { class: "readonly-note" },
        `Showing the library as of revision ${current.revision} (read-only). Choose "latest" to edit.`));
    }
    document.getElementById("new-row").disabled = !current.editable;
    render();
  }

  function render() {
    const cols = [
      { key: "field", label: "Field", cls: "label" },
      { key: "property_type", label: "Type", fmt: (v) => v || "house" },
      { key: "cbsa_code", label: "CBSA", fmt: (v) => v || "all" },
      { key: "state", label: "State" },
      { key: "unit_type", label: "Unit type" },
      { key: "quality", label: "Quality row" },
      { key: "year_index", label: "Year" },
      { key: "low", label: "Low", num: true, fmt: num },
      { key: "base", label: "Base", num: true, fmt: num },
      { key: "high", label: "High", num: true, fmt: num },
      { key: "unit", label: "Unit" },
      { key: "direction", label: "Quality direction", fmt: (v) => (v || "").replace("_", " ") },
      { key: "source", label: "Source", cls: "wide" },
      { key: "as_of", label: "As of", cls: "nowrap" },
      { key: "source_quality", label: "Source quality" },
      { key: "version", label: "Version", fmt: (v, r) => (r.version === r.latest_version ? `v${v}` : `v${v} (latest v${r.latest_version})`) },
      { key: "cell_id", label: "", fmt: (v, r) => el("span", {},
          current.editable ? el("button", { class: "link", type: "button", onclick: () => openEdit(r) }, "Edit") : "",
          el("button", { class: "link", type: "button", onclick: () => openHistory(r.cell_id) }, "History")) },
    ];
    clear(grid).appendChild(el("p", { class: "muted" }, `${current.rows.length} rows`));
    grid.appendChild(table(cols, current.rows, { kind: "grid", label: "Assumption grid (scrolls sideways; Field stays pinned)", empty: "No library rows match these filters." }));
  }

  function field(label, name, value, attrs = {}) {
    return el("label", { class: attrs.wide ? "wide" : null }, label,
      el("input", { name, value: value === null || value === undefined ? "" : String(value), ...attrs.input }));
  }

  function numOrNull(v) { return v.trim() === "" ? null : Number(v); }
  // a plain number only: "1,250" or "6%" is NaN, which JSON sends as null and the server would drop silently
  function badNumbers(fd, keys) {
    return keys.filter((k) => { const v = numOrNull(fd.get(k)); return v !== null && !Number.isFinite(v); });
  }
  // today on the person's clock (toISOString() is UTC: in the US evening it is already tomorrow)
  function localDate(d = new Date()) {
    const p = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
  }

  function openEdit(r) {
    clear(historyBox).classList.add("hidden");
    clear(editor).classList.remove("hidden");
    const key = `${r.property_type || "house"} / ${r.cbsa_code || "all CBSAs"} / ${r.field}` +
      (r.unit_type ? ` / ${r.unit_type}` : "") + (r.year_index ? ` / year ${r.year_index}` : "") +
      (r.quality ? ` / quality ${r.quality}` : "");
    const msg = el("div");
    const form = el("form", { class: "edit" },
      field("Low", "low", r.low, { input: { inputmode: "decimal" } }),
      field("Base", "base", r.base, { input: { inputmode: "decimal", required: true } }),
      field("High", "high", r.high, { input: { inputmode: "decimal" } }),
      field("Unit", "unit", r.unit, { input: { required: true } }),
      field("As of", "as_of", r.as_of, { input: { type: "date", required: true } }),
      field("Source quality (1-5)", "source_quality", r.source_quality, { input: { type: "number", min: 1, max: 5, required: true } }),
      field("Source", "source", r.source, { wide: true, input: { required: true } }),
      field("Notes", "notes", r.notes, { wide: true }),
      field("Your name", "editor", savedEditor(), { input: { required: true, autocomplete: "name" } }),
      field("Reason for the change", "reason", "", { wide: true, input: { required: true, minlength: 3 } }),
      el("div", { class: "actions" },
        el("button", { class: "primary", type: "submit" }, `Save as version ${r.latest_version + 1}`),
        el("button", { type: "button", onclick: () => clear(editor).classList.add("hidden") }, "Cancel")),
    );
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const fd = new FormData(form);
      const bad = badNumbers(fd, ["low", "base", "high"]);
      if (bad.length) { showError(msg, new Error(`${bad.join(", ")}: enter a plain number (no commas, % or text)`)); return; }
      const body = { editor: fd.get("editor").trim(), reason: fd.get("reason").trim(), expected_version: r.latest_version, clear: [] };
      for (const k of ["low", "high"]) { const v = numOrNull(fd.get(k)); if (v === null) body.clear.push(k); else body[k] = v; }
      body.base = Number(fd.get("base"));
      body.unit = fd.get("unit").trim();
      body.as_of = fd.get("as_of");
      body.source_quality = Number(fd.get("source_quality"));
      body.source = fd.get("source").trim();
      const notes = fd.get("notes").trim();
      if (notes === "") body.clear.push("notes"); else body.notes = notes;
      rememberEditor(body.editor);
      try {
        const res = await api(`/api/assumptions/${r.cell_id}/versions`, { json: body });
        clear(editor).classList.add("hidden");
        await refresh(`Saved version ${res.version} (library revision ${res.revision}).`);
      } catch (e) { showError(msg, e); }
    });
    editor.append(el("h2", {}, "Edit: " + key), msg, form);
    editor.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function openNew() {
    clear(historyBox).classList.add("hidden");
    clear(editor).classList.remove("hidden");
    const f = filters();
    const msg = el("div");
    const typeSel = el("select", { name: "property_type" }, el("option", { value: "" }, "house default (all types)"),
      ...["office", "multifamily", "self_storage", "seniors", "industrial", "retail", "mall", "data_center", "other"].map(
        (t) => el("option", { value: t, selected: f.property_type === t ? true : null }, t)));
    const fieldSel = el("select", { name: "field", required: true }, ...facets.catalog_fields.map((x) => el("option", { value: x }, x)));
    const form = el("form", { class: "edit" },
      el("label", {}, "Property type", typeSel),
      field("CBSA code (5 digits)", "cbsa_code", f.cbsa_code && f.cbsa_code !== "__none__" ? f.cbsa_code : "", { input: { pattern: "\\d{5}", inputmode: "numeric" } }),
      field("State (2 letters)", "state", "", { input: { pattern: "[A-Z]{2}" } }),
      field("Subtype", "subtype", ""),
      field("Unit type", "unit_type", ""),
      field("Quality row (1-5)", "quality", "", { input: { type: "number", min: 1, max: 5 } }),
      el("label", {}, "Field", fieldSel),
      field("Year index", "year_index", "", { input: { type: "number", min: 1 } }),
      field("Low", "low", "", { input: { inputmode: "decimal" } }),
      field("Base", "base", "", { input: { inputmode: "decimal", required: true } }),
      field("High", "high", "", { input: { inputmode: "decimal" } }),
      field("Unit", "unit", "rate", { input: { required: true } }),
      field("As of", "as_of", localDate(), { input: { type: "date", required: true } }),
      field("Source quality (1-5)", "source_quality", "3", { input: { type: "number", min: 1, max: 5, required: true } }),
      field("Source", "source", "", { wide: true, input: { required: true } }),
      field("Notes", "notes", "", { wide: true }),
      field("Your name", "editor", savedEditor(), { input: { required: true } }),
      field("Reason", "reason", "", { wide: true, input: { required: true, minlength: 3 } }),
      el("div", { class: "actions" },
        el("button", { class: "primary", type: "submit" }, "Create row"),
        el("button", { type: "button", onclick: () => clear(editor).classList.add("hidden") }, "Cancel")),
    );
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const fd = new FormData(form);
      const s = (k) => { const v = (fd.get(k) || "").trim(); return v === "" ? null : v; };
      const n = (k) => { const v = s(k); return v === null ? null : Number(v); };
      const bad = badNumbers(fd, ["quality", "year_index", "low", "base", "high", "source_quality"]);
      if (bad.length) { showError(msg, new Error(`${bad.join(", ")}: enter a plain number (no commas, % or text)`)); return; }
      const body = {
        editor: s("editor") || "", reason: s("reason") || "",
        property_type: s("property_type"), subtype: s("subtype"), cbsa_code: s("cbsa_code"), state: s("state"),
        unit_type: s("unit_type"), quality: n("quality"), field: s("field"), year_index: n("year_index"),
        low: n("low"), base: n("base"), high: n("high"), unit: s("unit"), source: s("source") || "",
        as_of: s("as_of"), source_quality: n("source_quality"), notes: s("notes"),
      };
      rememberEditor(body.editor);
      try {
        const res = await api("/api/assumptions", { json: body });
        clear(editor).classList.add("hidden");
        await refresh(`Created row ${res.cell_id} (library revision ${res.revision}).`);
      } catch (e) { showError(msg, e); }
    });
    editor.append(el("h2", {}, "New library row"), msg, form);
  }

  async function openHistory(cellId) {
    clear(editor).classList.add("hidden");
    clear(historyBox).classList.remove("hidden");
    try {
      const h = await api(`/api/assumptions/${cellId}/history`);
      const c = h.cell;
      historyBox.append(
        el("h2", {}, `History: ${c.property_type || "house"} / ${c.cbsa_code || "all CBSAs"} / ${c.field}` +
          (c.unit_type ? ` / ${c.unit_type}` : "") + (c.year_index ? ` / year ${c.year_index}` : "")),
        el("p", { class: "muted" }, `Quality direction: ${(c.direction || "none").replace("_", " ")}. Versions are never changed.`),
        table([
          { key: "version", label: "Version", fmt: (v) => `v${v}` },
          { key: "revision", label: "Revision", fmt: (v) => `#${v}` },
          { key: "low", label: "Low", num: true, fmt: num },
          { key: "base", label: "Base", num: true, fmt: num },
          { key: "high", label: "High", num: true, fmt: num },
          { key: "unit", label: "Unit" },
          { key: "source", label: "Source", cls: "wide" },
          { key: "as_of", label: "As of", cls: "nowrap" },
          { key: "source_quality", label: "Source quality" },
          { key: "editor", label: "Editor" },
          { key: "created_at", label: "Saved (UTC)", cls: "nowrap" },
          { key: "reason", label: "Reason", cls: "wide", fmt: text },
        ], h.versions, { kind: "history", label: "Version history" }),
        el("p", {}, el("button", { type: "button", onclick: () => clear(historyBox).classList.add("hidden") }, "Close")),
      );
      historyBox.scrollIntoView({ behavior: "smooth", block: "start" });
    } catch (e) { showError(historyBox, e); }
  }

  init();
})();
