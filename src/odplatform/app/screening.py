"""画面筛选与帧间关联：剔除不合格画面，把相邻帧的框串成通行事件。

数据集无「尾部完整」标注，按近似口径筛：无检出、框贴边（占边长比超限）、框过小。
同一头牛的相邻帧按 IoU 贪心关联；对不上开新通行事件。
"""

from __future__ import annotations

from dataclasses import dataclass

from odplatform.app.infer import Detection


@dataclass(frozen=True)
class ScreenRule:
    """筛选参数（写死默认值，需要时可提为设置项）。

    Args:
        edge_tol: 框与图像边缘距离小于该像素数即视为贴边。
        min_box_frac: 框宽/高占图幅比例下限，低于视为过小。
    """

    edge_tol: int = 8
    min_box_frac: float = 0.05


@dataclass(frozen=True)
class ScreenVerdict:
    """一张画面的筛选结论。"""

    kept: bool
    reason: str


def screen_frame(
    dets: list[Detection], img_w: int, img_h: int, rule: ScreenRule = ScreenRule()
) -> ScreenVerdict:
    """判断一帧能否进入识别：无检出、贴边、过小都剔除（近似「无完整尾部区域」）。"""

    if not dets:
        return ScreenVerdict(False, "无检出")
    x1, y1, x2, y2 = max(dets, key=lambda d: d.conf).box
    if (
        x1 < rule.edge_tol
        or y1 < rule.edge_tol
        or x2 > img_w - rule.edge_tol
        or y2 > img_h - rule.edge_tol
    ):
        return ScreenVerdict(False, "框贴边（尾部区域可能不完整）")
    if (x2 - x1) < img_w * rule.min_box_frac or (y2 - y1) < img_h * rule.min_box_frac:
        return ScreenVerdict(False, "框过小")
    return ScreenVerdict(True, "")


def iou(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    """两个 xyxy 框的交并比。"""

    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    area_a = (a[2] - a[0]) * (a[3] - a[1])
    area_b = (b[2] - b[0]) * (b[3] - b[1])
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


@dataclass(frozen=True)
class FrameObs:
    """一头牛在某帧的一条观测（已通过筛选的帧）。"""

    frame_no: int
    det: Detection


def build_passes(
    obs: list[FrameObs], iou_thresh: float = 0.3, max_gap: int = 3
) -> list[list[FrameObs]]:
    """按帧序把同一头牛的观测贪心关联成若干通行事件。

    Args:
        obs: 同一 cow_key 的观测列表（可乱序，内部按帧号排序）。
        iou_thresh: 与上一帧框的 IoU 达到该值才算同一目标。
        max_gap: 帧号差超过该值直接断段（视为主机换了一波通过）。

    Returns:
        每个元素是一段连续观测（按帧号升序）。
    """

    ordered = sorted(obs, key=lambda o: o.frame_no)
    passes: list[list[FrameObs]] = []
    current: list[FrameObs] = []
    for o in ordered:
        if current:
            prev = current[-1]
            if o.frame_no - prev.frame_no > max_gap or iou(prev.det.box, o.det.box) < iou_thresh:
                passes.append(current)
                current = []
        current.append(o)
    if current:
        passes.append(current)
    return passes
