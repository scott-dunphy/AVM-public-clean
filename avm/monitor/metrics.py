"""Loan monitoring: NOI, revenue, expenses, occupancy and rent over time, material-change flags and a 1-10 risk
rating (2026-11-22, user).

Everything here is computed from the document history in the app store (``avm.store.history``: the stored MetIQ
reads of each statement, rent roll and appraisal).  No AI call, nothing written.

Comparisons are like for like only:

* **NOI, EGI, opex**: trailing-12 figures.  A full-year actual column (12 months) is used as printed; otherwise a
  trailing 12 is summed from 12 consecutive monthly actual columns.  Budget, pro forma and variance columns and
  year-to-date columns are never compared.  The same period arriving from two statements is counted once (the most
  recently recorded file wins).  Year over year = the latest trailing 12 against the one ending 12 months earlier.
* **Occupancy and in-place rent**: the latest rent roll against the one closest to 12 months earlier (9 to 15
  months), else the previous rent roll; the gap is shown.
* **Since appraisal**: the latest trailing-12 NOI and rent-roll occupancy against the appraisal's figures (how the
  property has done since origination; the appraisal itself is not checked).
* **Lease rollover and departures** (leased property types, from rent-roll tenants): rent expiring within 12 months
  of the rent roll date, and rent of tenants on the previous roll who are no longer on the latest one.

``THRESHOLDS`` holds every materiality level and ``WEIGHTS`` the rating points; both are shown in the UI.  The
rating starts at 1 and adds the points of each flag (medium or high), capped at 10.  A loan with nothing that can be
compared is "not rated", never 1.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from typing import Any

from avm.store.db import Database

ACTUAL_BASES = ("actual", "unknown", None)

# metric: (medium, high).  Changes are fractions (-0.10 = down 10%); occupancy changes are points (-0.05 = 5 pts).
THRESHOLDS: dict[str, tuple[float, float]] = {
    "noi_yoy": (-0.10, -0.20),
    "noi_vs_appraisal": (-0.15, -0.30),
    "egi_yoy": (-0.075, -0.15),
    "opex_yoy": (0.10, 0.20),
    "occupancy_change": (-0.05, -0.10),
    "occupancy_vs_appraisal": (-0.05, -0.10),
    "occupancy_level": (0.80, 0.70),
    "rent_change": (-0.05, -0.10),
    "rollover_12m": (0.20, 0.35),
    "departures": (0.10, 0.25),
    "stale_months": (15, 24),
}
WEIGHTS: dict[str, tuple[float, float]] = {  # rating points for a medium / high flag
    "noi_yoy": (1.5, 3.0),
    "noi_vs_appraisal": (1.25, 2.5),
    "egi_yoy": (0.75, 1.5),
    "opex_yoy": (0.5, 1.0),
    "occupancy_change": (1.25, 2.5),
    "occupancy_vs_appraisal": (0.75, 1.5),
    "occupancy_level": (0.75, 1.5),
    "rent_change": (1.0, 2.0),
    "rollover_12m": (1.0, 2.0),
    "departures": (1.0, 2.0),
    "stale_months": (0.5, 1.0),
}
LABELS = {
    "noi_yoy": "NOI, year over year (trailing 12)",
    "noi_vs_appraisal": "NOI since appraisal",
    "egi_yoy": "Revenue (EGI), year over year",
    "opex_yoy": "Operating expenses, year over year",
    "occupancy_change": "Occupancy change",
    "occupancy_vs_appraisal": "Occupancy since appraisal",
    "occupancy_level": "Occupancy level",
    "rent_change": "In-place rent change",
    "rollover_12m": "Rent expiring within 12 months",
    "departures": "Rent of tenants who left",
    "stale_months": "Months since the latest statement or rent roll",
}
HIGHER_IS_WORSE = {"opex_yoy", "rollover_12m", "departures", "stale_months"}
LEVEL_METRICS = {"occupancy_level"}  # a level, not a change: below the threshold is worse


def rating_for(points: float) -> int:
    """1 + the flag points, clamped to 1..10, rounded half up: Python's round() sends 6.5 to 6 and 7.5 to 8.
    Points are multiples of 0.25, so the sum is exact in binary and the halves are exact."""
    return min(10, max(1, math.floor(1 + points + 0.5)))


def band(score: int | None) -> str:
    if score is None:
        return "not rated"
    return "low" if score <= 3 else "moderate" if score <= 6 else "high"


def _month(d: str) -> int:
    y, m = int(d[:4]), int(d[5:7])
    return y * 12 + m - 1


def _iso_month(n: int) -> str:
    return f"{n // 12:04d}-{n % 12 + 1:02d}"


def _months_between(a: str, b: str) -> int:
    return _month(b) - _month(a)


def _pct(new: float | None, old: float | None) -> float | None:
    if new is None or old is None or old == 0:
        return None
    return (new - old) / abs(old)


# ---------------------------------------------------------------- series


def apply_hotel_ffe(periods: list[dict[str, Any]], lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Back out FF&E / replacement reserves from hotel operating statement NOI to obtain true Hotel NOI
    (USALI EBITDA less Replacement Reserve), without double-deducting if a statement already printed NOI after FF&E.

    Returns copies of ``periods`` with ``ebitda`` (before FF&E), ``ffe_reserve`` (positive deduction or None if absent),
    ``ffe_backed_out`` (bool), and ``noi`` restated to after FF&E reserve when a ``reserves`` line exists.
    """
    ffe_by_col: dict[tuple[str, Any], float] = {}
    for ln in lines:
        if ln.get("line_code") == "reserves" and ln.get("amount") is not None:
            key = (ln["file_sha256"], ln["col"])
            ffe_by_col[key] = ffe_by_col.get(key, 0.0) + abs(float(ln["amount"]))

    out: list[dict[str, Any]] = []
    for p in periods:
        q = dict(p)
        noi = q.get("noi")
        ffe = ffe_by_col.get((q.get("file_sha256"), q.get("col")), 0.0)
        if noi is None or ffe <= 0:
            q["ebitda"] = noi
            q["ffe_reserve"] = None
            q["ffe_backed_out"] = False
            out.append(q)
            continue
        egi, opex = q.get("egi"), q.get("opex")
        already_net = False
        if egi is not None and opex is not None:
            before_ffe = egi - opex
            tol = max(1.0, 0.002 * max(abs(before_ffe), 1.0))
            already_net = abs(noi - (before_ffe - ffe)) <= tol and abs(noi - before_ffe) > tol
        if already_net:
            q["ebitda"] = round(noi + ffe, 2)
            q["noi"] = round(noi, 2)
        else:
            q["ebitda"] = round(noi, 2)
            q["noi"] = round(noi - ffe, 2)
        q["ffe_reserve"] = round(ffe, 2)
        q["ffe_backed_out"] = True
        out.append(q)
    return out


def trailing_12(periods: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Trailing-12 NOI / EGI / opex points, one per period end, from full-year actual columns and runs of 12
    consecutive monthly actual columns."""
    best: dict[tuple[str, int], dict[str, Any]] = {}
    for p in sorted(periods, key=lambda p: p.get("recorded_at") or ""):
        if p.get("basis") not in ACTUAL_BASES or not p.get("period_end") or p.get("months") not in (1, 12):
            continue
        best[(p["period_end"][:7], p["months"])] = p  # the latest recorded file wins
    has_hotel_ffe = any("ffe_backed_out" in p for p in best.values())
    out: dict[str, dict[str, Any]] = {}
    monthly_map = {_month(k[0] + "-01"): p for k, p in best.items() if k[1] == 1}
    for end in sorted(monthly_map):
        run = [monthly_map.get(end - i) for i in range(12)]
        if all(r is not None for r in run) and all(r.get("noi") is not None for r in run):
            rec = {
                "period_end": monthly_map[end]["period_end"], "source": "12 monthly columns",
                "file_name": monthly_map[end].get("file_name"),
                "members": [(r.get("file_sha256"), r.get("col")) for r in run],
                "noi": sum(r["noi"] for r in run),
                "egi": sum(r["egi"] for r in run) if all(r.get("egi") is not None for r in run) else None,
                "opex": sum(r["opex"] for r in run) if all(r.get("opex") is not None for r in run) else None}
            if has_hotel_ffe:
                rec["ebitda"] = sum(r["ebitda"] for r in run) if all(r.get("ebitda") is not None for r in run) else None
                rec["ffe_reserve"] = sum(r["ffe_reserve"] for r in run) if all(r.get("ffe_reserve") is not None for r in run) else None
            out[_iso_month(end)] = rec
    for (ym, months), p in best.items():
        if months == 12 and p.get("noi") is not None:
            rec = {"period_end": p["period_end"], "source": f"full-year column {p.get('label') or ''}".strip(),
                   "file_name": p.get("file_name"), "members": [(p.get("file_sha256"), p.get("col"))],
                   "noi": p["noi"], "egi": p.get("egi"), "opex": p.get("opex")}
            if has_hotel_ffe:
                rec["ebitda"] = p.get("ebitda")
                rec["ffe_reserve"] = p.get("ffe_reserve")
            out[ym] = rec
    return [out[k] for k in sorted(out)]


def monthly(periods: list[dict[str, Any]]) -> list[dict[str, Any]]:
    best: dict[str, dict[str, Any]] = {}
    for p in sorted(periods, key=lambda p: p.get("recorded_at") or ""):
        if p.get("basis") in ACTUAL_BASES and p.get("months") == 1 and p.get("period_end"):
            best[p["period_end"][:7]] = p
    has_hotel_ffe = any("ffe_backed_out" in p for p in best.values())
    rows = []
    for k in sorted(best):
        rec = {"period_end": best[k]["period_end"], "noi": best[k].get("noi"), "egi": best[k].get("egi"),
               "opex": best[k].get("opex")}
        if has_hotel_ffe:
            rec["ebitda"] = best[k].get("ebitda")
            rec["ffe_reserve"] = best[k].get("ffe_reserve")
        rows.append(rec)
    return rows


MIN_SAME_MONTHS = 3


def same_months_last_year(months: list[dict[str, Any]]) -> tuple[dict, dict, str] | None:
    """When no two trailing-12 figures are a year apart: the latest run of monthly actuals (3 to 12 months) against
    the same calendar months a year earlier (for example Jan-Sep 2026 vs Jan-Sep 2025)."""
    by = {_month(m["period_end"]): m for m in months if m.get("noi") is not None}
    if not by:
        return None
    end = max(by)
    n = 0
    while n < 12 and end - n in by and end - n - 12 in by:
        n += 1
    if n < MIN_SAME_MONTHS:
        return None

    def total(last: int) -> dict[str, Any]:
        run = [by[last - i] for i in range(n)]
        return {k: (sum(r[k] for r in run) if all(r.get(k) is not None for r in run) else None)
                for k in ("noi", "egi", "opex")}

    return (total(end), total(end - 12),
            f"{_iso_month(end - n + 1)} to {_iso_month(end)} vs the same {n} months a year earlier")


def latest_per_date(snapshots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One rent roll per as-of date, the most recently recorded (a corrected roll re-uploaded for the same date is
    the same roll, never a comparison with itself; 2026-11-22, code review); oldest first."""
    best: dict[str, dict[str, Any]] = {}
    for s in sorted(snapshots, key=lambda s: s.get("recorded_at") or ""):
        if s.get("as_of_date"):
            best[s["as_of_date"]] = s
    return [best[k] for k in sorted(best)]


def rent_points(snapshots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for s in latest_per_date(snapshots):
        rent = s.get("inplace_rent_annual")
        psf = rent / s["occupied_sf"] if rent and s.get("occupied_sf") else None
        per_unit = rent / s["occupied_units"] / 12 if rent and s.get("occupied_units") else None
        out.append({"as_of_date": s["as_of_date"], "file_name": s.get("file_name"), "occupancy": s.get("occupancy"),
                    "inplace_rent_annual": rent, "rent_psf_year": psf, "rent_unit_month": per_unit,
                    "occupied_sf": s.get("occupied_sf"), "unit_count": s.get("unit_count"),
                    "file_sha256": s.get("file_sha256")})
    return out


def _year_earlier(points: list[dict[str, Any]], key: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """(latest, comparison): the point 9-15 months before the latest (closest to 12), else the previous one."""
    if len(points) < 2:
        return (points[-1] if points else None), None
    latest = points[-1]
    earlier = [p for p in points[:-1] if 9 <= _months_between(p[key], latest[key]) <= 15]
    if earlier:
        return latest, min(earlier, key=lambda p: abs(_months_between(p[key], latest[key]) - 12))
    prior = [p for p in points[:-1] if p[key] < latest[key]]
    return latest, (prior[-1] if prior else None)


# ---------------------------------------------------------------- flags and rating


@dataclass
class Check:
    metric: str
    value: float | None
    detail: str
    basis: str = ""

    def grade(self) -> str | None:
        if self.value is None:
            return None
        med, high = THRESHOLDS[self.metric]
        v = self.value
        if self.metric in LEVEL_METRICS:
            return "high" if v < high else "medium" if v < med else None
        if self.metric in HIGHER_IS_WORSE:
            return "high" if v >= high else "medium" if v >= med else None
        return "high" if v <= high else "medium" if v <= med else None


def _fmt(metric: str, v: float) -> str:
    if metric == "stale_months":
        return f"{v:.0f} months"
    if metric in ("occupancy_change", "occupancy_vs_appraisal"):
        return f"{v * 100:+.1f} pts"
    if metric in ("occupancy_level", "rollover_12m", "departures"):
        return f"{v * 100:.1f}%"
    return f"{v * 100:+.1f}%"


def assess(loan_id: str, periods: list[dict[str, Any]], snapshots: list[dict[str, Any]],
           tenants: dict[str, list[dict[str, Any]]], appraisal: dict[str, Any] | None, *,
           today: date | None = None) -> dict[str, Any]:
    """Series, comparisons, flags and the rating for one loan.  ``tenants`` maps a rent roll's file sha256 to its
    tenant rows."""
    today = today or date.today()
    t12 = trailing_12(periods)
    rolls = rent_points(snapshots)
    checks: list[Check] = []

    # NOI, EGI, opex year over year
    t_latest = t12[-1] if t12 else None
    t_prior = None
    if t_latest:
        t_prior = next((p for p in t12 if _months_between(p["period_end"], t_latest["period_end"]) == 12), None)
    pair = None
    if t_latest and t_prior:
        pair = (t_latest, t_prior, f"trailing 12 to {t_latest['period_end']} vs to {t_prior['period_end']}")
    else:
        pair = same_months_last_year(monthly(periods))
    if pair:
        now, then, span = pair
        for m, k in (("noi_yoy", "noi"), ("egi_yoy", "egi"), ("opex_yoy", "opex")):
            v = _pct(now.get(k), then.get(k))
            if v is not None:
                checks.append(Check(m, v, f"{then[k]:,.0f} to {now[k]:,.0f}", span))

    # since appraisal
    if appraisal and t_latest and appraisal.get("noi"):
        v = _pct(t_latest["noi"], appraisal["noi"])
        checks.append(Check("noi_vs_appraisal", v, f"{appraisal['noi']:,.0f} to {t_latest['noi']:,.0f}",
                            f"appraisal ({appraisal.get('date_of_value') or 'date not stated'}) vs trailing 12 to "
                            f"{t_latest['period_end']}"))
    r_latest, r_prior = _year_earlier(rolls, "as_of_date")
    if appraisal and r_latest and appraisal.get("occupancy") is not None and r_latest.get("occupancy") is not None:
        checks.append(Check("occupancy_vs_appraisal", r_latest["occupancy"] - appraisal["occupancy"],
                            f"{appraisal['occupancy']:.1%} to {r_latest['occupancy']:.1%}",
                            f"appraisal vs rent roll {r_latest['as_of_date']}"))

    # occupancy and rent
    if r_latest and r_latest.get("occupancy") is not None:
        checks.append(Check("occupancy_level", r_latest["occupancy"], f"{r_latest['occupancy']:.1%}",
                            f"rent roll {r_latest['as_of_date']}"))
    if r_latest and r_prior:
        span = f"rent roll {r_prior['as_of_date']} vs {r_latest['as_of_date']}"
        if r_latest.get("occupancy") is not None and r_prior.get("occupancy") is not None:
            checks.append(Check("occupancy_change", r_latest["occupancy"] - r_prior["occupancy"],
                                f"{r_prior['occupancy']:.1%} to {r_latest['occupancy']:.1%}", span))
        v = _pct(r_latest.get("inplace_rent_annual"), r_prior.get("inplace_rent_annual"))
        if v is not None:
            checks.append(Check("rent_change", v, f"{r_prior['inplace_rent_annual']:,.0f} to "
                                                  f"{r_latest['inplace_rent_annual']:,.0f} a year", span))

    # rollover and departures (leased types: tenants recorded)
    rollover = None
    if r_latest and tenants.get(r_latest.get("file_sha256") or ""):
        rollover = lease_rollover(tenants[r_latest["file_sha256"]], r_latest["as_of_date"])
        if rollover["total_rent"]:
            checks.append(Check("rollover_12m", rollover["share_12m"],
                                f"{rollover['rent_12m']:,.0f} of {rollover['total_rent']:,.0f} a year",
                                f"leases ending by {rollover['horizon_12m']}"))
    departed = None
    if r_latest and r_prior and tenants.get(r_latest.get("file_sha256") or "") and tenants.get(r_prior.get("file_sha256") or ""):
        departed = departures(tenants[r_prior["file_sha256"]], tenants[r_latest["file_sha256"]])
        if departed["prior_rent"]:
            checks.append(Check("departures", departed["share"], f"{len(departed['tenants'])} tenant(s), "
                                f"{departed['rent']:,.0f} a year", f"rent roll {r_prior['as_of_date']} vs "
                                f"{r_latest['as_of_date']}"))

    # data freshness
    last = max([p["period_end"] for p in t12] + [r["as_of_date"] for r in rolls], default=None)
    if last:
        checks.append(Check("stale_months", float(_months_between(last, today.isoformat())), f"latest {last}",
                            f"to {today.isoformat()}"))

    flags = []
    drivers = []
    for c in checks:
        g = c.grade()
        if g is None:
            continue
        pts = WEIGHTS[c.metric][0 if g == "medium" else 1]
        flags.append({"metric": c.metric, "label": LABELS[c.metric], "severity": g, "value": c.value,
                      "value_text": _fmt(c.metric, c.value), "detail": c.detail, "basis": c.basis,
                      "points": pts})
        drivers.append(pts)
    # rated only when something was compared over time (a level or the rollover alone is not a change)
    comparable = [c for c in checks if c.metric not in ("stale_months", "occupancy_level", "rollover_12m")
                  and c.value is not None]
    score = None if not comparable else rating_for(sum(drivers))
    flags.sort(key=lambda f: -f["points"])
    return {
        "loan_id": loan_id,
        "rating": score, "band": band(score),
        "flags": flags,
        "checks": [{"metric": c.metric, "label": LABELS[c.metric], "value": c.value,
                    "value_text": _fmt(c.metric, c.value) if c.value is not None else "", "detail": c.detail,
                    "basis": c.basis, "severity": c.grade()} for c in checks],
        "trailing_12": t12, "monthly": monthly(periods), "rent_rolls": [{k: v for k, v in r.items()
                                                                          if k != "file_sha256"} for r in rolls],
        "appraisal": appraisal, "rollover": rollover, "departures": departed,
        "latest": {"noi_t12": t_latest["noi"] if t_latest else None,
                   "noi_t12_end": t_latest["period_end"] if t_latest else None,
                   "occupancy": r_latest.get("occupancy") if r_latest else None,
                   "rent_roll_date": r_latest["as_of_date"] if r_latest else None,
                   "inplace_rent_annual": r_latest.get("inplace_rent_annual") if r_latest else None,
                   "walt_years": rollover.get("walt_years") if rollover else None,
                   "mtm_spread": rollover.get("mtm_spread") if rollover else None,
                   "data_through": last},
    }


def _norm_as_of(as_of: str) -> str:
    """Normalize an as-of date string (e.g. '2026-09-30' or '202611') into YYYY-MM-DD for expiry comparisons."""
    s = (as_of or "").strip()
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]
    digits = "".join(ch for ch in s if ch.isdigit())
    if len(digits) >= 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    if len(digits) >= 6:
        return f"{digits[:4]}-{digits[4:6]}-01"
    if len(digits) >= 4:
        return f"{digits[:4]}-01-01"
    return s


def _pool_occupied_tenants(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Pool multi-suite occupied tenants by normalized tenant name so exposure and top tenants reflect tenant credit."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for idx, t in enumerate(rows):
        if t.get("status") != "occupied":
            continue
        key = _tenant_key(t) or f"__unnamed_{t.get('suite_id') or idx}"
        groups.setdefault(key, []).append(t)
    pooled: list[dict[str, Any]] = []
    for ts in groups.values():
        name = next((t.get("tenant_name") for t in ts if t.get("tenant_name")), None)
        suites = sorted({str(t["suite_id"]).strip() for t in ts if t.get("suite_id") not in (None, "")})
        areas = [float(t["area_sf"]) for t in ts if (t.get("area_sf") or 0) > 0]
        area_sf = sum(areas) if areas else None
        rent = sum(float(t.get("rent_annual") or 0.0) for t in ts)
        exps = sorted(t["lease_exp"] for t in ts if t.get("lease_exp"))
        rent_psf = (rent / area_sf) if (area_sf and rent > 0) else (
            ts[0].get("rent_psf_year") if len(ts) == 1 else None
        )
        mkt_w = [(float(t["market_rent_psf_year"]), float(t.get("area_sf") or 0.0))
                 for t in ts if (t.get("market_rent_psf_year") or 0) > 0]
        if mkt_w:
            w_sum = sum(w for _, w in mkt_w)
            mkt_psf = (sum(m * w for m, w in mkt_w) / w_sum) if w_sum > 0 else (sum(m for m, _ in mkt_w) / len(mkt_w))
        else:
            mkt_psf = None
        mtm = ((rent_psf - mkt_psf) / mkt_psf) if (rent_psf is not None and mkt_psf and mkt_psf > 0) else None
        pooled.append({
            "tenant_name": name,
            "suite_id": ", ".join(suites) if suites else None,
            "suites": suites,
            "suite_count": len(ts),
            "area_sf": area_sf,
            "rent_annual": rent,
            "rent_psf_year": rent_psf,
            "market_rent_psf_year": mkt_psf,
            "mtm_spread": mtm,
            "lease_exp": exps[0] if exps else None,
            "lease_exp_max": exps[-1] if exps else None,
        })
    return pooled


def _psf_summary(bucket_rows: list[dict[str, Any]]) -> tuple[float | None, float | None, float | None, float | None]:
    """Return (in_place_psf, market_psf, mtm_spread, matched_in_place_psf) for a list of occupied rows."""
    paying_area = [t for t in bucket_rows if (t.get("rent_annual") or 0) > 0 and (t.get("area_sf") or 0) > 0]
    ip_psf = (sum(t["rent_annual"] for t in paying_area) / sum(t["area_sf"] for t in paying_area)) if paying_area else None
    matched = [t for t in paying_area if (t.get("market_rent_psf_year") or 0) > 0]
    if matched:
        m_sf = sum(t["area_sf"] for t in matched)
        mkt_psf = sum(t["market_rent_psf_year"] * t["area_sf"] for t in matched) / m_sf
        ip_matched = sum(t["rent_annual"] for t in matched) / m_sf
        spread = (ip_matched - mkt_psf) / mkt_psf if mkt_psf > 0 else None
        return ip_psf, mkt_psf, spread, ip_matched
    mkt_only = [t for t in bucket_rows if (t.get("market_rent_psf_year") or 0) > 0]
    if mkt_only:
        w = sum(t.get("area_sf") or 0 for t in mkt_only)
        mkt_psf = (sum(t["market_rent_psf_year"] * (t.get("area_sf") or 0) for t in mkt_only) / w) if w > 0 else (
            sum(t["market_rent_psf_year"] for t in mkt_only) / len(mkt_only)
        )
    else:
        mkt_psf = None
    spread = ((ip_psf - mkt_psf) / mkt_psf) if (ip_psf is not None and mkt_psf and mkt_psf > 0) else None
    return ip_psf, mkt_psf, spread, None


def lease_rollover(rows: list[dict[str, Any]], as_of: str) -> dict[str, Any]:
    occ = [t for t in rows if t.get("status") == "occupied" and (t.get("rent_annual") or 0) > 0]
    total = sum(t["rent_annual"] for t in occ)
    y, m = int(as_of[:4]), as_of[4:]
    h12, h24 = f"{y + 1}{m}", f"{y + 2}{m}"
    as_of_iso = _norm_as_of(as_of)
    r12 = sum(t["rent_annual"] for t in occ if t.get("lease_exp") and t["lease_exp"] <= h12)
    r24 = sum(t["rent_annual"] for t in occ if t.get("lease_exp") and t["lease_exp"] <= h24)
    # by square footage too (2026-11-22, user): every occupied lease with an area, rent or not (free rent included)
    occ_sf = [t for t in rows if t.get("status") == "occupied" and (t.get("area_sf") or 0) > 0]
    total_sf = sum(t["area_sf"] for t in occ_sf)
    vacant_sf = sum(t["area_sf"] for t in rows if t.get("status") != "occupied" and (t.get("area_sf") or 0) > 0)
    total_nra = total_sf + vacant_sf
    s12 = sum(t["area_sf"] for t in occ_sf if t.get("lease_exp") and t["lease_exp"] <= h12)
    s24 = sum(t["area_sf"] for t in occ_sf if t.get("lease_exp") and t["lease_exp"] <= h24)

    # Pooled tenants for accurate credit concentration & Top-5 rollover attribution
    pooled_paying = [p for p in _pool_occupied_tenants(rows) if p["rent_annual"] > 0]
    pooled_paying.sort(key=lambda t: -t["rent_annual"])
    top = pooled_paying[:10]
    top5_keys = {
        (_tenant_key({"tenant_name": p["tenant_name"]}) or p["suite_id"] or "")
        for p in pooled_paying[:5]
    }

    by_year: dict[str, float] = {}
    sf_year: dict[str, float] = {}
    top5_year: dict[str, float] = {}
    exp_rent_year: dict[str, float] = {}
    exp_sf_year: dict[str, float] = {}
    rows_by_year: dict[str, list[dict[str, Any]]] = {}
    for t in occ:
        k = t["lease_exp"][:4] if t.get("lease_exp") else "no date"
        by_year[k] = by_year.get(k, 0.0) + t["rent_annual"]
        is_exp_row = bool(t.get("lease_exp") and t["lease_exp"][:10] < as_of_iso)
        if is_exp_row:
            exp_rent_year[k] = exp_rent_year.get(k, 0.0) + t["rent_annual"]
        tkey = _tenant_key(t) or str(t.get("suite_id") or "")
        if tkey in top5_keys and not is_exp_row:
            top5_year[k] = top5_year.get(k, 0.0) + t["rent_annual"]
        rows_by_year.setdefault(k, []).append(t)
    for t in occ_sf:
        k = t["lease_exp"][:4] if t.get("lease_exp") else "no date"
        sf_year[k] = sf_year.get(k, 0.0) + t["area_sf"]
        if t.get("lease_exp") and t["lease_exp"][:10] < as_of_iso:
            exp_sf_year[k] = exp_sf_year.get(k, 0.0) + t["area_sf"]
        if t not in rows_by_year.get(k, ()):
            rows_by_year.setdefault(k, []).append(t)

    # Explicit holdover (already expired) and MTM (undated) exposure
    mtm_rent = sum(t["rent_annual"] for t in occ if not t.get("lease_exp"))
    mtm_sf = sum(t["area_sf"] for t in occ_sf if not t.get("lease_exp"))
    expired_rent = sum(exp_rent_year.values())
    expired_sf = sum(exp_sf_year.values())

    wtd_ip_psf, wtd_mkt_psf, overall_mtm, _ = _psf_summary(occ)

    walt_years = None
    try:
        as_of_d = date.fromisoformat(as_of_iso)
        walt_num, walt_den = 0.0, 0.0
        for t in occ:
            if not t.get("lease_exp"):
                continue
            try:
                exp_d = date.fromisoformat(t["lease_exp"][:10])
            except ValueError:
                continue
            yrs = max(0.0, (exp_d - as_of_d).days / 365.25)
            walt_num += yrs * t["rent_annual"]
            walt_den += t["rent_annual"]
        if walt_den > 0:
            walt_years = walt_num / walt_den
    except ValueError:
        walt_years = None

    year_rows = []
    for k in sorted(set(by_year) | set(sf_year)):
        brows = rows_by_year.get(k, [])
        ip_psf, mkt_psf, spread, _ = _psf_summary(brows)
        b_pooled = _pool_occupied_tenants(brows)
        b_pooled.sort(key=lambda t: -(t["rent_annual"] or 0.0))
        is_expired = k != "no date" and bool(brows) and all(
            t.get("lease_exp") and t["lease_exp"][:10] < as_of_iso for t in brows if t.get("lease_exp")
        )
        yr_exp_rent = exp_rent_year.get(k, 0.0)
        yr_exp_sf = exp_sf_year.get(k, 0.0)
        year_rows.append({
            "year": k,
            "rent": by_year.get(k, 0.0),
            "share": by_year.get(k, 0.0) / total if total else None,
            "sf": sf_year.get(k, 0.0),
            "sf_share": sf_year.get(k, 0.0) / total_sf if total_sf else None,
            "sf_nra_share": sf_year.get(k, 0.0) / total_nra if total_nra else None,
            "expired_rent": yr_exp_rent,
            "expired_share": yr_exp_rent / total if total else None,
            "expired_sf": yr_exp_sf,
            "expired_sf_share": yr_exp_sf / total_sf if total_sf else None,
            "expired_sf_nra_share": yr_exp_sf / total_nra if total_nra else None,
            "top5_rent": top5_year.get(k, 0.0),
            "top5_share": top5_year.get(k, 0.0) / total if total else None,
            "in_place_psf": ip_psf,
            "market_psf": mkt_psf,
            "mtm_spread": spread,
            "bucket": "mtm" if k == "no date" else ("expired" if is_expired else "future"),
            "has_expired": yr_exp_rent > 0 or yr_exp_sf > 0,
            "tenant_count": len(b_pooled),
            "tenants": [{"tenant_name": p["tenant_name"], "suite_id": p["suite_id"], "area_sf": p["area_sf"],
                         "rent_annual": p["rent_annual"], "share": p["rent_annual"] / total if total else None,
                         "lease_exp": p["lease_exp"], "rent_psf_year": p["rent_psf_year"],
                         "market_rent_psf_year": p["market_rent_psf_year"], "mtm_spread": p["mtm_spread"]}
                        for p in b_pooled[:12]],
        })

    return {
        "total_rent": total, "rent_12m": r12, "rent_24m": r24, "horizon_12m": h12, "horizon_24m": h24,
        "share_12m": r12 / total if total else None, "share_24m": r24 / total if total else None,
        "total_sf": total_sf, "vacant_sf": vacant_sf, "total_nra": total_nra, "sf_12m": s12, "sf_24m": s24,
        "sf_share_12m": s12 / total_sf if total_sf else None, "sf_share_24m": s24 / total_sf if total_sf else None,
        "mtm_rent": mtm_rent, "mtm_share": mtm_rent / total if total else None,
        "mtm_sf": mtm_sf, "mtm_sf_share": mtm_sf / total_sf if total_sf else None,
        "expired_rent": expired_rent, "expired_share": expired_rent / total if total else None,
        "expired_sf": expired_sf, "expired_sf_share": expired_sf / total_sf if total_sf else None,
        "walt_years": walt_years,
        "wtd_in_place_psf": wtd_ip_psf, "wtd_market_psf": wtd_mkt_psf, "mtm_spread": overall_mtm,
        "by_year": year_rows,
        "top_tenants": [{"tenant_name": t["tenant_name"], "suite_id": t["suite_id"], "suites": t["suites"],
                         "suite_count": t["suite_count"], "area_sf": t["area_sf"], "rent_annual": t["rent_annual"],
                         "share": t["rent_annual"] / total if total else None, "lease_exp": t["lease_exp"],
                         "lease_exp_max": t["lease_exp_max"], "rent_psf_year": t["rent_psf_year"],
                         "market_rent_psf_year": t["market_rent_psf_year"], "mtm_spread": t["mtm_spread"]}
                        for t in top],
    }


def _tenant_key(t: dict[str, Any]) -> str:
    return " ".join((t.get("tenant_name") or "").lower().split())


def departures(prior: list[dict[str, Any]], latest: list[dict[str, Any]]) -> dict[str, Any]:
    """Occupied tenants on the earlier rent roll whose name is not on the later one (names as MetIQ read them)."""
    now = {_tenant_key(t) for t in latest if t.get("status") == "occupied" and _tenant_key(t)}
    before = [t for t in prior if t.get("status") == "occupied" and _tenant_key(t) and (t.get("rent_annual") or 0) > 0]
    gone_rows = [t for t in before if _tenant_key(t) not in now]
    gone_pooled = _pool_occupied_tenants(gone_rows)
    gone_pooled.sort(key=lambda t: -t["rent_annual"])
    total = sum(t["rent_annual"] for t in before)
    rent = sum(t["rent_annual"] for t in gone_rows)
    return {"prior_rent": total, "rent": rent, "share": rent / total if total else None,
            "tenants": [{"tenant_name": t["tenant_name"], "suite_id": t["suite_id"], "area_sf": t["area_sf"],
                         "rent_annual": t["rent_annual"], "lease_exp": t["lease_exp"]}
                        for t in gone_pooled]}


# ---------------------------------------------------------------- store reads


def _rows(con: Any, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
    cur = con.execute(sql, params)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def history_loan_ids(db: Database) -> list[str]:
    with db.read() as con:
        return sorted({r[0] for t in ("statement_periods", "rent_roll_snapshots", "appraisal_facts")
                       for r in con.execute(f"SELECT DISTINCT loan_id FROM {t}")})


def loan_assessment(db: Database, loan_id: str, *, today: date | None = None,
                    property_type: str | None = None) -> dict[str, Any]:
    with db.read() as con:
        periods = _rows(con, "SELECT * FROM statement_periods WHERE loan_id = ?", (loan_id,))
        snaps = _rows(con, "SELECT * FROM rent_roll_snapshots WHERE loan_id = ?", (loan_id,))
        res_lines = _rows(con, "SELECT file_sha256, col, line_code, amount FROM statement_lines "
                               "WHERE loan_id = ? AND line_code = 'reserves'", (loan_id,))
        tenants: dict[str, list[dict[str, Any]]] = {}
        for t in _rows(con, "SELECT * FROM rent_roll_tenants WHERE loan_id = ? ORDER BY row_no", (loan_id,)):
            tenants.setdefault(t["file_sha256"], []).append(t)
        apps = _rows(con, "SELECT * FROM appraisal_facts WHERE loan_id = ? ORDER BY date_of_value DESC, recorded_at DESC",
                     (loan_id,))
        # the most recently recorded appraisal's MLA (its own rows: the appraisal facts may be from another file).
        # v2 (migration 15): its profiles, terms and assignments, and the match of the rent-roll suites to them; the
        # legacy table (migration 10) is read only for a loan with no v2 read recorded
        v2 = con.execute("SELECT file_sha256 FROM appraisal_mla_profiles WHERE loan_id = ? "
                         "ORDER BY recorded_at DESC LIMIT 1", (loan_id,)).fetchone()
        if v2 is None:
            v2 = con.execute("SELECT file_sha256 FROM appraisal_mla_terms WHERE loan_id = ? "
                             "ORDER BY recorded_at DESC LIMIT 1", (loan_id,)).fetchone()
        last = None if v2 is not None else con.execute(
            "SELECT file_sha256 FROM appraisal_mla WHERE loan_id = ? ORDER BY recorded_at DESC, rowid DESC LIMIT 1",
            (loan_id,)).fetchone()
        mla = _rows(con, "SELECT file_name, space_type_label, space_type, name, value, text, unit, page, quote "
                         "FROM appraisal_mla WHERE loan_id = ? AND file_sha256 = ?", (loan_id, last[0])) if last else []
        if v2 is not None:
            mla_sha = v2[0]
            mla_profiles = _rows(con, "SELECT profile_id, label, scope, space_type, basis, floors, size_min_sf, "
                                      "size_max_sf, area_sf, page, quote FROM appraisal_mla_profiles "
                                      "WHERE loan_id = ? AND file_sha256 = ? ORDER BY profile_id", (loan_id, mla_sha))
            mla_terms = _rows(con, "SELECT profile_id, name, from_year, to_year, value, text, unit, page, quote "
                                   "FROM appraisal_mla_terms WHERE loan_id = ? AND file_sha256 = ? "
                                   "ORDER BY profile_id, name, from_year", (loan_id, mla_sha))
            mla_assign = _rows(con, "SELECT row_no, profile_id, suite, tenant, area_sf, floor, vacant, at_expiry, page, "
                                    "quote FROM appraisal_mla_assignments WHERE loan_id = ? AND file_sha256 = ? "
                                    "ORDER BY row_no", (loan_id, mla_sha))
            mla_matches = _rows(con, "SELECT suite_id, profile_id, status, note, source FROM mla_matches "
                                     "WHERE loan_id = ? AND file_sha256 = ? ORDER BY suite_id", (loan_id, mla_sha))
            mla_file = con.execute("SELECT file_name FROM appraisal_mla_profiles WHERE loan_id = ? AND file_sha256 = ? "
                                   "LIMIT 1", (loan_id, mla_sha)).fetchone()
            mla_head = {"file_sha256": mla_sha, "file_name": mla_file[0] if mla_file else None}
        else:
            mla_profiles, mla_terms, mla_assign, mla_matches, mla_head = [], [], [], [], None
        # the latest rent roll's printed schedules (2026-11-23): the roll the dashboard shows as latest (latest as-of,
        # then latest recorded); none when that roll prints none, never an earlier roll's (code review 2026-11-24)
        latest = max(snaps, key=lambda s: (s.get("as_of_date") or "", s.get("recorded_at") or ""), default=None)
        sched = _rows(con, "SELECT file_name, suite_id, kind, code, start, amount, basis, status, page, quote, note "
                           "FROM rent_schedule WHERE loan_id = ? AND file_sha256 = ? ORDER BY suite_id, kind, start, "
                           "row_no", (loan_id, latest["file_sha256"])) if latest else []
    latest_rolls = latest_per_date(snaps)
    ptype = property_type or (latest_rolls[-1].get("property_type") if latest_rolls else None)
    is_hotel = (ptype or "").lower() == "hotel"
    if is_hotel:
        periods = apply_hotel_ffe(periods, res_lines)
    out = assess(loan_id, periods, snaps, tenants, apps[0] if apps else None, today=today)
    out["rent_schedule"] = sched
    # the latest appraisal's market leasing assumptions, as stated (shown, never part of the rating)
    out["appraisal_mla"] = mla  # legacy (v1) rows, kept readable; empty when the v2 read below is recorded
    out["appraisal_mla_file"] = mla_head  # the v2 read this is from (sha256, file name), or None
    out["appraisal_mla_profiles"] = mla_profiles
    out["appraisal_mla_terms"] = mla_terms
    out["appraisal_mla_assignments"] = mla_assign
    out["mla_matches"] = mla_matches
    out["property_type"] = ptype
    if is_hotel:
        out["hotel_ffe_backed_out"] = any(p.get("ffe_backed_out") for p in periods)
        out["hotel_ffe_missing"] = bool(out["trailing_12"]) and any(p.get("ffe_reserve") is None for p in out["trailing_12"])
    return out


__all__ = ["LABELS", "THRESHOLDS", "WEIGHTS", "apply_hotel_ffe", "assess", "band", "departures", "history_loan_ids",
           "lease_rollover", "loan_assessment", "monthly", "trailing_12"]
