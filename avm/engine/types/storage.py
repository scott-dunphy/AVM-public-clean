"""Self-storage module (B.9).

In-place rates roll toward street with churn and existing-customer rate increases:
```
churn       = 1 - (1 - moveout_monthly)^m
street_u,t  = mr_u * G(g_mkt, t)
ip_u,t      = (1 - churn) * ip_u,t-1 * (1 + ecri_annual * Delta) + churn * street_u,t * (1 - move_in_discount)
ip_u,0      = ip_u
base_rent_t = sum n_u * occ_t * ip_u,t * 12 * Delta
turnover_vacancy_t = sum n_u * (1 - occ_t) * street_u,t * 12 * Delta
ancillary_t = anc_pct * base_rent_t                  (other income; supersedes the input income lines)
```
No recoveries.  Reserves are per SF (B.14), so ``RevenueSchedule.quantity`` is ``nra_sf``.
"""

from __future__ import annotations

from avm.contracts import EngineInput, EngineResult, Grid, PropertyType, ValidationFlag
from avm.contracts.inputs import STORAGE_STREET_PREMIUM_LIMIT
from avm.engine.types.base import flag, required_value
from avm.engine.types.unit_kernel import UNIT_COMMON_FIELDS, UnitModule, market_growth

ANCILLARY_CODE = "ancillary"
STREET_PREMIUM_LIMIT = STORAGE_STREET_PREMIUM_LIMIT


class SelfStorageModule(UnitModule):
    """Self storage (NPI ``Self Storage``)."""

    key = PropertyType.SELF_STORAGE
    ncreif_type = "Self Storage"
    ncreif_subtype = None
    unit_types = ("cc_small", "cc_large", "du_small", "du_large", "parking")
    required_fields = UNIT_COMMON_FIELDS + (
        "moveout_monthly", "ecri_annual", "move_in_discount", "stab_months", "anc_pct",
    )  # fmt: skip
    placeholder_defaults = {
        "moveout_monthly": 0.06, "ecri_annual": 0.08, "move_in_discount": 0.10, "stab_months": 18,
        "anc_pct": 0.05, "reserve_rate": 0.15, "stabilized_occupancy": 0.90, "mgmt_fee_pct": 0.06,
    }  # fmt: skip

    def reserve_quantity(self, inp: EngineInput) -> float:
        return inp.property.nra_sf

    def superseded_income_codes(self, inp: EngineInput) -> frozenset[str]:
        return frozenset(l.code for l in inp.other_income_lines)

    def in_place_rate_paths(self, inp: EngineInput, grid: Grid) -> dict[str, tuple[float, ...]]:
        """``ip_{u,t}`` for t = 1..K, by unit type (rows with the same type are kept apart by index)."""
        g = market_growth(inp, grid)
        churn = 1.0 - (1.0 - required_value(inp, "moveout_monthly")) ** grid.m
        ecri = required_value(inp, "ecri_annual")
        disc = required_value(inp, "move_in_discount")
        out: dict[str, tuple[float, ...]] = {}
        for j, u in enumerate(inp.unit_mix):
            ip, path = u.in_place_monthly, []
            for i in range(grid.k):
                street = u.market_monthly * g[i]
                ip = (1.0 - churn) * ip * (1.0 + ecri * grid.delta) + churn * street * (1.0 - disc)
                path.append(ip)
            out[u.unit_type if u.unit_type not in out else f"{u.unit_type}#{j}"] = tuple(path)
        return out

    def revenue_lines(self, inp: EngineInput, grid: Grid, occ: tuple[float, ...]) -> dict[str, object]:
        g = market_growth(inp, grid)
        paths = list(self.in_place_rate_paths(inp, grid).values())
        anc = required_value(inp, "anc_pct")
        base, vac = [], []
        for i in range(grid.k):
            base.append(sum(u.units * occ[i] * p[i] * 12.0 * grid.delta for u, p in zip(inp.unit_mix, paths, strict=True)))
            vac.append(sum(u.units * (1.0 - occ[i]) * u.market_monthly * g[i] * 12.0 * grid.delta for u in inp.unit_mix))
        return {
            "base_rent": tuple(base),
            "turnover_vacancy": tuple(vac),
            "other_income_lines": {ANCILLARY_CODE: tuple(anc * b for b in base)},
        }

    def type_checks(self, inp: EngineInput, res: EngineResult) -> list[ValidationFlag]:
        flags = []
        for u in inp.unit_mix:
            if u.market_monthly > 0 and u.in_place_monthly > u.market_monthly * (1 + STREET_PREMIUM_LIMIT):
                prem = u.in_place_monthly / u.market_monthly - 1
                flags.append(flag(inp, f"storage {u.unit_type}: in-place rate {prem:.1%} above street",
                                  field=f"unit_mix.{u.unit_type}.in_place_monthly", observed=prem,
                                  threshold=STREET_PREMIUM_LIMIT))  # fmt: skip
        return flags


MODULE = SelfStorageModule()
