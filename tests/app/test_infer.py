"""infer.py 的单元测试（不依赖 torch：测模型说明与占位预测器）。"""

import json
from pathlib import Path

import pytest

from odplatform.app.infer import InferError, StubPredictor, load_model_card, make_predictor


def _card(tmp_path: Path) -> tuple[Path, dict]:
    run = tmp_path / "run"
    run.mkdir()
    (run / "framework" / "weights").mkdir(parents=True)
    w = run / "framework" / "weights" / "best.pt"
    w.write_bytes(b"x")
    import hashlib

    card = {
        "classes": ["3.25", "3.5"],
        "imgsz": 640,
        "thresholds": {"3.25": 0.3, "3.5": 0.3},
        "weights": {"best": "framework/weights/best.pt", "md5": hashlib.md5(b"x").hexdigest()},
        "metrics": {},
    }
    (run / "model.json").write_text(json.dumps(card), encoding="utf-8")
    return run, card


def test_load_model_card_ok(tmp_path: Path) -> None:
    run, card = _card(tmp_path)
    assert load_model_card(run / "model.json")["classes"] == card["classes"]


def test_load_model_card_missing_field(tmp_path: Path) -> None:
    run, card = _card(tmp_path)
    bad = {k: v for k, v in card.items() if k != "thresholds"}
    (run / "model.json").write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(InferError):
        load_model_card(run / "model.json")


def test_stub_predictor_deterministic() -> None:
    s = StubPredictor(["3.25", "3.5", "3.75", "4.0", "4.25"])
    p = Path("3.5/GS_1_2.jpg")
    a, b = s.predict(p), s.predict(p)
    assert a[0].grade == b[0].grade and a[0].conf == b[0].conf


def test_make_predictor_falls_back_to_stub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run, _ = _card(tmp_path)
    import sys

    monkeypatch.setitem(sys.modules, "ultralytics", None)
    pred = make_predictor(run)
    assert isinstance(pred, StubPredictor)
