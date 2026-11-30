// Valuation list: one row per loan, sortable, filter by property type and CBSA (read-only).
"use strict";
(() => {
  const { api, el, clear, showError, table, badge, fileLinks, money, pct, params, setParams, select, batchRunPicker } = AVM;
  const list = document.getElementById("list");
  const status = document.getElementById("status");
  let runId = null;
  let sort = params().get("sort") || "loan_id";
  let desc = params().get("desc") === "1";

  const cols = [
    { key: "loan_id", label: "Loan", sortable: true, cls: "nowrap",
      fmt: (v) => el("a", { href: `/monitor/${encodeURIComponent(v)}`, title: "Open the loan dashboard" }, v) },
    { key: "property_name", label: "Property", sortable: true, cls: "mid" },
    { key: "property_type", label: "Type", sortable: true },
    { key: "cbsa_code", label: "CBSA", sortable: true },
    { key: "as_of", label: "As of", sortable: true, cls: "nowrap" },
    { key: "status", label: "Status", sortable: true, fmt: (v) => badge(v, "st") },
    { key: "market_rent_source", label: "Market rent", fmt: (v) => v || "\u2014" },
    { key: "value_dcf", label: "DCF", num: true, sortable: true, fmt: money },
    { key: "value_cap", label: "Direct cap", num: true, sortable: true, fmt: money },
    { key: "value_indexed", label: "Indexed", num: true, sortable: true, fmt: money },
    { key: "value_reconciled", label: "Reconciled", num: true, sortable: true, fmt: money },
    { key: "change_pct", label: "Change vs origination", num: true, sortable: true, fmt: (v) => pct(v) },
    { key: "ltv", label: "LTV", num: true, sortable: true, fmt: (v) => pct(v) },
    { key: "n_fail", label: "Fail", num: true, sortable: true },
    { key: "n_warn", label: "Warn", num: true, sortable: true },
    { key: "loan_id", label: "Files", fmt: (v, r) => fileLinks(r) },
  ];

  const typeSel = document.getElementById("f-type");
  const cbsaSel = document.getElementById("f-cbsa");
  const xlsx = document.getElementById("xlsx");
  typeSel.addEventListener("change", () => { setParams({ property_type: typeSel.value }); load(); });
  cbsaSel.addEventListener("change", () => { setParams({ cbsa_code: cbsaSel.value }); load(); });

  async function load() {
    if (!runId) {
      xlsx.classList.add("hidden");
      clear(list).appendChild(el("p", { class: "muted" },
        "No batch valuations yet. Value a loan on ", el("a", { href: "/valuate" }, "Value a loan"),
        ", or run a folder batch on ", el("a", { href: "/batches" }, "Batches"), "."));
      return;
    }
    const qs = new URLSearchParams({ sort, desc: desc ? "true" : "false" });
    if (typeSel.value) qs.set("property_type", typeSel.value);
    if (cbsaSel.value) qs.set("cbsa_code", cbsaSel.value);
    try {
      const d = await api(`/api/runs/${runId}/valuations?${qs}`);
      clear(status);
      xlsx.href = `/api/runs/${runId}/valuations.xlsx?${qs}`;
      xlsx.classList.remove("hidden");
      select("f-type", d.facets.property_types, typeSel.value || params().get("property_type") || "", "all");
      select("f-cbsa", d.facets.cbsa_codes, cbsaSel.value || params().get("cbsa_code") || "", "all");
      const total = d.rows.reduce((a, r) => a + (r.value_reconciled || 0), 0);
      clear(list).append(
        el("p", { class: "muted" }, `${d.rows.length} loans, total reconciled value ${money(total)}`),
        el("p", { class: d.files_note ? "readonly-note" : "hidden" }, d.files_note || ""),
        table(cols, d.rows, {
          sort, desc, kind: "valuations", label: "Valuations", empty: "No loans match these filters.",
          onSort: (key) => { if (sort === key) desc = !desc; else { sort = key; desc = false; } setParams({ sort, desc: desc ? "1" : "" }); load(); },
        }));
    } catch (e) { showError(status, e); }
  }

  batchRunPicker((id) => { runId = id; load(); }).catch((e) => showError(status, e));
})();

