"""
Streamlit AppTest UI & access-control regression tests (H2, S2, H3).
"""

import json
import sys
from pathlib import Path

import pytest

from src.annotation.auth import AuthError, hash_token
from src.annotation.prelabel import wilson_ci
from src.annotation.store import AnnotationStore
from src.schema import Generation, Item
from src.schema_version import CODEBOOK_VERSION, SCHEMA_VERSION


def _setup_run(tmp_path: Path):
    run_dir = tmp_path / "outputs" / "ui_test_run"
    (run_dir / "generations").mkdir(parents=True)
    items_path = tmp_path / "items.jsonl"
    ev_path = tmp_path / "evidence.jsonl"
    cfg_path = tmp_path / "annotation.yaml"
    tok_path = tmp_path / "tokens.json"

    item = Item(
        schema_version=SCHEMA_VERSION,
        item_id="gen_0001",
        domain="general",
        question_bn="বাংলাদেশের রাজধানী কোনটি?",
        question_banglish="Bangladesh er rajdhani konti?",
        gold_answer="ঢাকা",
        evidence_id="ev_gen_0001",
        answer_type="entity",
        risk_tag="normal",
        split="dev",
        group_key="g1",
    )
    items_path.write_text(item.model_dump_json() + "\n", encoding="utf-8")
    ev_path.write_text(
        json.dumps({"schema_version": SCHEMA_VERSION, "evidence_id": "ev_gen_0001", "text": "বাংলাদেশের রাজধানী ঢাকা শহর।", "source_url_or_id": "https://example.org", "source_date": "2026-01-01", "domain": "general"}) + "\n",
        encoding="utf-8",
    )
    gen = Generation(
        schema_version=SCHEMA_VERSION,
        run_id="ui_test_run",
        generation_id="gid_ui_001",
        item_id="gen_0001",
        language="bn",
        condition="C1",
        model_id="dummy_secret_model",
        model_version="v1",
        prompt="p",
        prompt_hash="ph",
        prompt_tokens=5,
        response="ঢাকা",
        response_tokens=1,
    )
    (run_dir / "generations" / "generations.jsonl").write_text(gen.model_dump_json() + "\n", encoding="utf-8")
    cfg_path.write_text("auth:\n  enabled: true\n  provider: token\nrandomize_order: false\n", encoding="utf-8")
    tok_path.write_text(
        json.dumps(
            {
                "tokens": [
                    {"annotator_id": "human_1", "role": "annotator", "token_hash": hash_token("secret_ann")},
                    {"annotator_id": "adj_1", "role": "adjudicator", "token_hash": hash_token("secret_adj")},
                ]
            }
        ),
        encoding="utf-8",
    )
    return run_dir, items_path, ev_path, cfg_path, tok_path


def test_app_ui_blinded_annotator_and_adjudication_access(tmp_path, monkeypatch):
    AppTest = pytest.importorskip("streamlit.testing.v1").AppTest
    run_dir, items_path, ev_path, cfg_path, tok_path = _setup_run(tmp_path)

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "app.py",
            "--run-id", "ui_test_run",
            "--output-dir", str(tmp_path / "outputs"),
            "--items", str(items_path),
            "--evidence", str(ev_path),
            "--config", str(cfg_path),
            "--tokens", str(tok_path),
        ],
    )
    from pathlib import Path

    app_path = str(Path(__file__).resolve().parent.parent / "src" / "annotation" / "app.py")
    at = AppTest.from_file(app_path).run()
    assert not at.exception

    # Wrong token fails cleanly
    at.text_input[0].set_value("wrong_token").run()
    at.button[0].click().run()
    assert len(at.error) >= 1

    # Valid annotator signs in -> blinded view (no model identity, no Adjudication Queue)
    at.text_input[0].set_value("secret_ann").run()
    at.button[0].click().run()
    assert not at.exception
    sidebar_md = " ".join(el.value for el in at.sidebar.markdown)
    assert "human_1" in sidebar_md
    assert "dummy_secret_model" not in " ".join(el.value for el in at.markdown)
    assert len(at.sidebar.radio) == 0  # Annotator cannot switch to Adjudication Queue

    # Submit human label
    at.button(key="FormSubmitter:form_gid_ui_001-Save").click().run()
    assert not at.exception
    ann_file = run_dir / "annotations" / "annotations.jsonl"
    assert ann_file.exists()
    saved = json.loads(ann_file.read_text(encoding="utf-8").splitlines()[0])
    assert saved["annotator_id"] == "human_1"
    assert saved["labeler_type"] == "human"
    assert saved["verified_by_human"] is True


def test_render_adjudication_queue_blocks_annotator_role(tmp_path):
    from src.annotation.app import render_adjudication_queue

    store = AnnotationStore(tmp_path)
    with pytest.raises(AuthError, match="Access denied"):
        render_adjudication_queue(store, [], {}, {}, "human_1", CODEBOOK_VERSION, role="annotator")
    store.close()


def test_prelabel_wilson_ci():
    low, high = wilson_ci(0, 200)
    assert low == 0.0
    assert 0.01 < high < 0.03
