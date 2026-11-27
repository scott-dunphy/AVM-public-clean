"""Thin CLI: ``python -m avm.testkit.messy generate|score|verify|kinds``.

    generate --spec-dir tests/messy/specs/office_a --level heavy --seed 7 [--out avm_data/corpus]
             [--file-level osar=clean ...] [--rules my_rules.yaml]
    score    --corpus avm_data/corpus/office_a_heavy_7 --outputs <batch>/output [--standardized <batch>/standardized]
    verify   --corpus avm_data/corpus/office_a_heavy_7
    kinds

``--spec-dir`` may point at one spec folder or at a folder of spec folders.
The main ``avm`` CLI is built elsewhere; this stays deliberately small.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from avm.testkit.generate import DEFAULT_OUT, generate, verify_corpus
from avm.testkit.rules import RulesError, load_rules
from avm.testkit.spec import SPEC_FILENAME, SpecError


def _spec_dirs(p: Path) -> list[Path]:
    if (p / SPEC_FILENAME).exists() or p.suffix in (".yaml", ".yml"):
        return [p]
    return sorted(d for d in p.iterdir() if (d / SPEC_FILENAME).exists())


def _file_levels(items: list[str]) -> dict[str, str]:
    out = {}
    for it in items:
        doc, _, lvl = it.partition("=")
        if not lvl:
            raise SystemExit(f"--file-level expects doc=level, got {it!r}")
        out[doc.strip()] = lvl.strip()
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m avm.testkit.messy", description="Messy test-corpus generator")
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("generate", help="generate corpus folder(s) from spec(s)")
    g.add_argument("--spec-dir", required=True, type=Path)
    g.add_argument("--out", type=Path, default=DEFAULT_OUT)
    g.add_argument("--level", default="light")
    g.add_argument("--seed", type=int, default=0)
    g.add_argument("--file-level", action="append", default=[], metavar="DOC=LEVEL")
    g.add_argument("--rules", type=Path, default=None,
                   help="rules YAML whose levels/vocab entries are added to (or replace same-named) defaults")
    s = sub.add_parser("score", help="score pipeline outputs against a corpus")
    s.add_argument("--corpus", type=Path, default=None,
                   help="corpus folder; default <out>/<spec name>_<level>_<seed> from the options below")
    s.add_argument("--outputs", required=True, type=Path, help="folder with valuations.csv, validation.csv, bridge/")
    s.add_argument("--standardized", type=Path, default=None, help="optional standardized/ folder (C.1)")
    s.add_argument("--report", type=Path, default=None, help="where to write score.json (default <corpus>/score/score.json)")
    s.add_argument("--spec-dir", type=Path, default=None)
    s.add_argument("--out", type=Path, default=DEFAULT_OUT)
    s.add_argument("--level", default="light")
    s.add_argument("--seed", type=int, default=0)
    v = sub.add_parser("verify", help="re-read a corpus and prove every manifest defect is present")
    v.add_argument("--corpus", required=True, type=Path)
    sub.add_parser("kinds", help="list defect kinds")
    a = ap.parse_args(argv)

    if a.cmd == "kinds":
        from avm.testkit.defects import KINDS

        for k in sorted(KINDS.values(), key=lambda k: (k.stage, k.name)):
            print(f"{k.name:30s} {','.join(k.doc_types):28s} {k.summary}")
        return 0
    if a.cmd == "generate":
        try:
            rules = load_rules(extra=a.rules)
            for d in _spec_dirs(a.spec_dir):
                path = generate(d, a.out, a.level, a.seed, _file_levels(a.file_level), rules)
                m = json.loads((path / "manifest.json").read_text())
                print(f"{path}  defects={len(m['defects'])} skipped={len(m['skipped'])}")
        except (SpecError, RulesError) as exc:
            print(exc, file=sys.stderr)
            return 2
        return 0
    if a.cmd == "verify":
        bad = verify_corpus(a.corpus)
        for did, probs in bad.items():
            print(f"{did}: {'; '.join(probs)}")
        print("all defects verified" if not bad else f"{len(bad)} defect(s) failed verification")
        return 1 if bad else 0
    if a.cmd == "score":
        from avm.testkit.score import score_corpus, write_report

        corpus = a.corpus
        if corpus is None:
            if a.spec_dir is None:
                print("score needs --corpus, or --spec-dir with --out/--level/--seed", file=sys.stderr)
                return 2
            from avm.testkit.generate import corpus_name
            from avm.testkit.spec import load_spec

            corpus = a.out / corpus_name(load_spec(a.spec_dir), a.level, a.seed)
        report = score_corpus(corpus, a.outputs, a.standardized)
        path = write_report(report, a.report or corpus / "score" / "score.json")
        print(report["summary_text"])
        print(f"report: {path}")
        return 0
    return 2  # pragma: no cover


if __name__ == "__main__":
    raise SystemExit(main())
