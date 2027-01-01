"""置信度加权多数表决：多帧 → 一个档位结论 + 分歧度 + 复核标记。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from odplatform.vote.frames import FrameHit


@dataclass(frozen=True)
class VoteConfig:
    """投票的可配参数（对应系统设置里的投票项）。

    Args:
        window: 参与表决的最大帧数（取帧号最新的若干帧）；``None`` 表示整组全投。
        min_coverage: 有检出帧占组内帧数的最低比例，低于它整组判为「无法表决」。
        review_disagreement: 分歧度超过它则标记复核。
        review_min_conf: 胜出档位的加权平均分低于它则标记复核。
    """

    window: int | None = 5
    min_coverage: float = 0.6
    review_disagreement: float = 0.4
    review_min_conf: float = 0.35


@dataclass(frozen=True)
class VoteResult:
    """一头牛（或一个窗口）的表决结论。"""

    cow_key: str
    winner: str | None
    support: float
    disagreement: float
    frames_total: int
    frames_hit: int
    mean_conf: float
    needs_review: bool
    reason: str = field(default="")
    grade_scores: dict[str, float] = field(default_factory=dict)


def vote(frames: Sequence[FrameHit], total_frames: int, config: VoteConfig = VoteConfig()) -> VoteResult:
    """对同一头牛的多帧检测结论做置信度加权表决。

    Args:
        frames: 该牛的有检出帧（可乱序，按 frame_no 取窗口）。
        total_frames: 该牛送检的总帧数（含漏检帧），用于覆盖率。
        config: 投票参数。

    Returns:
        表决结论；``winner`` 为 ``None`` 表示覆盖率不足、无法表决。
    """

    coverage = (len(frames) / total_frames) if total_frames else 0.0
    if config.window is not None and len(frames) > config.window:
        ordered = sorted(frames, key=lambda f: (f.frame_no is None, f.frame_no or 0))
        frames = ordered[-config.window :]
    n_hit = len(frames)
    if coverage < config.min_coverage:
        return VoteResult(
            cow_key=frames[0].cow_key if frames else "",
            winner=None,
            support=0.0,
            disagreement=1.0,
            frames_total=total_frames,
            frames_hit=n_hit,
            mean_conf=0.0,
            needs_review=True,
            reason=f"覆盖率 {coverage:.2f} 低于 {config.min_coverage}",
        )
    scores: dict[str, float] = {}
    for f in frames:
        scores[f.grade] = scores.get(f.grade, 0.0) + max(f.conf, 0.0)
    weight_sum = sum(scores.values())
    if weight_sum <= 0:  # 全部置信度为 0 的退化情形：等权计数
        scores = {g: sum(1 for f in frames if f.grade == g) for g in {f.grade for f in frames}}
        weight_sum = sum(scores.values())
    # 平分裁决：加权分高者 → 档位中位数更接近组内均值者 → 档位名序
    mean_idx = sum(_grade_weight(f) for f in frames) / n_hit if n_hit else 0.0
    winner = _pick(scores, mean_idx, frames)
    support = scores[winner] / weight_sum
    disagreement = 1.0 - support
    hit_confs = [f.conf for f in frames if f.grade == winner]
    mean_conf = sum(hit_confs) / len(hit_confs) if hit_confs else 0.0
    review = disagreement > config.review_disagreement or mean_conf < config.review_min_conf
    reason_bits = []
    if disagreement > config.review_disagreement:
        reason_bits.append(f"分歧度 {disagreement:.2f}")
    if mean_conf < config.review_min_conf:
        reason_bits.append(f"胜出均分 {mean_conf:.2f}")
    return VoteResult(
        cow_key=frames[0].cow_key,
        winner=winner,
        support=support,
        disagreement=disagreement,
        frames_total=total_frames,
        frames_hit=n_hit,
        mean_conf=mean_conf,
        needs_review=review,
        reason="、".join(reason_bits),
        grade_scores=dict(scores),
    )


def _grade_weight(f: FrameHit) -> float:
    """档位序号（用于裁决），解析失败记 0。"""

    try:
        return float(f.grade)
    except ValueError:
        return 0.0


def _pick(scores: dict[str, float], mean_idx: float, frames: Sequence[FrameHit]) -> str:
    """选出胜出档位：加权分最高；平分时取最接近组内档位均值者；再平按名称序。"""

    best = max(scores.values())
    tied = sorted(g for g, s in scores.items() if s == best)
    if len(tied) == 1:
        return tied[0]
    return min(tied, key=lambda g: (abs((_safe_float(g) or mean_idx) - mean_idx), g))


def _safe_float(value: str) -> float | None:
    try:
        return float(value)
    except ValueError:
        return None
