"""Small pure-stdlib statistics used by the recovery calibration.

No numpy/scipy in the environment, so weighted least squares, the Student-t and
F distributions are implemented here (regularized incomplete beta, Numerical
Recipes continued fraction).  Everything is deterministic float64.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Sequence


def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    """Solve ``a x = b`` by Gaussian elimination with partial pivoting."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(m[r][c]))
        if abs(m[p][c]) < 1e-300:
            raise ZeroDivisionError("singular matrix")
        m[c], m[p] = m[p], m[c]
        for r in range(n):
            if r != c:
                f = m[r][c] / m[c][c]
                if f:
                    for k in range(c, n + 1):
                        m[r][k] -= f * m[c][k]
    return [m[i][n] / m[i][i] for i in range(n)]


def _inverse(a: list[list[float]]) -> list[list[float]]:
    n = len(a)
    cols = [_solve(a, [1.0 if i == j else 0.0 for i in range(n)]) for j in range(n)]
    return [[cols[j][i] for j in range(n)] for i in range(n)]


@dataclass(frozen=True)
class WlsFit:
    """Weighted least-squares result. ``cov`` is ``sigma^2 (X'WX)^-1``."""

    coef: tuple[float, ...]
    cov: tuple[tuple[float, ...], ...]
    ssr: float
    n: int
    p: int
    residuals: tuple[float, ...]

    @property
    def dof(self) -> int:
        return self.n - self.p

    def se(self, i: int) -> float:
        return math.sqrt(max(0.0, self.cov[i][i]))


def wls(rows: Sequence[Sequence[float]], y: Sequence[float], w: Sequence[float] | None = None) -> WlsFit:
    """Weighted OLS of ``y`` on the design ``rows`` (no implicit intercept)."""
    n, p = len(y), len(rows[0])
    if n < p:
        raise ValueError("fewer observations than parameters")
    w = list(w) if w is not None else [1.0] * n
    xtx = [[sum(w[k] * rows[k][i] * rows[k][j] for k in range(n)) for j in range(p)] for i in range(p)]
    xty = [sum(w[k] * rows[k][i] * y[k] for k in range(n)) for i in range(p)]
    coef = _solve(xtx, xty)
    res = [y[k] - sum(coef[i] * rows[k][i] for i in range(p)) for k in range(n)]
    # weights normalised to mean 1 so sigma^2 is on the scale of an average observation
    wbar = sum(w) / n
    ssr = sum(w[k] / wbar * res[k] ** 2 for k in range(n))
    sigma2 = ssr / (n - p) if n > p else 0.0
    inv = _inverse(xtx)
    cov = tuple(tuple(sigma2 * inv[i][j] * wbar for j in range(p)) for i in range(p))
    return WlsFit(tuple(coef), cov, ssr, n, p, tuple(res))


# ---------------------------------------------------------------- distributions


def _betacf(a: float, b: float, x: float) -> float:
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > 1e-300 else 1e-300)
    h = d
    for m in range(1, 300):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > 1e-300 else 1e-300)
        c = 1.0 + aa / c if abs(c) > 1e-300 else 1e300
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > 1e-300 else 1e-300)
        c = 1.0 + aa / c if abs(c) > 1e-300 else 1e300
        de = d * c
        h *= de
        if abs(de - 1.0) < 3e-14:
            break
    return h


def betai(a: float, b: float, x: float) -> float:
    """Regularized incomplete beta ``I_x(a, b)``."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    lbt = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1.0 - x)
    if x < (a + 1.0) / (a + b + 2.0):
        return math.exp(lbt) * _betacf(a, b, x) / a
    return 1.0 - math.exp(lbt) * _betacf(b, a, 1.0 - x) / b


def f_sf(f: float, d1: int, d2: int) -> float:
    """Upper tail ``P(F > f)`` of the F(d1, d2) distribution."""
    if f <= 0.0:
        return 1.0
    if d2 <= 0:
        return 0.0
    return betai(d2 / 2.0, d1 / 2.0, d2 / (d2 + d1 * f))


def t_sf2(t: float, dof: int) -> float:
    """Two-sided p-value of a Student-t statistic."""
    if dof <= 0:
        return 1.0
    return betai(dof / 2.0, 0.5, dof / (dof + t * t))


def mean(xs: Sequence[float]) -> float:
    return sum(xs) / len(xs)


def stdev(xs: Sequence[float]) -> float:
    if len(xs) < 2:
        return 0.0
    m = mean(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))


def quantile(xs: Sequence[float], q: float) -> float:
    s = sorted(xs)
    if not s:
        return float("nan")
    pos = q * (len(s) - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)
