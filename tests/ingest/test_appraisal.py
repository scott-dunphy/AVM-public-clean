from __future__ import annotations

import hashlib
import json

from avm.contracts import Approach
from tests.ingest.helpers import assemble, golden_office_input, make_data_root
from avm.ingest.appraisal import load_extract


def _extract_path(root):
    return root / "properties" / "office_001" / "origination" / "appraisal_extract.json"


def test_unreviewed_extract_blocks_index(tmp_path):
    root = make_data_root(tmp_path, "office_001")
    p = _extract_path(root)
    data = json.loads(p.read_text())
    data.update(status="draft", reviewed_by=None, reviewed_at=None)
    p.write_text(json.dumps(data))
    ld = load_extract(p)
    assert not ld.usable and [f.rule_code for f in ld.flags] == ["V-APP-01"] and ld.flags[0].approach is Approach.INDEX
    g = golden_office_input()
    inp, flags = assemble(root, "office_001", g.assumptions, g.ncreif)
    app = [f for f in flags if f.rule_code == "V-APP-01"]
    assert app and app[0].severity.value == "fail" and app[0].approach is Approach.INDEX
    assert inp.origination is None  # no index approach and no bridge
    assert inp.confidence[Approach.INDEX] == 0.0 and inp.confidence[Approach.DCF] == 1.0
    assert any(d.flag_code == "V-APP-01" for d in inp.confidence_deductions)
    assert inp.cohorts == g.cohorts  # the rest of the loan still assembles


def test_sha_mismatch(tmp_path):
    root = make_data_root(tmp_path, "office_001")
    pdf = _extract_path(root).parent / "appraisal.pdf"
    pdf.write_bytes(b"%PDF-1.4 not the appraisal that was reviewed")
    ld = load_extract(_extract_path(root), pdf)
    assert ld.pdf_sha256 == hashlib.sha256(pdf.read_bytes()).hexdigest()
    assert [f.rule_code for f in ld.flags] == ["V-APP-01"] and "sha256" in ld.flags[0].message
    g = golden_office_input()
    inp, flags = assemble(root, "office_001", g.assumptions, g.ncreif, pdf_sha256=ld.pdf_sha256)
    assert inp.origination is None and "V-APP-01" in {f.rule_code for f in flags}
    # matching hash passes the gate
    good = json.loads(_extract_path(root).read_text())["appraisal_sha256"]
    inp2, flags2 = assemble(root, "office_001", g.assumptions, g.ncreif, pdf_sha256=good)
    assert inp2.origination == g.origination and "V-APP-01" not in {f.rule_code for f in flags2}


def test_origination_rent_is_netted_when_stated_before_vacancy():
    from avm.contracts import AppraisalExtract
    from avm.ingest.appraisal import build_origination
    from tests.ingest.helpers import GOLDEN

    ex = AppraisalExtract.model_validate(json.loads((GOLDEN / "office_001" / "appraisal_extract.json").read_text()))
    assert build_origination(ex).rent_and_recoveries_net.value == 1_320_000  # adds up to EGI: used as stated
    gross = ex.model_copy(update={"base_rent": ex.base_rent.model_copy(update={"value": 1_400_000})})
    o = build_origination(gross)
    assert o.rent_and_recoveries_net.value == 1_375_000 - 55_000  # EGI - other income
    assert "before vacancy" in (o.rent_and_recoveries_net.prov.note or "")

