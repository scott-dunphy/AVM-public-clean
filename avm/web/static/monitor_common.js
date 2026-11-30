// Loan monitor shared helpers: rating badge and inline-SVG charts (no libraries; CSS classes only,
// so the page's Content-Security-Policy holds).
"use strict";
const MON = (() => {
  const { el } = AVM;
  const NS = "http://www.w3.org/2000/svg";

  function ratingBadge(rating, band, title) {
    const cls = band === "high" ? "rate-high" : band === "moderate" ? "rate-moderate" : band === "low" ? "rate-low" : "rate-none";
    return el("span", { class: `rating ${cls}`, title: title || `risk ${band}` }, rating === null || rating === undefined ? "n/r" : String(rating));
  }

  function svg(tag, attrs = {}, text) {
    const n = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) if (v !== null && v !== undefined) n.setAttribute(k, String(v));
    if (text !== undefined) n.textContent = text;
    return n;
  }

  // days since 1970 (a date, or a timestamp "YYYY-MM-DDTHH:MM..." to the minute)
  function dayNum(iso) {
    return Date.UTC(+iso.slice(0, 4), +iso.slice(5, 7) - 1, +(iso.slice(8, 10) || 1),
      +(iso.slice(11, 13) || 0), +(iso.slice(14, 16) || 0)) / 86400000;
  }

  function niceTicks(lo, hi, n = 4) {
    if (lo === hi) { lo -= Math.abs(lo) * 0.1 || 1; hi += Math.abs(hi) * 0.1 || 1; }
    const step0 = (hi - lo) / n;
    const mag = Math.pow(10, Math.floor(Math.log10(step0)));
    const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= step0) || step0;
    const a = Math.floor(lo / step) * step, b = Math.ceil(hi / step) * step;
    const out = [];
    for (let v = a; v <= b + step / 2; v += step) out.push(+v.toPrecision(12));
    return out;
  }

  // series: [{name, cls, points: [{x: "YYYY-MM-DD", y}]}]; fmt formats y values.
  // opts.refLine: { value, label } draws a horizontal dashed reference line.
  function lineChart(title, series, fmt, opts = {}) {
    const W = 640, H = 220, L = 70, R = 12, T = 14, B = 30;
    const pts = series.flatMap((s) => s.points.filter((p) => p.y !== null && p.y !== undefined));
    const fig = el("figure", { class: "chart" }, el("figcaption", {}, title));
    if (pts.length === 0) { fig.appendChild(el("p", { class: "muted" }, opts.empty || "No data yet.")); return fig; }
    const xs = pts.map((p) => dayNum(p.x)), ys = pts.map((p) => p.y);
    if (opts.refLine && opts.refLine.value !== null && opts.refLine.value !== undefined) ys.push(opts.refLine.value);
    let x0 = Math.min(...xs), x1 = Math.max(...xs);
    if (x0 === x1) { x0 -= 30; x1 += 30; }
    const ticks = niceTicks(opts.yMin !== undefined ? Math.min(opts.yMin, ...ys) : Math.min(...ys),
      opts.yMax !== undefined ? Math.max(opts.yMax, ...ys) : Math.max(...ys));
    const y0 = ticks[0], y1 = ticks[ticks.length - 1];
    const sx = (d) => L + (dayNum(d) - x0) / (x1 - x0) * (W - L - R);
    const sy = (v) => T + (1 - (v - y0) / (y1 - y0 || 1)) * (H - T - B);
    const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, class: "chart-svg", role: "img", "aria-label": title });
    for (const t of ticks) {
      root.appendChild(svg("line", { x1: L, x2: W - R, y1: sy(t), y2: sy(t), class: "grid" }));
      root.appendChild(svg("text", { x: L - 6, y: sy(t) + 4, class: "tick", "text-anchor": "end" }, fmt(t)));
    }
    const years = [];
    for (let y = +new Date(x0 * 86400000).getUTCFullYear(); y <= new Date(x1 * 86400000).getUTCFullYear() + 1; y++) years.push(y);
    let yearLines = 0;
    for (const y of years) {
      const d = `${y}-01-01`;
      if (dayNum(d) < x0 || dayNum(d) > x1) continue;
      yearLines++;
      root.appendChild(svg("line", { x1: sx(d), x2: sx(d), y1: T, y2: H - B, class: "grid" }));
      root.appendChild(svg("text", { x: sx(d), y: H - 10, class: "tick", "text-anchor": "middle" }, String(y)));
    }
    if (!yearLines) {
      const sorted = pts.map((p) => p.x).sort();
      const lab = (x) => x.length > 10 && sorted[0].slice(0, 10) === sorted[sorted.length - 1].slice(0, 10)
        ? x.slice(11, 16) : x.slice(0, 10);
      root.appendChild(svg("text", { x: sx(sorted[0]), y: H - 10, class: "tick", "text-anchor": "start" }, lab(sorted[0])));
      if (sorted[sorted.length - 1] !== sorted[0]) {
        root.appendChild(svg("text", { x: sx(sorted[sorted.length - 1]), y: H - 10, class: "tick", "text-anchor": "end" },
          lab(sorted[sorted.length - 1])));
      }
    }
    if (opts.refLine && opts.refLine.value !== null && opts.refLine.value !== undefined) {
      const ry = sy(opts.refLine.value);
      root.appendChild(svg("line", { x1: L, x2: W - R, y1: ry, y2: ry, class: "ref-line" }));
      if (opts.refLine.label) {
        root.appendChild(svg("text", { x: W - R - 2, y: Math.max(T + 10, ry - 4), class: "ref-label", "text-anchor": "end" }, opts.refLine.label));
      }
    }
    for (const s of series) {
      const p = s.points.filter((q) => q.y !== null && q.y !== undefined).sort((a, b) => dayNum(a.x) - dayNum(b.x));
      if (!p.length) continue;
      if (p.length > 1) root.appendChild(svg("polyline", { points: p.map((q) => `${sx(q.x)},${sy(q.y)}`).join(" "), class: `line ${s.cls}` }));
      for (const q of p) {
        const c = svg("circle", { cx: sx(q.x), cy: sy(q.y), r: p.length > 24 ? 2 : 3.5, class: `dot ${s.cls}` });
        c.appendChild(svg("title", {}, `${s.name} ${q.x}: ${fmt(q.y)}`));
        root.appendChild(c);
      }
    }
    fig.appendChild(root);
    if (series.length > 1) {
      fig.appendChild(el("div", { class: "legend" }, series.map((s) => el("span", { class: `key ${s.cls}` }, s.name))));
    }
    return fig;
  }

  // Stacked vertical bar chart for Lease Expiration Wall (with optional prior-roll companion bars & maturity marker).
  // bars: [{ label, total, segments: [{ value, cls, tip }], compareValue?, compareTip? }]
  // legend: [{ name, cls, prior? }]
  function stackedBarChart(title, bars, legend, fmt, opts = {}) {
    const W = 680, H = 250, L = 66, R = 16, T = 26, B = 38;
    const fig = el("figure", { class: "chart" }, el("figcaption", {}, title));
    if (!bars || !bars.length) {
      fig.appendChild(el("p", { class: "muted" }, opts.empty || "No rollover data yet."));
      return fig;
    }
    const vals = bars.flatMap((b) => [b.total || 0, opts.compare && b.compareValue ? b.compareValue : 0]);
    const maxVal = Math.max(...vals, opts.minTop || 0);
    if (maxVal <= 0) {
      fig.appendChild(el("p", { class: "muted" }, opts.empty || "No rollover data yet."));
      return fig;
    }
    const ticks = niceTicks(0, maxVal * 1.12, 4);
    const y0 = 0, y1 = ticks[ticks.length - 1] || maxVal;
    const plotW = W - L - R, plotH = H - T - B;
    const sy = (v) => T + (1 - (v - y0) / (y1 - y0 || 1)) * plotH;
    const baseY = sy(0);
    const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, class: "chart-svg", role: "img", "aria-label": title });

    for (const t of ticks) {
      if (t < 0) continue;
      root.appendChild(svg("line", { x1: L, x2: W - R, y1: sy(t), y2: sy(t), class: "grid" }));
      root.appendChild(svg("text", { x: L - 6, y: sy(t) + 4, class: "tick", "text-anchor": "end" }, fmt(t)));
    }

    const n = bars.length;
    const slotW = plotW / n;
    const groupW = Math.min(48, slotW * 0.72);
    const showCompare = Boolean(opts.compare && bars.some((b) => b.compareValue !== null && b.compareValue !== undefined));

    bars.forEach((b, i) => {
      const cx = L + (i + 0.5) * slotW;
      const gx = cx - groupW / 2;
      const barW = showCompare ? groupW * 0.56 : groupW;
      const priorW = showCompare ? groupW * 0.36 : 0;
      const curX = showCompare ? gx + priorW + groupW * 0.08 : gx;

      if (showCompare && (b.compareValue || 0) > 0) {
        const ph = Math.max(1, baseY - sy(b.compareValue));
        const pr = svg("rect", { x: gx, y: baseY - ph, width: priorW, height: ph, class: "bar-prior" });
        pr.appendChild(svg("title", {}, b.compareTip || `${b.label} (prior): ${fmt(b.compareValue)}`));
        root.appendChild(pr);
      }

      let acc = 0;
      for (const seg of b.segments || []) {
        if (!seg.value || seg.value <= 0) continue;
        const yTop = sy(acc + seg.value);
        const yBot = sy(acc);
        const h = Math.max(1, yBot - yTop);
        const rect = svg("rect", { x: curX, y: yTop, width: barW, height: h, class: seg.cls });
        rect.appendChild(svg("title", {}, seg.tip || `${b.label}: ${fmt(seg.value)}`));
        root.appendChild(rect);
        acc += seg.value;
      }

      if ((b.total || 0) > 0) {
        root.appendChild(svg("text", {
          x: curX + barW / 2, y: Math.max(T + 9, sy(b.total) - 4),
          class: "bar-val", "text-anchor": "middle",
        }, fmt(b.total)));
      }

      // X-axis label (keep short when many columns)
      const lbl = n > 11 && b.label.length > 5 ? b.label.slice(0, 5) : b.label;
      root.appendChild(svg("text", { x: cx, y: H - 14, class: "tick", "text-anchor": "middle" }, lbl));

      if (opts.maturityYear && b.label === opts.maturityYear) {
        const mx = Math.min(W - R - 2, cx + slotW * 0.48);
        root.appendChild(svg("line", { x1: mx, x2: mx, y1: T - 6, y2: baseY, class: "maturity-line" }));
        const anchor = mx > W - 150 ? "end" : "start";
        const tx = anchor === "end" ? mx - 4 : mx + 4;
        root.appendChild(svg("text", { x: tx, y: T - 9, class: "maturity-label", "text-anchor": anchor },
          opts.maturityLabel || `Loan maturity (${opts.maturityYear})`));
      }
    });

    fig.appendChild(root);
    if (legend && legend.length) {
      fig.appendChild(el("div", { class: "legend" }, legend.map((item) =>
        el("span", { class: `key bar-key ${item.prior ? "prior-key" : item.cls}` }, item.name))));
    }
    return fig;
  }

  // Builds the Lease Expiration Wall chart from a rollover object (optional prior-roll shift & loan maturity overlay).
  function rolloverWallChart(title, rollover, opts = {}) {
    const mode = opts.mode || "rent_share"; // "rent_share" | "sf_share" | "rent"
    const isSf = mode === "sf_share";
    const isMoney = mode === "rent";
    const fmt = isMoney ? usdShort : pctShort;
    if (!rollover || !(rollover.by_year || []).length) {
      return stackedBarChart(title, [], [], fmt, { empty: opts.empty || "No lease expiration dates recorded." });
    }
    const shiftBy = new Map((opts.shift || []).map((s) => [s.year, s]));
    const showCompare = Boolean(opts.compare && shiftBy.size);
    const matYear = opts.maturity && /^\d{4}/.test(String(opts.maturity)) ? String(opts.maturity).slice(0, 4) : null;

    // Combine current years with any cleared prior-roll years (when comparing) and the maturity year (so the marker always draws).
    const rowMap = new Map(rollover.by_year.map((r) => [r.year, r]));
    if (showCompare) {
      for (const sh of opts.shift || []) {
        const hadPrior = isMoney ? (sh.prior_rent || 0) > 0 : isSf ? (sh.prior_sf || 0) > 0 : (sh.prior_share || 0) > 0;
        if (hadPrior && !rowMap.has(sh.year)) {
          rowMap.set(sh.year, {
            year: sh.year, rent: 0, share: 0, sf: 0, sf_share: 0, sf_nra_share: 0,
            expired_rent: 0, expired_share: 0, expired_sf: 0, expired_sf_share: 0, expired_sf_nra_share: 0,
            top5_rent: 0, top5_share: 0, bucket: sh.year === "no date" ? "mtm" : "future", tenant_count: 0,
          });
        }
      }
    }
    if (matYear && !rowMap.has(matYear)) {
      rowMap.set(matYear, {
        year: matYear, rent: 0, share: 0, sf: 0, sf_share: 0, sf_nra_share: 0,
        expired_rent: 0, expired_share: 0, expired_sf: 0, expired_sf_share: 0, expired_sf_nra_share: 0,
        top5_rent: 0, top5_share: 0, bucket: "future", tenant_count: 0,
      });
    }

    const rows = [...rowMap.values()].sort((a, b) => {
      const rank = (r) => (r.year === "no date" ? 0 : r.bucket === "expired" ? 1 : 2);
      if (rank(a) !== rank(b)) return rank(a) - rank(b);
      return String(a.year).localeCompare(String(b.year));
    });
    const totalNra = rollover.total_nra || ((rollover.total_sf || 0) + (rollover.vacant_sf || 0));
    const bars = [];
    let hasTop5 = false, hasOther = false, hasMtm = false, hasExp = false, hasVacant = false;

    if (isSf && (rollover.vacant_sf || 0) > 0 && totalNra > 0) {
      hasVacant = true;
      const vShare = rollover.vacant_sf / totalNra;
      bars.push({
        label: "Vacant",
        total: vShare,
        segments: [{ value: vShare, cls: "s5",
          tip: `Vacant: ${Math.round(rollover.vacant_sf).toLocaleString("en-US")} SF (${(vShare * 100).toFixed(1)}% of NRA)` }],
      });
    }

    for (const r of rows) {
      const label = r.year === "no date" ? "MTM" : r.year;
      const sh = shiftBy.get(r.year);
      const val = isMoney ? (r.rent || 0)
        : isSf ? (hasVacant ? (r.sf_nra_share ?? (totalNra > 0 ? (r.sf || 0) / totalNra : 0)) : (r.sf_share || 0))
        : (r.share || 0);
      const priorVal = sh ? (isMoney ? sh.prior_rent
        : isSf ? (hasVacant ? (sh.prior_sf_nra_share ?? sh.prior_sf_share) : sh.prior_sf_share)
        : sh.prior_share) : null;
      const compareTip = sh && priorVal !== null
        ? `${label} (${opts.priorLabel || "prior roll"}): ${isMoney ? usdShort(priorVal) : (priorVal * 100).toFixed(1) + "%"}`
        : null;
      const segments = [];
      if (r.bucket === "mtm") {
        if (val > 0) {
          hasMtm = true;
          segments.push({ value: val, cls: "s3",
            tip: `MTM / undated (${r.tenant_count || 0} tenant(s)): ${isMoney ? usdShort(val) : (val * 100).toFixed(1) + "%"}` });
        }
      } else if (r.bucket === "expired") {
        if (val > 0) {
          hasExp = true;
          segments.push({ value: val, cls: "s4",
            tip: `Expired / holdover ${r.year}: ${isMoney ? usdShort(val) : (val * 100).toFixed(1) + "%"}` });
        }
      } else if (!isSf) {
        const expPart = isMoney ? (r.expired_rent || 0) : (r.expired_share || 0);
        const t5 = isMoney ? (r.top5_rent || 0) : (r.top5_share || 0);
        const oth = Math.max(0, val - expPart - t5);
        if (expPart > 0) {
          hasExp = true;
          segments.push({ value: expPart, cls: "s4",
            tip: `${label} — Expired / holdover: ${isMoney ? usdShort(expPart) : (expPart * 100).toFixed(1) + "%"}` });
        }
        if (t5 > 0) {
          hasTop5 = true;
          segments.push({ value: t5, cls: "s1",
            tip: `${label} — Top 5 tenants: ${isMoney ? usdShort(t5) : (t5 * 100).toFixed(1) + "%"}` });
        }
        if (oth > 0) {
          hasOther = true;
          segments.push({ value: oth, cls: "s2",
            tip: `${label} — Other tenants: ${isMoney ? usdShort(oth) : (oth * 100).toFixed(1) + "%"}` });
        }
      } else {
        const expPart = hasVacant ? (r.expired_sf_nra_share || 0) : (r.expired_sf_share || 0);
        const futPart = Math.max(0, val - expPart);
        if (expPart > 0) {
          hasExp = true;
          segments.push({ value: expPart, cls: "s4",
            tip: `${label} — Expired / holdover: ${(expPart * 100).toFixed(1)}% (${Math.round(r.expired_sf || 0).toLocaleString("en-US")} SF)` });
        }
        if (futPart > 0) {
          hasTop5 = true;
          segments.push({ value: futPart, cls: "s1",
            tip: `${label}: ${(futPart * 100).toFixed(1)}% (${Math.round((r.sf || 0) - (r.expired_sf || 0)).toLocaleString("en-US")} SF)` });
        }
      }
      bars.push({ label, total: val, segments, compareValue: priorVal, compareTip });
    }

    const legend = [];
    if (hasVacant) legend.push({ name: "Vacant", cls: "s5" });
    if (hasExp) legend.push({ name: "Expired / holdover", cls: "s4" });
    if (hasMtm) legend.push({ name: "MTM / no date", cls: "s3" });
    if (isSf) {
      if (hasTop5) legend.push({ name: hasVacant ? "Expiring SF (% of NRA)" : "Expiring SF", cls: "s1" });
    } else {
      if (hasTop5) legend.push({ name: "Top 5 tenants", cls: "s1" });
      if (hasOther) legend.push({ name: "Other tenants", cls: "s2" });
    }
    if (showCompare) legend.push({ name: opts.priorLabel || "Prior roll", prior: true });

    return stackedBarChart(title, bars, legend, fmt, {
      compare: showCompare,
      maturityYear: matYear,
      maturityLabel: opts.maturity ? `Maturity ${String(opts.maturity).slice(0, 7)}` : null,
      empty: opts.empty,
    });
  }

  const usdShort = (v) => {
    const a = Math.abs(v);
    return (v < 0 ? "-" : "") + (a >= 1e6 ? "$" + (a / 1e6).toFixed(a >= 1e7 ? 0 : 1) + "M" : a >= 1e3 ? "$" + (a / 1e3).toFixed(0) + "k" : "$" + a.toFixed(0));
  };
  const pctShort = (v) => (v * 100).toFixed(0) + "%";

  return { ratingBadge, lineChart, stackedBarChart, rolloverWallChart, usdShort, pctShort };
})();
