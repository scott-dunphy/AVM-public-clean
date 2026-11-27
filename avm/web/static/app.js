// AVM admin: shared helpers. Vanilla JS, no dependencies. All data is written with textContent.
"use strict";

const AVM = (() => {
  async function api(url, opts = {}) {
    const init = { headers: { Accept: "application/json" }, ...opts };
    if (opts.json !== undefined) {
      init.method = init.method || "POST";
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(opts.json);
      delete init.json;
    }
    const res = await fetch(url, init);
    let body = null;
    try { body = await res.json(); } catch (e) { body = null; }
    if (!res.ok) {
      const detail = body && body.detail ? (typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail)) : res.statusText;
      const err = new Error(detail);
      err.status = res.status;
      throw err;
    }
    return body;
  }

  // el("a", {href: "/x", class: "y"}, "text", child...)
  function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === "class") node.className = v;
      else if (k === "text") node.textContent = v;
      else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2), v);
      else node.setAttribute(k, v === true ? "" : String(v));
    }
    for (const c of children.flat(Infinity)) {
      if (c === null || c === undefined || c === false) continue;
      node.appendChild(typeof c === "string" || typeof c === "number" ? document.createTextNode(String(c)) : c);
    }
    return node;
  }

  function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); return node; }

  const usd0 = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 });
  function money(v) { return v === null || v === undefined || v === "" ? "" : usd0.format(Number(v)); }
  function pct(v, d = 1) { return v === null || v === undefined || v === "" ? "" : (Number(v) * 100).toFixed(d) + "%"; }
  function num(v) {
    if (v === null || v === undefined || v === "") return "";
    const n = Number(v);
    return Math.abs(n) >= 1000 ? n.toLocaleString("en-US", { maximumFractionDigits: 2 }) : String(+n.toPrecision(10));
  }
  function text(v) { return v === null || v === undefined ? "" : String(v); }

  function badge(value, prefix) {
    return value ? el("span", { class: `badge ${prefix}-${value}` }, value) : "";
  }

  // columns: [{key, label, fmt?, num?, sortable?, cls?}]; rows: objects.
  // Returns the <table> inside a .table-wrap region that scrolls sideways on its own, so a wide
  // table never widens the page. opts.kind adds a modifier ("grid" pins the first column).
  function table(columns, rows, opts = {}) {
    const thead = el("thead", {}, el("tr", {}, columns.map((c) => {
      const cls = [c.num ? "num" : "", c.cls || "", opts.onSort && c.sortable ? "" : "nosort"].join(" ").trim() || null;
      if (opts.onSort && c.sortable) {
        const state = opts.sort === c.key ? (opts.desc ? "descending" : "ascending") : null;
        return el("th", { class: cls, scope: "col" },
          el("button", { class: "sort", type: "button", "aria-sort": state, onclick: () => opts.onSort(c.key) }, c.label));
      }
      return el("th", { class: cls, scope: "col" }, c.label);
    })));
    const tbody = el("tbody");
    if (!rows.length) {
      tbody.appendChild(el("tr", {}, el("td", { class: "empty", colspan: columns.length }, opts.empty || "Nothing to show.")));
    }
    for (const r of rows) {
      const tr = el("tr", opts.rowAttrs ? opts.rowAttrs(r) : {});
      for (const c of columns) {
        const v = c.fmt ? c.fmt(r[c.key], r) : text(r[c.key]);
        const cls = [c.num ? "num" : "", c.cls || ""].join(" ").trim() || null;
        tr.appendChild(el("td", { class: cls }, v));
      }
      tbody.appendChild(tr);
    }
    const kind = opts.kind ? `t-${opts.kind}` : null;
    return el("div", { class: "table-wrap" + (kind ? ` ${kind}-wrap` : ""), role: "region", tabindex: "0",
      "aria-label": opts.label || "Table (scrolls sideways)" }, el("table", { class: kind }, thead, tbody));
  }

  function params() { return new URLSearchParams(window.location.search); }

  function setParams(obj) {
    const p = params();
    for (const [k, v] of Object.entries(obj)) {
      if (v === null || v === undefined || v === "") p.delete(k); else p.set(k, v);
    }
    const qs = p.toString();
    history.replaceState(null, "", window.location.pathname + (qs ? "?" + qs : ""));
  }

  function select(id, options, value, placeholder) {
    const s = document.getElementById(id);
    clear(s);
    if (placeholder !== undefined) s.appendChild(el("option", { value: "" }, placeholder));
    for (const o of options) {
      const [v, label] = Array.isArray(o) ? o : [o, o];
      s.appendChild(el("option", { value: v, selected: String(v) === String(value) ? true : null }, label));
    }
    return s;
  }

  function showError(container, err) {
    clear(container).appendChild(el("div", { class: "msg error", role: "alert" }, String(err.message || err)));
  }

  // Links open the file recorded for the run. When the file at that path has changed or is gone,
  // the label is shown without a link, next to the warning text, so nothing opens silently.
  function fileLinks(r) {
    const out = [];
    const add = (node) => { if (out.length) out.push(" "); out.push(node); };
    for (const [name, label, extra] of [["workbook", "xlsx", {}], ["json", "json", { target: "_blank", rel: "noopener" }]]) {
      const url = r[`${name}_url`];
      const warning = r[`${name}_warning`];
      if (url) add(el("a", { href: url, title: r[`${name}_path`] || null, ...extra }, label));
      else if (warning) add(el("span", { class: "file-warn", title: r[`${name}_path`] || null }, `${label}: ${warning}`));
    }
    return out.length ? el("span", {}, out) : el("span", { class: "muted" }, "none");
  }

  function fileState(f) {
    return f.state === "ok" ? el("span", { class: "badge st-OK" }, "ok") : el("span", { class: "file-warn" }, f.message || f.state);
  }

  // Batch + run pickers shared by the valuation and flags pages. Calls onChange(runId, label).
  async function batchRunPicker(onChange) {
    const batches = await api("/api/batches");
    const p = params();
    let label = p.get("batch") || (batches[0] && batches[0].label) || "";
    if (!batches.length) { onChange(null, null); return; }
    const bsel = select("batch", batches.map((b) => b.label), label);
    const rsel = document.getElementById("run");
    async function loadRuns(keepRun) {
      const info = await api(`/api/batches/${encodeURIComponent(label)}`);
      const runs = info.runs;
      const want = keepRun && p.get("run") ? p.get("run") : (runs[0] ? String(runs[0].id) : "");
      select("run", runs.map((r, i) => [r.id, `run ${r.id}${i === 0 ? " (latest)" : ""}`]), want);
      setParams({ batch: label, run: want });
      onChange(want ? Number(want) : null, label);
    }
    bsel.addEventListener("change", () => { label = bsel.value; loadRuns(false); });
    rsel.addEventListener("change", () => { setParams({ run: rsel.value }); onChange(Number(rsel.value), label); });
    await loadRuns(true);
  }

  return { api, el, clear, money, pct, num, text, badge, table, params, setParams, select, showError, fileLinks, fileState, batchRunPicker };
})();
