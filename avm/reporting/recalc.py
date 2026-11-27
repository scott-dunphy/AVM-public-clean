"""Recalculate a workbook with LibreOffice (F recalculation procedure).

A plain ``soffice --convert-to xlsx`` returns cached values unchanged, so the
conversion runs under a throwaway user profile whose
``registrymodifications.xcu`` sets ``OOXMLRecalcMode = 0`` (always
recalculate on load).  Used by WP7b's ``test_recalc.py`` and WP9; tests skip
when ``soffice`` is absent.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

_XCU = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry" xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
<item oor:path="/org.openoffice.Office.Calc/Formula/Load"><prop oor:name="OOXMLRecalcMode" oor:op="fuse"><value>0</value></prop></item>
<item oor:path="/org.openoffice.Office.Calc/Formula/Load"><prop oor:name="ODFRecalcMode" oor:op="fuse"><value>0</value></prop></item>
</oor:items>
"""


def soffice_path() -> str | None:
    """Path of the LibreOffice binary, or None when not installed."""
    return shutil.which("soffice") or (
        "/opt/homebrew/bin/soffice" if Path("/opt/homebrew/bin/soffice").exists() else None
    )


def recalculate(path: str | os.PathLike[str], out_path: str | os.PathLike[str] | None = None, timeout: float = 180) -> Path:
    """Recalculate ``path`` with LibreOffice; returns the recalculated copy (``out_path`` or in place)."""
    exe = soffice_path()
    if exe is None:
        raise FileNotFoundError("soffice (LibreOffice) not found")
    src = Path(path).resolve()
    with tempfile.TemporaryDirectory(prefix="avm_recalc_") as tmp:
        tmpd = Path(tmp)
        profile = tmpd / "profile"
        (profile / "user").mkdir(parents=True)
        (profile / "user" / "registrymodifications.xcu").write_text(_XCU)
        outdir = tmpd / "out"
        outdir.mkdir()
        cmd = [exe, f"-env:UserInstallation={profile.as_uri()}", "--headless", "--norestore",
               "--convert-to", "xlsx", "--outdir", str(outdir), str(src)]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        produced = outdir / (src.stem + ".xlsx")
        if proc.returncode != 0 or not produced.exists():
            raise RuntimeError(f"soffice failed ({proc.returncode}): {proc.stderr or proc.stdout}")
        dest = Path(out_path) if out_path is not None else src
        shutil.move(str(produced), dest)
    return dest


__all__ = ["recalculate", "soffice_path"]
