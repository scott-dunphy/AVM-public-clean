"""E.5 audit record and the network-import boundary."""

from __future__ import annotations

import ast
import json
from datetime import date
from pathlib import Path

import pytest

from avm.ai.audit import read_audit, record_approval, write_audit
from avm.ai.prompts import TEMPLATES, get_template
from avm.contracts import AiSettings, sha256_hex

from tests.ai.fakes import FIXED_TS, GOOD_EXTRACTION, CapturingBackend, make_provider

PKG = Path(__file__).resolve().parents[2] / "avm"
BACKENDS = PKG / "ai" / "backends"
NETWORK_MODULES = {"socket", "ssl", "http", "urllib", "requests", "httpx", "httpx2", "aiohttp", "anthropic", "urllib3"}
PINNED_HASHES = {  # template_sha256 of every prompt version; a version is never edited in place
    "mapping.v1": "054a765bcfa8f9d6f0c43113de6c317f34907b300665e17a7db516b77b2ea292",
    "extract_appraisal.v1": "0331306cbfd8e79c94f72127e9fcb023d6543894a0b0f53c05eb06cebec702fc",
    "extract_osar.v1": "7d93401220f1151d1b7ae34fb6487d0c15682bac3ef4b3f29050b3ffaffb51fe",
    "extract_appraisal.v2": "01db5ad5f492f7c0cd33cfb705be7d1f71829c62bca5bf39fcb3ba314deb6866",
    "extract_statement.v1": "b6ae88cfce350d9357d1b3d23a497e615a8b0afbe0cc0b3ad9fed8276bc695de",
    "extract_rent_roll.v1": "75bf1d160960e97c9bd470a2d18bb2246c143542ab7ad1c6e998acea8b52e16a",
    "extract_floor_plan.v1": "73b2c8f60660e3f6be07d91c6d21b7d5f44c054fe133d3e4e2e10b99774ed283",
    "extract_appraisal.v3": "d12c7ff4349ccc87f998146f44c69d9686a6df1eee2d3dc88b2e12900ee1dc3c",
    "extract_osar.v2": "5f63b8fc1e69a7f9a8b77894be8cf5aa70fd7c25544560434656e37c37d54b13",
    "extract_statement.v2": "47b47bcc55d1e55c9a3cf85737be0e7148273c92a190c259e9611531fadf2b58",
    "extract_rent_roll.v2": "53140d59e7c6d34b54bb6e9d7330e2795ee243036b87ffc7974ec9d90233ae9f",
    "extract_floor_plan.v2": "ac92931d33a278d838b36ef055e3fdc142073fc9cbf81eed9b246e26f3c4f109",
    "extract_appraisal.v4": "370b7c7536f8a908114f4c2304f5a0fcd101e9e1f7a9e544b0440dc084ce4b24",
    "extract_osar.v3": "cedb19ada892e3a1d562ffc736cc328bb6b237e76dffce18342af905e44ae844",
    "extract_statement.v3": "49de258c023aeb4d67c1d1f92715126f7d1c2e933e4c6070dfe33fd64cd1412d",
    "extract_rent_roll.v3": "f8b503d8ebd09dd2b17701c17d35682f6fdcdd8ff414f1cdbf78591ea08eea07",
    "extract_floor_plan.v3": "227a6b0b6dcd12c6bd97c1e1fd74cddea7062d837097e258b9db2d008291883e",
    "extract_unit_mix.v2": "91e534b4f04ef374c3490291cc17e5124278baa98004b34216180ddeb40a19d8",
    "extract_appraisal.v5": "9bfdc83f503416b4d497f431e0eeeb2f0fe1c20bc51a4b1b1810c4fe64de4731",
    "extract_statement.v4": "909a12723c647a3b429abd6c6547aec66c7120bc0897e7cdcfc5b15f8d43ae0e",
    "extract_rent_roll.v5": "19cebfc15d229ab4e276fa143dc0aa21208fcb41ced6abac74bc2e3902dd61db",
    "extract_floor_plan.v5": "b3db44feeca9adb98cb39aa6251156dbbf7fdb9dddd3c2b9f4d35c3c530e2764",
    "extract_unit_mix.v5": "33469126732d558933932ea6a0124df1b61eec330b4da37379d3eb7a9a9df982",
    "mapping.v2": "245153c82285bd4492db93205ede826550fa6ade78813e10034b8ecaaf9d9199",
    "extract_appraisal.v6": "50f279edfc37aa60ed4376b2084eee6ae80f614b991dd912c40b66bbdafa1939",
    "extract_appraisal.v7": "eeea49d2e4a63af19fb824ff635262127aafa9f0a0327ac79cd58e0f2eab18b8",
    "extract_osar.v4": "5ccb2cfbb1677b76746f3c6a381ca50221baf589ecfebe1ea2195b39b92a23a6",
    "extract_statement.v5": "a262df67d4a6fb86b0c11ffae409e22d50f749a497ac0a5a9416c92b9eda9192",
    "extract_statement.v6": "b34cef24f3008999b1e4f79a862e063c439f6e915906f9a48974e29d2cdaabe8",
    "extract_statement.v7": "17a94f4e065220d13e21a06147fb274d5b9ed2624a01ac6ff6635c6a9d1927bd",
    # 2026-11-24: the versions v8 / v2 replaced, and v8 / v2 themselves
    "extract_rent_roll.v7": "e235f67141f3bf127956406ec96d0f2fa407f51401ff3e297efd81fab248cb8d",
    "extract_rent_schedule.v1": "8769b61e52c388658471b6edf9ec80d287c5430eae8f956138621e2fbe39dad0",
    "extract_rent_roll.v8": "ad3ab513f19c89338182d9707fd6d29ba6e6e4903dadb8806f3cf74e3611972f",
    "extract_rent_schedule.v2": "f02ffd7b3490cedb0dafb3718b89004528ca8c8f9290b4c1df76c832bbddbea3",
}


def test_audit_record_fields(tmp_path, extraction_request):
    audit_dir = tmp_path / "extracts" / "_audit"
    backend = CapturingBackend(json.dumps(GOOD_EXTRACTION))
    prop = make_provider(backend, audit_dir=audit_dir).extract_document(extraction_request)
    path = audit_dir / f"{prop.ai_run_id}.json"
    on_disk = json.loads(path.read_text())
    for key in ("run_id", "timestamp", "task", "provider", "model_version", "prompt_template_id", "prompt_sha256",
                "request_sha256", "response_raw", "proposal", "validation_report", "file_sha256",
                "approver", "approved_at", "resulting_mapping_id", "resulting_mapping_version", "request_body"):
        assert key in on_disk, key
    rec = read_audit(path)
    assert rec.run_id == prop.ai_run_id == f"2026-11-19T15-30-00Z_{rec.request_sha256[:4]}"
    assert rec.timestamp == FIXED_TS
    assert rec.task == "extract_appraisal" and rec.provider == "capture" and rec.model_version == "capture-1"
    assert rec.prompt_template_id == "extract_appraisal.v7"
    assert rec.prompt_sha256 == get_template("extract_appraisal.v7").sha256
    assert rec.request_sha256 == sha256_hex(backend.bodies[0].decode())
    assert rec.request_body == backend.bodies[0].decode()
    assert rec.response_raw == json.dumps(GOOD_EXTRACTION)
    assert rec.proposal["fields"]["nra_sf"]["page"] == 13
    assert rec.validation_report == {"schema_valid": True}
    assert rec.file_sha256 == extraction_request.file_sha256
    assert "redaction_summary" not in on_disk and rec.redaction_summary is None  # nothing is masked
    assert rec.approver is None

    approved = record_approval(rec, approver="jdoe", approved_at=date(2026, 11, 20))
    write_audit(approved, audit_dir)
    again = read_audit(path)
    assert (again.approver, again.approved_at) == ("jdoe", date(2026, 11, 20))
    with pytest.raises(ValueError):
        record_approval(again, approver="asmith", approved_at=date(2026, 11, 21))


def test_store_requests_false_omits_body(extraction_request):
    backend = CapturingBackend(json.dumps(GOOD_EXTRACTION))
    provider = make_provider(backend, AiSettings(enabled=True, backend="capture", store_requests=False))
    provider.extract_document(extraction_request)
    assert provider.last_audit.request_body is None and provider.last_audit.request_sha256


def test_prompt_templates_versioned_and_hashed():
    assert set(TEMPLATES) == {"mapping.v1", "extract_appraisal.v1", "extract_osar.v1",
                              # prepare step (tie-out prompts): new versions, the v1 texts are unchanged
                              "extract_appraisal.v2", "extract_statement.v1", "extract_rent_roll.v1",
                              "extract_floor_plan.v1",  # floor-plan-first rent roll read (2026-11-20)
                              # v2 (2026-11-20): the PDF itself is attached; earlier texts unchanged
                              "extract_appraisal.v3", "extract_osar.v2", "extract_statement.v2",
                              "extract_rent_roll.v2", "extract_floor_plan.v2",
                              # v3: status first, rent defined, self-check before answering
                              "extract_appraisal.v4", "extract_osar.v3", "extract_statement.v3",
                              "extract_rent_roll.v3", "extract_floor_plan.v3",
                              "extract_unit_mix.v2",  # unit-mix types: the mix built from the whole roll
                              # v4: non-revenue units, rent vs all charges, statement basis, tie tolerance
                              "extract_appraisal.v5", "extract_statement.v4", "extract_rent_roll.v5",
                              "extract_floor_plan.v5", "extract_unit_mix.v5",
                              # 2026-11-20: nothing is masked, so the token rule is dropped from every live prompt
                              # (the rent-roll prompts stay on v5: their versions are in stored-read keys)
                              "mapping.v2", "extract_appraisal.v6", "extract_appraisal.v7", "extract_osar.v4",
                              "extract_statement.v5",
                              # 2026-11-21: statement amounts keep their printed sign
                              "extract_statement.v6",
                              # 2026-11-21: workbooks with several tabs / statements (Sheet: pages, R<n> rows)
                              "extract_statement.v7",
                              # 2026-11-21: document kind and dates from the first two pages (small model)
                              "classify_document.v1", "classify_document.v2", "classify_document.v3",
                              # 2026-11-21: space type / recovery structure per suite
                              "extract_rent_roll.v6",
                              "extract_statement.v8",
                              # 2026-11-21: rent for any leased space is base_rent (no double count)
                              "extract_statement.v9", "extract_statement.v10",
                                  # 2026-11-22: apartment / storage / seniors statements: commercial rent is other_income
                                  "extract_statement.v11",
                                  # 2026-11-22: the appraisal's market leasing assumptions, a read of its own
                                  "extract_appraisal_mla.v1",
                                  # v2 (2026-11-22, code review): `value` wording matches the plain-digits rule
                                  "extract_appraisal_mla.v2",
                                  # 2026-11-23: leased suites' recovery terms (tenant-by-tenant recoveries)
                                  "extract_rent_roll.v7",
                                  # 2026-11-23: MetIQ classifies the appraisal's market recovery type per space type
                                  "extract_appraisal_mla.v3", "extract_rent_schedule.v1",
                                  # 2026-11-23: tax recoveries printed on their own line (leased types)
                                  "extract_statement.v12",
                                  # 2026-11-24 (docs/RENT_ROLL_EDGE_CASES.md): lease term with no expiration date,
                                  # month-year dates, non-collateral space, suite numbers repeated across buildings;
                                  # options are never schedule steps
                                  "extract_rent_roll.v8", "extract_rent_schedule.v2",
                                  # 2026-11-26 (MLA v2 plan): profiles, terms and tenant assignments; the text-only
                                  # locate of the MLA pages; the text-only match of suites to profiles
                                  "extract_appraisal_mla.v4", "extract_ftm_mla.v1",  # FTM back-up read (2026-11-27)
                                  # 2026-11-27: the final transaction memo kind and hotel (earlier classify texts unchanged)
                                  "classify_document.v4",
                                  "locate_appraisal_mla.v1", "match_mla_profiles.v1"}
    hashes = {t.sha256 for t in TEMPLATES.values()}
    assert len(hashes) == 51 and all(len(h) == 64 for h in hashes)  # 51 distinct templates (2026-11-27: FTM read, classify v4)
    # earlier versions are never edited in place: their hashes are pinned
    assert {k: TEMPLATES[k].sha256 for k in PINNED_HASHES} == PINNED_HASHES


# Exempt on purpose: these three stay on their v5 texts, which still carry the sentence about TENANT_001-style
# tokens.  Their versions are part of the rent-roll store keys (avm.ingest.collateral RENT_ROLL_PROMPT,
# FLOOR_PLAN_PROMPT, UNIT_MIX_PROMPT), so a v6 that only dropped that sentence would force every stored rent-roll
# read to be paid for again.  The sentence is harmless now that nothing is masked (no token ever appears).
TOKEN_SENTENCE_KEPT = frozenset({"extract_floor_plan.v5", "extract_unit_mix.v5"})  # rent roll: v6 unmasked


def test_live_prompts_name_no_mask_tokens():
    """Nothing sent to MetIQ is masked, so no prompt in use mentions tokens or redaction (bar the stored-read
    exemptions above)."""
    from avm.ai.prompts import TEMPLATE_FOR_TASK

    assert TOKEN_SENTENCE_KEPT <= set(TEMPLATE_FOR_TASK.values())  # drop an entry once its task moves on
    for tid in set(TEMPLATE_FOR_TASK.values()) - TOKEN_SENTENCE_KEPT:
        t = get_template(tid)
        text = (t.system + t.user).casefold()
        assert "_001" not in text and "redact" not in text and "token" not in text and "mask" not in text, tid


def _imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(), filename=str(path))
    rel = path.relative_to(PKG.parent).with_suffix("")
    parts = list(rel.parts)
    pkg_parts = parts[:-1]  # package of a module; for __init__.py, the package itself
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.extend(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = pkg_parts[: len(pkg_parts) - node.level + 1]
                out.append(".".join(base + ([node.module] if node.module else [])))
            else:
                out.append(node.module or "")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "__import__":
            if node.args and isinstance(node.args[0], ast.Constant):
                out.append(str(node.args[0].value))
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
              and node.func.attr == "import_module" and node.args and isinstance(node.args[0], ast.Constant)):
            out.append(str(node.args[0].value))
    return out


def test_only_backends_import_network():
    """AST scan of all of ``avm/``: network modules and vendor SDKs only under ``avm/ai/backends/``."""
    files = sorted(PKG.rglob("*.py"))
    assert any(f.is_relative_to(BACKENDS) for f in files)
    offenders = []
    backend_hits = set()
    for f in files:
        for name in _imports(f):
            top = name.split(".")[0]
            # urllib.parse only splits strings; only urllib.request opens sockets.
            if name == "urllib.parse" or name.startswith("urllib.parse."):
                continue
            if top in NETWORK_MODULES:
                if f.is_relative_to(BACKENDS):
                    backend_hits.add(top)
                else:
                    offenders.append(f"{f.relative_to(PKG.parent)}: {name}")
    assert offenders == []
    assert {"urllib", "anthropic"} <= backend_hits  # the scan actually sees the backends' imports


def test_no_model_ids_or_keys_in_ai_source():
    for f in (PKG / "ai").rglob("*.py"):
        text = f.read_text()
        assert "claude-" not in text, f"{f}: hard-coded model id"
        assert "sk-ant" not in text, f"{f}: API key material"


def test_ingest_store_keys_name_the_current_prompts():
    """Derived store keys carry the prompt version, so a changed prompt is read again rather than reused."""
    from avm.ai.prompts import TEMPLATE_FOR_TASK
    from avm.ingest.collateral import FLOOR_PLAN_PROMPT, UNIT_MIX_PROMPT

    assert UNIT_MIX_PROMPT == TEMPLATE_FOR_TASK["rent_roll_mix"]
    assert FLOOR_PLAN_PROMPT == TEMPLATE_FOR_TASK["rent_roll_summary"]
    from avm.ingest.collateral import RENT_ROLL_PROMPT

    assert RENT_ROLL_PROMPT == TEMPLATE_FOR_TASK["rent_roll"]
