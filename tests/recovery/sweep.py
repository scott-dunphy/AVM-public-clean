"""Seeded accuracy sweep: error of e and S_eff vs structure, noise and history length.

Run ``.venv/bin/python -m tests.recovery.sweep`` for the full table (reps=40).
"""

from __future__ import annotations

import math
import random
from datetime import date, timedelta

from avm.calibration import calibrate_recoveries
from avm.calibration import recovery as R
from avm.calibration._stats import quantile
from avm.contracts import add_months
from tests.recovery.truth import Tenant, TruthSpec, generate

START = date(2019, 1, 1)


def _qend(i: int) -> date:
    return add_months(START, 3 * i) - timedelta(days=1)


def _spec(structure: str, n: int, noise: float, rng: random.Random, seed: int, billing: str = "accrual", qnoise: float = 0.03, growth: float = 0.03) -> TruthSpec:
    if structure == "nnn":
        share = rng.uniform(0.80, 1.0)
        ten = [Tenant("A", 50_000, "nnn", date(2015, 1, 1), date(2040, 12, 31), share=share), Tenant("B", 40_000, "nnn", date(2016, 1, 1), date(2040, 12, 31), share=share)]
    elif structure == "single_stop":
        ten = [Tenant("A", 90_000, "base_year", date(rng.choice([2014, 2015, 2016, 2017, 2018]), 1, 1), date(2040, 12, 31), stop=rng.uniform(6.5, 9.5))]
    elif structure == "mixed_stagger":
        r1 = max(2, n // 3)
        r2 = max(r1 + 2, (2 * n) // 3)
        ten = [
            Tenant("A", 30_000, "base_year", date(2014, 1, 1), _qend(r1)),
            Tenant("B", 30_000, "base_year", date(2016, 1, 1), _qend(r2)),
            Tenant("C", 30_000, "base_year", date(rng.choice([2015, 2017, 2018]), 1, 1), date(2040, 12, 31)),
        ]
    else:
        raise ValueError(structure)
    return TruthSpec(ten, n_quarters=n, quarter_noise=qnoise, recovery_noise=noise, seed=seed, billing=billing, growth=growth, start=START)


def _one(structure, n, noise, rng, seed, **kw):
    tr = generate(_spec(structure, n, noise, rng, seed, **kw))
    r = calibrate_recoveries("S", tr.rows, nra_sf=tr.spec.nra, rent_roll=tr.rent_roll, structure_hint="net" if structure == "nnn" else "base_year")
    out = {"method": r.method, "drift": r.drift_flag, "cap": r.cap_flag, "x_cv": r.x_cv or 0.0}
    if structure == "nnn":
        out["err"] = abs(r.efficiency - tr.e_true)
        out["ident"] = r.stop_status == R.STOP_ABSENT
        out["cover"] = None
    else:
        ok = r.stop_status == R.STOP_IDENTIFIED and r.s_eff is not None
        out["ident"] = ok
        out["err"] = abs(r.s_eff / tr.s_eff_true - 1) if ok else None
        out["cover"] = (abs(r.s_eff - tr.s_eff_true) <= 2 * r.s_eff_se) if ok and r.s_eff_se else None
    return out


def run_sweep(seed: int = 2026, reps: int = 40, structures=("nnn", "single_stop", "mixed_stagger"), noises=(0.005, 0.02, 0.05), lengths=(8, 12, 20), **kw) -> list[dict]:
    rows = []
    for st in structures:
        for nz in noises:
            for n in lengths:
                rng = random.Random(hash((seed, st, nz, n)) & 0xFFFFFFFF if False else seed * 1_000_003 + int(nz * 1e4) * 101 + n * 7 + len(st))
                res = [_one(st, n, nz, rng, rng.randrange(1 << 30), **kw) for _ in range(reps)]
                errs = [r["err"] for r in res if r["err"] is not None]
                cov = [r["cover"] for r in res if r["cover"] is not None]
                rows.append(
                    {
                        "structure": st,
                        "noise": nz,
                        "quarters": n,
                        "reps": reps,
                        "ident_rate": sum(r["ident"] for r in res) / reps,
                        "median_err": quantile(errs, 0.5) if errs else math.nan,
                        "p90_err": quantile(errs, 0.9) if errs else math.nan,
                        "se_coverage_2se": (sum(cov) / len(cov)) if cov else math.nan,
                        "drift_rate": sum(r["drift"] for r in res) / reps,
                        "cap_rate": sum(r["cap"] for r in res) / reps,
                        "x_cv": quantile([r["x_cv"] for r in res], 0.5),
                    }
                )
    return rows


def format_table(rows: list[dict]) -> str:
    h = f"{'structure':<14}{'noise':>6}{'qtrs':>5}{'ident':>7}{'med_err':>9}{'p90_err':>9}{'cov2se':>8}{'drift':>7}{'cap':>6}{'x_cv':>7}"
    lines = [h, "-" * len(h)]
    for r in rows:
        lines.append(
            f"{r['structure']:<14}{r['noise']:>6.3f}{r['quarters']:>5}{r['ident_rate']:>7.2f}{r['median_err']:>9.4f}{r['p90_err']:>9.4f}{r['se_coverage_2se']:>8.2f}{r['drift_rate']:>7.2f}{r['cap_rate']:>6.2f}{r['x_cv']:>7.3f}"
        )
    return "\n".join(lines)


if __name__ == "__main__":
    print("err: |e - e_true| for nnn; |S_eff/S_true - 1| for stop structures (identified runs only)")
    print(format_table(run_sweep()))
    print("\nidentifiability vs expense variation: single_stop, 20 qtrs, recovery noise 0.02, growth 0, quarterly expense noise 0 / 0.02 / 0.05 / 0.10")
    for qn in (0.0, 0.02, 0.05, 0.10):
        print(format_table(run_sweep(structures=("single_stop",), noises=(0.02,), lengths=(20,), qnoise=qn, growth=0.0)).splitlines()[-1])
    print("\nbilling = estimates + Q2 true-up (limit)")
    print(format_table(run_sweep(structures=("single_stop", "mixed_stagger"), noises=(0.005,), lengths=(12, 20), billing="estimate_trueup")))
