// Flags report per batch run (read-only).
"use strict";
(() => {
  const { api, el, clear, showError, table, badge, num, params, setParams, select, batchRunPicker } = AVM;
  const status = document.getElementById("status");
  let runId = null;
  const sev = select("f-sev", [["fail", "fail"], ["warn", "warn"], ["info", "info"]], params().get("severity") || "", "all");
  sev.addEventListener("change", () => { setParams({ severity: sev.value }); load(); });

  async function load() {
    if (!runId) { clear(document.getElementById("list")).appendChild(el("p", {}, "No batches indexed yet.")); return; }
    try {
      const d = await api(`/api/runs/${runId}/flags${sev.value ? "?severity=" + sev.value : ""}`);
      clear(status);
      clear(document.getElementById("summary")).appendChild(table([
        { key: "rule_code", label: "Rule" },
        { key: "severity", label: "Severity", fmt: (v) => badge(v, "sev") },
        { key: "n_flags", label: "Flags", num: true },
        { key: "n_loans", label: "Loans", num: true },
      ], d.summary, { kind: "summary", label: "Flags by rule", empty: "No flags in this run." }));
      clear(document.getElementById("list")).appendChild(table([
        { key: "loan_id", label: "Loan", cls: "nowrap",
          fmt: (v) => el("a", { href: `/monitor/${encodeURIComponent(v)}`, title: "Open the loan dashboard" }, v) },
        { key: "severity", label: "Severity", fmt: (v) => badge(v, "sev") },
        { key: "rule_code", label: "Rule" },
        { key: "message", label: "Message", cls: "wide" },
        { key: "field", label: "Field" },
        { key: "observed", label: "Observed", num: true, fmt: num },
        { key: "threshold", label: "Threshold", num: true, fmt: num },
        { key: "source_file", label: "Source file", cls: "path" },
        { key: "locator", label: "Locator" },
      ], d.flags, { kind: "flags", label: "All flags", empty: "No flags match." }));
    } catch (e) { showError(status, e); }
  }

  batchRunPicker((id) => { runId = id; load(); }).catch((e) => showError(status, e));
})();
