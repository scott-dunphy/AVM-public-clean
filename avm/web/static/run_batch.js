// Run a batch: pick a batch and an as-of date, value every included loan, show the results table.
"use strict";
(() => {
  const { api, el, clear, money, table, badge, showError } = AVM;
  const $ = (id) => document.getElementById(id);
  const bBatch = $("b-batch"), asof = $("asof"), bRun = $("b-run"), bStatus = $("b-status"), bResult = $("b-result");
  let busy = false;

  function refresh() {
    bRun.disabled = busy || !asof.value || !bBatch.value;
    try { localStorage.setItem("avm.asof", asof.value); } catch (e) { /* not remembered */ }
  }

  async function loadBatches() {
    const batches = await api("/api/batches");
    clear(bBatch).appendChild(el("option", { value: "" }, "Choose a batch"));
    for (const b of batches) {
      if (b.label.startsWith("loan_")) continue; // a single loan's own inputs, valued on "Value a loan"
      bBatch.appendChild(el("option", { value: b.label }, b.label));
    }
    refresh();
  }

  function render(d) {
    const counts = Object.entries(d.counts).map(([k, v]) => `${k} ${v}`).join(", ");
    clear(bResult).append(
      el("h3", {}, `Batch ${d.batch} at ${d.as_of}`),
      el("p", { class: "muted" }, `${counts}. Run ${d.run_id}. Checks for each loan are on the Flags page.`),
      table(
        [{ key: "loan_id", label: "Loan", cls: "nowrap" },
         { key: "status", label: "Status", fmt: (v) => badge(v, "st") },
         { key: "value_reconciled", label: "Value", num: true, fmt: money },
         { key: "value_dcf", label: "DCF", num: true, fmt: money },
         { key: "value_cap", label: "Direct cap", num: true, fmt: money },
         { key: "value_indexed", label: "Indexed", num: true, fmt: money },
         { key: "n_fail", label: "Fail", num: true },
         { key: "n_warn", label: "Warn", num: true },
         { key: "workbook_url", label: "Workbook", fmt: (v) => (v ? el("a", { href: v }, "xlsx") : el("span", { class: "muted" }, "none")) }],
        d.loans, { kind: "valuations", label: `Batch ${d.batch} results`, empty: "No loans valued." }),
      el("p", {}, el("a", { href: `/flags?batch=${encodeURIComponent(d.batch)}&run=${d.run_id}` }, "Open the checks for this run")));
  }

  bRun.addEventListener("click", async () => {
    busy = true; refresh();
    clear(bStatus).appendChild(el("div", { class: "msg warn" }, `Valuing batch ${bBatch.value} at ${asof.value}...`));
    try { render(await api("/api/runs/batch", { json: { batch: bBatch.value, as_of: asof.value } })); clear(bStatus); }
    catch (e) { showError(bStatus, e); clear(bResult); }
    finally { busy = false; refresh(); }
  });
  bBatch.addEventListener("change", refresh);
  asof.addEventListener("input", refresh);
  asof.addEventListener("change", refresh);

  try { const saved = localStorage.getItem("avm.asof"); if (saved) asof.value = saved; } catch (e) { /* not remembered */ }
  refresh();
  loadBatches().catch((e) => showError(bStatus, e));
})();
