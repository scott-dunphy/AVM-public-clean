"""``avm rates`` (docs/LOAN_SCHEDULE_PLAN.md 4.5) and the floating loan's input hash under each snapshot.  No network:
the fetch is replaced by a fake HTTP layer; the Chatham check reads a CSV written here."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest
from typer.testing import CliRunner

from avm.cli import loan_stage
from avm.cli.main import app
from avm.reference import rates as ref
from tests.cli.conftest import LABEL, make_root
from tests.cli.test_batch_loans import TERMS, _template
from tests.reference.test_rates import CD, eris_csv

runner = CliRunner()
FLOAT = dict(TERMS["office_001"], loan_id="float_001", rate_type="floating", index="term_sofr_1m", spread=0.025,
             floating_amort_basis="recast_each_reset", day_count="actual_360")
FLOAT.pop("note_rate", None)


def _cli(root, *args):
    return runner.invoke(app, ["--data-root", str(root), "rates", *args])


def test_import_stores_a_snapshot_and_refuses_a_bad_one(tmp_path):
    f = tmp_path / "eris.csv"
    f.write_bytes(eris_csv())
    r = _cli(tmp_path, "import", str(f), "--curve-date", CD.isoformat(), "--source", "manual")
    assert r.exit_code == 0, r.output
    assert ref.load_meta(tmp_path, "sofr", CD).source == "manual"
    bad = tmp_path / "bad.csv"
    bad.write_bytes(b"Day,Factor\n")
    r2 = _cli(tmp_path, "import", str(bad), "--curve-date", CD.isoformat())
    assert r2.exit_code == 2 and "refused" in r2.output


def test_chatham_check_counts_points_beyond_tolerance_and_records_them(tmp_path):
    ref.store(tmp_path, "sofr", eris_csv(rate=0.04), curve_date=CD, source="eris", url=None,
              fetched_at=__import__("datetime").datetime(2026, 11, 25, tzinfo=__import__("datetime").UTC))
    chatham = tmp_path / "chatham.csv"
    rows = [f"{(CD + timedelta(days=30 * i)).isoformat()},{0.04 if i < 3 else 0.045}" for i in range(6)]
    chatham.write_text("date,rate\n" + "\n".join(rows) + "\n")
    r = _cli(tmp_path, "check", str(chatham), "--curve-date", CD.isoformat())
    assert r.exit_code == 0, r.output
    chk = ref.load_meta(tmp_path, "sofr", CD).chatham_check
    assert chk["points"] == 6 and chk["points_over"] == 3 and chk["max_diff_bp"] > 10


def test_the_floating_loans_hash_moves_with_the_pinned_curve_and_the_fixed_loans_do_not(tmp_path):
    root = make_root(tmp_path, loans=("office_001",))
    _template(root, {"office_001": TERMS["office_001"], "float_001": FLOAT})
    ref.store(root, "sofr", eris_csv(curve_date=date(2026, 10, 1), rate=0.04), curve_date=date(2026, 10, 1),
              source="eris", url=None, fetched_at=__import__("datetime").datetime(2026, 10, 2, tzinfo=__import__("datetime").UTC))
    ref.store(root, "sofr", eris_csv(curve_date=date(2026, 10, 15), rate=0.05), curve_date=date(2026, 10, 15),
              source="eris", url=None, fetched_at=__import__("datetime").datetime(2026, 10, 16, tzinfo=__import__("datetime").UTC))
    bdir = root / "batches" / LABEL
    as_of = date(2026, 10, 20)
    from avm.contracts.config import Config

    cfg = Config()

    def hashes(pinned):
        src = loan_stage.RateSource(root, pinned=pinned)
        return {lid: loan_stage.input_hash_for(bdir, lid, as_of, cfg, rates=src)
                for lid in ("office_001", "float_001")}

    a = hashes(date(2026, 10, 1))
    b = hashes(date(2026, 10, 15))
    assert a["office_001"] == b["office_001"]  # fixed: unchanged by a new snapshot
    assert a["float_001"] != b["float_001"]  # floating: the curve is inside the hash
    assert hashes(date(2026, 10, 1)) == a  # the same pinned curve: the same hash every time
