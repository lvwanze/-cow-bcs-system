"""档位识别的推理接线：模型说明读取、真实/占位两种预测器。

Web 层只依赖 Predictor 协议；torch 不在时退回占位预测器，保证前端流程可开发可演示。
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from odplatform.common.errors import OdpError

logger = logging.getLogger(__name__)


class InferError(OdpError):
    """推理相关失败。"""


@dataclass(frozen=True)
class Detection:
    """一帧里的一个检出：档位、置信度、框（x1,y1,x2,y2）。"""

    grade: str
    conf: float
    box: tuple[float, float, float, float]


class Predictor(Protocol):
    """对单张图输出检出列表的推理器。"""

    def predict(self, image_path: Path) -> list[Detection]: ...


def load_model_card(card_path: Path) -> dict:
    """读取 odp 的模型说明（model.json），校验必需字段。"""

    if not card_path.is_file():
        raise InferError(f"找不到模型说明：{card_path}", hint="先把训练产物放到 var/cloud-runs/ 下")
    card = json.loads(card_path.read_text(encoding="utf-8"))
    for field in ("classes", "imgsz", "thresholds", "weights", "metrics"):
        if field not in card:
            raise InferError(f"模型说明缺字段：{field}", hint=f"检查 {card_path}")
    return card


class UltralyticsPredictor:
    """真模型：ultralytics 权重 + 模型说明里的各类阈值。"""

    def __init__(self, weights_path: Path, card: dict) -> None:
        md5 = hashlib.md5(weights_path.read_bytes()).hexdigest()
        if md5 != card["weights"]["md5"]:
            raise InferError(
                f"权重 MD5 不符：期望 {card['weights']['md5']}，实际 {md5}",
                hint="权重文件可能损坏或被替换，重新从 runs 目录拷贝",
            )
        from ultralytics import YOLO  # 延迟导入：只有真推理才需要 torch

        self._model = YOLO(str(weights_path))
        self._imgsz = int(card["imgsz"])
        self._classes = list(card["classes"])
        self._thresholds = {k: float(v) for k, v in card["thresholds"].items()}
        self._name_map = {i: c for i, c in enumerate(self._classes)}

    def predict(self, image_path: Path) -> list[Detection]:
        results = self._model.predict(str(image_path), imgsz=self._imgsz, verbose=False)
        out: list[Detection] = []
        for r in results:
            names = r.names if isinstance(r.names, dict) else dict(enumerate(self._classes))
            for b in r.boxes:
                cls_name = names[int(b.cls)]
                conf = float(b.conf)
                if conf < self._thresholds.get(cls_name, 0.0):
                    continue
                x1, y1, x2, y2 = (float(v) for v in b.xyxy[0])
                out.append(Detection(cls_name, conf, (x1, y1, x2, y2)))
        return out


class StubPredictor:
    """占位预测器：按图片内容哈希给出确定性的假结果，仅用于无 torch 环境开发流程。"""

    def __init__(self, classes: list[str]) -> None:
        self._classes = classes

    def predict(self, image_path: Path) -> list[Detection]:
        digest = hashlib.md5(image_path.name.encode("utf-8")).digest()
        gi = digest[0] % len(self._classes)
        conf = 0.30 + (digest[1] % 55) / 100
        w, h = 640, 480
        return [Detection(self._classes[gi], conf, (w * 0.25, h * 0.2, w * 0.9, h * 0.85))]


def make_predictor(run_dir: Path) -> Predictor:
    """从一次训练运行目录装配预测器；缺 torch 时退回占位并记日志。"""

    card = load_model_card(run_dir / "model.json")
    weights = run_dir / card["weights"]["best"]
    try:
        return UltralyticsPredictor(weights, card)
    except ImportError:
        logger.warning("本机没有 ultralytics/torch，使用占位预测器（演示用，结果非真实）")
        return StubPredictor(list(card["classes"]))
