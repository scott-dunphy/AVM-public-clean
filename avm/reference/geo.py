"""Geography lookups (C.8a): ZIP -> CBSA, CBSA metadata, CBSA -> NCREIF geography.

Files under ``reference/geo/``: ``zip_cbsa.csv``, ``cbsa.csv``, ``cbsa_ncreif.csv``.
A missing file is treated as empty (lookups return ``None``).

The shipped CSVs are templates with synthetic ``999xx`` rows (not real ZIPs or
CBSAs).  Replace them with a ZIP-to-CBSA crosswalk (e.g. HUD USPS, one row per
ZIP x CBSA with ``land_share``), the Census 2020 CBSA delineation, and an
NCREIF crosswalk with one row per CBSA per ``cbsa_vintage`` (2010 and 2020:
the NPI moved to 2020-Census CBSAs after the 2026Q1 freeze and several
metro-division ``CBSAorDiv`` codes changed).  A CBSA with several metro
divisions may have one row per division (``metro_division_code``, I1); the
row marked ``is_default`` is used when the property's division is unknown.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from avm.contracts import CbsaNcreifRow, CbsaRow, CbsaVintage, ZipCbsaRow
from avm.contracts.checks import is_digits
from avm.reference._io import read_csv_rows, reference_dir

GEO_RELDIR = Path("geo")


def normalize_zip(z: str | int | None) -> str | None:
    """5-digit ZIP from ``'02110'``, ``'2110'``, ``2110``, ``'02110-1234'``; ``None`` if not a ZIP."""
    if z is None:
        return None
    s = str(z).strip()
    head, dash, plus4 = s.partition("-")
    if not is_digits(head) or len(head) > 5 or (dash and not is_digits(plus4, 4)):
        return None
    return head.zfill(5)


class Geo:
    """In-memory geography tables."""

    def __init__(
        self,
        zip_rows: list[ZipCbsaRow] | tuple[ZipCbsaRow, ...] = (),
        cbsa_rows: list[CbsaRow] | tuple[CbsaRow, ...] = (),
        crosswalk_rows: list[CbsaNcreifRow] | tuple[CbsaNcreifRow, ...] = (),
    ) -> None:
        self._zip: dict[str, list[ZipCbsaRow]] = {}
        for r in zip_rows:
            self._zip.setdefault(r.zip, []).append(r)
        self._cbsa: dict[str, CbsaRow] = {r.cbsa_code: r for r in cbsa_rows}
        # several rows per (CBSA, vintage) are allowed when they carry distinct metro divisions (I1)
        self._xwalk_all: dict[tuple[str, CbsaVintage], list[CbsaNcreifRow]] = {}
        for r in crosswalk_rows:
            key = (r.cbsa_code, r.cbsa_vintage)
            rows = self._xwalk_all.setdefault(key, [])
            if rows and (r.metro_division_code is None or any(x.metro_division_code in (None, r.metro_division_code) for x in rows)):
                raise ValueError(f"duplicate cbsa_ncreif row for {key}" + (f" division {r.metro_division_code}" if r.metro_division_code else ""))
            rows.append(r)
        self._xwalk: dict[tuple[str, CbsaVintage], CbsaNcreifRow] = {}
        for key, rows in self._xwalk_all.items():
            defaults = [x for x in rows if x.is_default]
            if len(defaults) > 1:
                raise ValueError(f"several default metro divisions for {key}")
            self._xwalk[key] = defaults[0] if defaults else rows[0]

    @classmethod
    def load(cls, geo_dir: str | os.PathLike[str]) -> "Geo":
        """Load the three CSVs from ``geo_dir`` (missing files = empty)."""
        d = Path(geo_dir)

        def rows(name: str, model):
            p = d / name
            if not p.exists():
                return []
            out = []
            for n, r in read_csv_rows(p):
                try:
                    out.append(model.model_validate(r))
                except ValueError as e:
                    raise ValueError(f"{p} row {n}: {e}") from e
            return out

        return cls(rows("zip_cbsa.csv", ZipCbsaRow), rows("cbsa.csv", CbsaRow), rows("cbsa_ncreif.csv", CbsaNcreifRow))

    # ------------------------------------------------------------ ZIP
    def _best_zip_row(self, z: str | int | None) -> ZipCbsaRow | None:
        nz = normalize_zip(z)
        if nz is None or nz not in self._zip:
            return None
        # ZIP spanning CBSAs takes the largest land share; ties -> lowest code (deterministic).
        return sorted(self._zip[nz], key=lambda r: (-r.land_share, r.cbsa_code))[0]

    def cbsa_for_zip(self, z: str | int | None) -> str | None:
        """CBSA code for a ZIP, or ``None`` when unknown (V-IN-05 warn upstream)."""
        r = self._best_zip_row(z)
        return r.cbsa_code if r else None

    def state_for_zip(self, z: str | int | None) -> str | None:
        """State of the ZIP's main CBSA row."""
        r = self._best_zip_row(z)
        return r.state if r else None

    # ------------------------------------------------------------ CBSA
    def cbsa(self, cbsa_code: str | None) -> CbsaRow | None:
        """``cbsa.csv`` row."""
        return self._cbsa.get(cbsa_code) if cbsa_code else None

    def ncreif_geo(self, cbsa_code: str | None, vintage: CbsaVintage | str,
                   metro_division_code: str | None = None) -> CbsaNcreifRow | None:  # fmt: skip
        """NCREIF geography (CBSAorDiv, Division, Region) of a CBSA for one CBSA vintage.

        A CBSA with several metro divisions (I1): ``metro_division_code`` picks
        one; without it the row marked ``is_default`` (else the first) is used.
        """
        if not cbsa_code:
            return None
        key = (cbsa_code, CbsaVintage(str(vintage)))
        if metro_division_code is not None:
            for r in self._xwalk_all.get(key, ()):
                if r.metro_division_code == metro_division_code:
                    return r
        return self._xwalk.get(key)

    def ncreif_geos(self, cbsa_code: str | None, vintage: CbsaVintage | str) -> tuple[CbsaNcreifRow, ...]:
        """Every crosswalk row (one per metro division) of a CBSA for one vintage."""
        if not cbsa_code:
            return ()
        return tuple(self._xwalk_all.get((cbsa_code, CbsaVintage(str(vintage))), ()))

    def has_crosswalk(self, cbsa_code: str | None) -> bool:
        """True if any crosswalk row exists for the CBSA."""
        return any(self.ncreif_geo(cbsa_code, v) is not None for v in CbsaVintage)



@lru_cache(maxsize=8)
def _default_geo(root: str) -> Geo:
    return Geo.load(Path(root) / GEO_RELDIR)


def default_geo(root: str | os.PathLike[str] | None = None) -> Geo:
    """Geo tables from ``{data_root}/reference/geo`` (cached per root)."""
    return _default_geo(str(reference_dir(root)))


def cbsa_for_zip(z: str | int | None, *, geo: Geo | None = None) -> str | None:
    """Contract entry point (G, WP4): ``geo.cbsa_for_zip(zip) -> str | None``."""
    return (geo or default_geo()).cbsa_for_zip(z)


__all__ = ["GEO_RELDIR", "Geo", "cbsa_for_zip", "default_geo", "normalize_zip"]
