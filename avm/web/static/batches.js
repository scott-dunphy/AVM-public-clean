// Batch list (read-only).
"use strict";
(async () => {
  const { api, el, clear, showError, table, badge } = AVM;
  const list = document.getElementById("list");
  try {
    const batches = await api("/api/batches");
    const counts = (c) => {
      const keys = Object.keys(c || {}).sort();
      return keys.length ? el("span", {}, keys.map((k) => [badge(k, "st"), ` ${c[k]} `])) : el("span", { class: "muted" }, "no runs");
    };
    const isSingle = (b) => b.label.startsWith("loan_");
    const cols = [
      { key: "label", label: "Batch", fmt: (v) => el("a", { href: `/batches/${encodeURIComponent(v)}` }, v) },
      { key: "as_of", label: "As of" },
      { key: "n_runs", label: "Runs", num: true },
      { key: "latest_counts", label: "Latest run status", fmt: counts },
      { key: "label", label: "Reports", fmt: (v, r) => r.latest_run_id ? el("span", {},
          el("a", { href: `/valuations?batch=${encodeURIComponent(v)}&run=${r.latest_run_id}` }, "valuations"), " ",
          el("a", { href: `/flags?batch=${encodeURIComponent(v)}&run=${r.latest_run_id}` }, "flags")) : "" },
    ];
    clear(list).appendChild(table(cols, batches.filter((b) => !isSingle(b)),
      { kind: "batches", label: "Batches", empty: "No batch runs yet. Configure a folder batch above or value a single loan on Value a loan." }));
    const singles = batches.filter(isSingle);
    if (singles.length) {
      list.append(el("h2", {}, "Single loans"),
        el("p", { class: "muted" }, "Inputs kept for loans valued one at a time on Value a loan."),
        table(cols, singles, { kind: "batches", label: "Single-loan inputs" }));
    }
  } catch (e) { showError(document.getElementById("status"), e); }
})();
