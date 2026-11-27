// Loan monitor shared helpers: rating badge and small inline-SVG line charts (no libraries; CSS classes only,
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
    const d = Date.UTC(+iso.slice(0, 4), +iso.slice(5, 7) - 1, +(iso.slice(8, 10) || 1),
      +(iso.slice(11, 13) || 0), +(iso.slice(14, 16) || 0)) / 86400000;
    return d;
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

  // series: [{name, cls, points: [{x: "YYYY-MM-DD", y}]}]; fmt formats y values. Returns a <figure>.
  function lineChart(title, series, fmt, opts = {}) {
    const W = 640, H = 220, L = 70, R = 12, T = 12, B = 30;
    const pts = series.flatMap((s) => s.points.filter((p) => p.y !== null && p.y !== undefined));
    const fig = el("figure", { class: "chart" }, el("figcaption", {}, title));
    if (pts.length === 0) { fig.appendChild(el("p", { class: "muted" }, opts.empty || "No data yet.")); return fig; }
    const xs = pts.map((p) => dayNum(p.x)), ys = pts.map((p) => p.y);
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
    if (!yearLines) { // a short span: label the first and last point instead
      const sorted = pts.map((p) => p.x).sort();
      const lab = (x) => x.length > 10 && sorted[0].slice(0, 10) === sorted[sorted.length - 1].slice(0, 10)
        ? x.slice(11, 16) : x.slice(0, 10);
      root.appendChild(svg("text", { x: sx(sorted[0]), y: H - 10, class: "tick", "text-anchor": "start" }, lab(sorted[0])));
      if (sorted[sorted.length - 1] !== sorted[0]) {
        root.appendChild(svg("text", { x: sx(sorted[sorted.length - 1]), y: H - 10, class: "tick", "text-anchor": "end" },
          lab(sorted[sorted.length - 1])));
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

  const usdShort = (v) => {
    const a = Math.abs(v);
    return (v < 0 ? "-" : "") + (a >= 1e6 ? "$" + (a / 1e6).toFixed(a >= 1e7 ? 0 : 1) + "M" : a >= 1e3 ? "$" + (a / 1e3).toFixed(0) + "k" : "$" + a.toFixed(0));
  };
  const pctShort = (v) => (v * 100).toFixed(0) + "%";

  return { ratingBadge, lineChart, usdShort, pctShort };
})();
