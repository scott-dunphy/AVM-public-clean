// Run detail: status counts, flags per loan, links to workbook and JSON (read-only).
"use strict";
(async () => {
  const { api, el, clear, showError, table, badge, fileLinks, fileState, params, setParams, select, num, money } = AVM;
  const label = decodeURIComponent(window.location.pathname.split("/").filter(Boolean)[1] || "");
  const status = document.getElementById("status");
  const loanFlags = document.getElementById("loan-flags");
  document.getElementById("title").textContent = `Batch ${label}`;

  let info;
  try { info = await api(`/api/batches/${encodeURIComponent(label)}`); } catch (e) { showError(status, e); return; }
  if (!info.runs.length) { status.appendChild(el("p", {}, "This batch has no runs.")); return; }
  const want = params().get("run") || String(info.runs[0].id);
  const rsel = select("run", info.runs.map((r, i) => [r.id, `run ${r.id}${i === 0 ? " (latest)" : ""}`]), want);
  rsel.addEventListener("change", () => { setParams({ run: rsel.value }); load(Number(rsel.value)); });
  load(Number(want));

  async function load(runId) {
    clear(status);
    clear(loanFlags).classList.add("hidden");
    let d, vals;
    try {
      [d, vals] = await Promise.all([api(`/api/runs/${runId}`), api(`/api/runs/${runId}/valuations`)]);
    } catch (e) { showError(status, e); return; }
    const byLoan = Object.fromEntries(vals.rows.map((r) => [r.loan_id, r]));
    const v = (k) => (x, r) => money((byLoan[r.loan_id] || {})[k]);
    const run = d.run;
    const lib = run.library_revision
      ? el("a", { href: `/assumptions?revision=${run.library_revision}` },
          `revision ${run.library_revision}${run.library_revision_source === "inferred" ? " (inferred at indexing)" : ""}`)
      : el("span", { class: "muted" }, "not recorded");
    clear(document.getElementById("meta")).appendChild(el("div", { class: "panel meta" },
      el("div", {}, `Started: ${run.started_at || "n/a"}  Finished: ${run.finished_at || "n/a"}`),
      el("div", {}, `Code version: ${run.code_version || "n/a"}  Config hash: ${(run.config_hash || "n/a").slice(0, 12)}`),
      el("div", {}, "Assumption library used: ", lib),
      el("div", {}, "Reports: ",
        el("a", { href: `/valuations?batch=${encodeURIComponent(label)}&run=${run.id}` }, "valuations"), " ",
        el("a", { href: `/flags?batch=${encodeURIComponent(label)}&run=${run.id}` }, "flags report")),
      el("div", { class: "muted" }, `Source: ${run.valuations_path || ""} sha256 ${(run.valuations_sha256 || "").slice(0, 12)}`),
    ));
    const cards = clear(document.getElementById("counts"));
    cards.appendChild(el("div", { class: "card" }, el("div", { class: "n" }, String(run.n_loans)), el("div", { class: "l" }, "loans")));
    for (const [k, v] of Object.entries(run.counts).sort()) {
      cards.appendChild(el("div", { class: "card" }, el("div", { class: "n" }, String(v)), el("div", { class: "l" }, badge(k, "st"))));
    }
    for (const s of ["fail", "warn", "info"]) {
      cards.appendChild(el("div", { class: "card" }, el("div", { class: "n" }, String(run.flag_counts[s] || 0)),
        el("div", { class: "l" }, badge(s, "sev"), " flags")));
    }
    clear(document.getElementById("loans")).appendChild(table([
      { key: "loan_id", label: "Loan", cls: "nowrap",
        fmt: (x) => el("a", { href: `/monitor/${encodeURIComponent(x)}`, title: "Open the loan dashboard" }, x) },
      { key: "property_type", label: "Type" },
      { key: "status", label: "Status", fmt: (x) => badge(x, "st") },
      { key: "value_dcf", label: "DCF", num: true, fmt: v("value_dcf") },
      { key: "value_cap", label: "Direct cap", num: true, fmt: v("value_cap") },
      { key: "value_indexed", label: "Indexed", num: true, fmt: v("value_indexed") },
      { key: "value_reconciled", label: "Reconciled", num: true, fmt: v("value_reconciled") },
      { key: "loan_id", label: "Checks", fmt: (x) => el("button", { class: "link", type: "button", onclick: () => showFlags(runId, x) }, "show") },
      { key: "n_fail", label: "Fail", num: true, fmt: num },
      { key: "n_warn", label: "Warn", num: true, fmt: num },
      { key: "n_info", label: "Info", num: true, fmt: num },
      { key: "loan_id", label: "Files", fmt: (v, r) => fileLinks(r) },
    ], d.loans, { kind: "loans", label: "Loans", empty: "No loans in this run." }));

    const note = clear(document.getElementById("files-note"));
    if (!d.files_pinned && d.files_note) note.appendChild(el("p", { class: "readonly-note" }, d.files_note));
    const changed = (d.files || []).filter((f) => f.state !== "ok").length;
    if (changed) note.appendChild(el("p", { class: "msg warn", role: "status" },
      `${changed} file${changed === 1 ? "" : "s"} recorded for this run changed or no longer present; those links are disabled.`));
    clear(document.getElementById("files")).appendChild(table([
      { key: "path", label: "Path", cls: "path" },
      { key: "kind", label: "Kind" },
      { key: "loan_id", label: "Loan" },
      { key: "sha256_short", label: "sha256 (recorded)", cls: "nowrap mono", fmt: (v, r) => el("span", { title: r.sha256 }, v) },
      { key: "size", label: "Size", num: true, fmt: num },
      { key: "state", label: "State", fmt: (v, r) => fileState(r) },
      { key: "current_sha256_short", label: "sha256 (now)", cls: "nowrap mono", fmt: (v, r) => (r.state === "changed" ? el("span", { title: r.current_sha256 }, v) : "") },
    ], d.files || [], { kind: "files", label: "Files recorded for this run",
      empty: d.files_pinned ? "No files recorded." : "Not recorded for this run (indexed from the output folder only)." }));
  }

  async function showFlags(runId, loanId) {
    clear(loanFlags).classList.remove("hidden");
    try {
      const d = await api(`/api/runs/${runId}/flags?loan_id=${encodeURIComponent(loanId)}`);
      loanFlags.append(el("h2", {}, `Flags for ${loanId}`), table([
        { key: "severity", label: "Severity", fmt: (v) => badge(v, "sev") },
        { key: "rule_code", label: "Rule" },
        { key: "message", label: "Message", cls: "wide" },
        { key: "field", label: "Field" },
        { key: "observed", label: "Observed", num: true, fmt: num },
        { key: "threshold", label: "Threshold", num: true, fmt: num },
        { key: "locator", label: "Locator" },
      ], d.flags, { kind: "flags", label: `Flags for ${loanId}`, empty: "No flags for this loan." }));
      loanFlags.scrollIntoView({ behavior: "smooth", block: "start" });
    } catch (e) { showError(loanFlags, e); }
  }
})();
