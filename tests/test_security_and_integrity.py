"""
Regression tests for Stage 1 (Security & Hygiene: S1, S2, S3) and
Stage 2 (Scientific Integrity & Provenance: I1, I2).
"""

import json
import re
from pathlib import Path

import pytest

from src.annotation.auth import AuthError, registered_annotator_ids
from src.eval.metrics import summarize_labeler_provenance
from src.schema_version import SCHEMA_VERSION


def test_secret_scan_detects_leaks_and_passes_repo(tmp_path):
    from scripts.secret_scan import scan_tree

    # Repo itself must pass cleanly
    assert scan_tree(".") == []

    # Synthetic workspace with a leaked OpenRouter-like key must fail
    (tmp_path / ".gitignore").write_text(".env\n", encoding="utf-8")
    (tmp_path / ".dockerignore").write_text(".env\n", encoding="utf-8")
    (tmp_path / "leak.txt").write_text("key = " + "sk-or-v1-" + ("x" * 32) + "\n", encoding="utf-8")
    findings = scan_tree(tmp_path)
    assert any("OpenRouter API key" in f for f in findings)


def test_make_annotator_token_stores_salted_hash_only(tmp_path):
    from scripts.make_annotator_token import add_token_entry
    from src.annotation.auth import authenticate_with_role

    tokens_file = tmp_path / "annotation_tokens.json"
    plaintext = add_token_entry("real_human_1", role="annotator", tokens_path=tokens_file)

    raw_text = tokens_file.read_text(encoding="utf-8")
    assert plaintext not in raw_text
    assert "pbkdf2_sha256$" in raw_text

    uid, role = authenticate_with_role(plaintext, {"enabled": True, "provider": "token"}, tokens_file)
    assert uid == "real_human_1"
    assert role == "annotator"
    assert "real_human_1" in registered_annotator_ids(tokens_file)


def test_anonymous_release_scrubs_identifying_strings(tmp_path):
    from scripts.make_anonymous_release import scrub_text, verify_anonymous_release

    sample = (
        "Repo: https://github.com/HippomasAKiB1/matibhrom\n"
        "Author: Akib Hasan Pyil at ELITE Research Lab LLC\n"
        r"Path: C:\Users\AKiB\matibhrom and D:\GG\MikTex\bin"
    )
    scrubbed = scrub_text(sample)
    (tmp_path / "README.md").write_text(scrubbed, encoding="utf-8")
    assert verify_anonymous_release(tmp_path) == []


def test_schema_migration_1_0_to_1_1_reclassifies_fabricated_human_records():
    from scripts.migrate_schema import migrate_record

    for fake_id in ("human_expert_1", "expert_evaluator"):
        old_ann = {
            "schema_version": "1.0.0",
            "codebook_version": "1.0.0",
            "generation_id": "gen_123",
            "annotator_id": fake_id,
            "labeler_type": "human",
            "correctness": "correct",
            "hallucination": "no",
            "error_type": "none",
            "abstention_status": "none",
            "tier2_abstention_candidate": False,
            "notes": "Standardized gold-verified evaluation",
            "timestamp": "2026-01-01T00:00:00Z",
            "is_overlap": False,
            "verified_by_human": True,
        }
        migrated = migrate_record(old_ann, "annotation", target_version=SCHEMA_VERSION)
        assert migrated["schema_version"] == SCHEMA_VERSION
        assert migrated["labeler_type"] == "rule"
        assert migrated["verified_by_human"] is False
        assert migrated["annotator_id"] == "rule:substring_v1"


def test_no_fabricated_human_annotations_in_repo():
    """Verify every active annotation file contains zero unregistered human records
    and zero fabricated `human_expert_1`/`expert_evaluator` records anywhere."""
    tokens_path = Path("configs/annotation_tokens.json")
    registered = registered_annotator_ids(tokens_path) if tokens_path.exists() else set()

    outputs_dir = Path("outputs")
    if not outputs_dir.exists():
        return

    for ann_file in outputs_dir.rglob("*.jsonl"):
        if "annotation" not in ann_file.name:
            continue
        is_legacy = "_legacy_unvalidated" in ann_file.parts
        for idx, line in enumerate(ann_file.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            if not line.strip():
                continue
            rec = json.loads(line)
            assert rec.get("annotator_id") not in {"human_expert_1", "expert_evaluator"}, (
                f"Unmigrated fabricated annotator_id in {ann_file}:{idx}"
            )
            if not is_legacy and rec.get("labeler_type") == "human":
                assert rec.get("annotator_id") in registered, (
                    f"Unregistered human annotator_id {rec.get('annotator_id')!r} in active file {ann_file}:{idx}"
                )


def test_only_annotation_app_writes_human_labeler_type():
    """Verify no production/evaluation script other than src/annotation/app.py constructs Annotation(..., labeler_type='human')."""
    import ast

    allowed = {
        Path("src/annotation/app.py").as_posix(),
        Path("scripts/ci_smoke.py").as_posix(),
    }
    for folder in ("src", "scripts"):
        for py_file in Path(folder).rglob("*.py"):
            if "_legacy" in py_file.parts:
                continue
            rel = py_file.as_posix()
            if rel in allowed:
                continue
            tree = ast.parse(py_file.read_text(encoding="utf-8", errors="ignore"), filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.keyword) and node.arg == "labeler_type":
                    if isinstance(node.value, ast.Constant) and node.value.value == "human":
                        raise AssertionError(f"Forbidden labeler_type='human' keyword arg in {rel}")
                if isinstance(node, ast.Dict):
                    for k, v in zip(node.keys, node.values):
                        if (
                            isinstance(k, ast.Constant)
                            and k.value == "labeler_type"
                            and isinstance(v, ast.Constant)
                            and v.value == "human"
                        ):
                            raise AssertionError(f"Forbidden labeler_type='human' dict literal in {rel}")


def test_summarize_labeler_provenance_refuses_to_treat_rule_as_human():
    rule_records = [
        {"labeler_type": "rule", "verified_by_human": False},
        {"labeler_type": "llm", "verified_by_human": False},
    ]
    prov = summarize_labeler_provenance(rule_records)
    assert prov["is_human_verified"] is False
    assert prov["human"] == 0
    assert prov["rule"] == 1
    assert prov["llm"] == 1
