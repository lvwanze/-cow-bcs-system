"""voting.py 的单元测试。"""

from odplatform.vote.frames import FrameHit
from odplatform.vote.voting import VoteConfig, vote


def _hits(*pairs: tuple[str, float]) -> list[FrameHit]:
    return [
        FrameHit(f"3.5/GS_1_{i}.jpg", "GS_1", i, g, c) for i, (g, c) in enumerate(pairs, 1)
    ]


def test_majority_wins() -> None:
    r = vote(_hits(("3.5", 0.5), ("3.5", 0.6), ("3.75", 0.55)), 3)
    assert r.winner == "3.5"
    assert not r.needs_review


def test_confidence_weighted_beats_count() -> None:
    # 按帧数 3.5 有 2 票，但 3.75 单帧高分加权反超需要更强证据：这里验证加权确实参与
    r = vote(_hits(("3.5", 0.30), ("3.5", 0.28), ("3.75", 0.90), ("3.75", 0.92)), 4)
    assert r.winner == "3.75"


def test_low_coverage_abstains() -> None:
    r = vote(_hits(("3.5", 0.9)), 5, VoteConfig(min_coverage=0.6))
    assert r.winner is None
    assert r.needs_review
    assert "覆盖率" in r.reason


def test_high_disagreement_review() -> None:
    r = vote(_hits(("3.5", 0.5), ("3.75", 0.52), ("4.0", 0.51)), 3, VoteConfig(review_disagreement=0.4))
    assert r.winner == "3.75"
    assert r.needs_review


def test_window_keeps_latest_frames() -> None:
    hits = [FrameHit(f"3.5/GS_2_{i}.jpg", "GS_2", i, g, 0.9) for i, g in enumerate(
        ["3.5", "3.5", "3.5", "3.5", "4.25", "4.25", "4.25"], 1)]
    r = vote(hits, 7, VoteConfig(window=3, min_coverage=0.4))
    assert r.winner == "4.25"  # 只投最新 3 帧
    assert r.frames_hit == 3


def test_tie_prefers_near_mean() -> None:
    r = vote(_hits(("3.5", 0.5), ("3.75", 0.5)), 2)
    assert r.winner in ("3.5", "3.75")
    assert abs(r.support - 0.5) < 1e-9


def test_coverage_before_window_trim() -> None:
    # 12 帧全有检出、总帧 12：窗口 5 不应把覆盖率压到 0.42
    hits = [FrameHit(f"3.5/GS_3_{i}.jpg", "GS_3", i, "3.5", 0.9) for i in range(1, 13)]
    r = vote(hits, 12, VoteConfig(window=5, min_coverage=0.6))
    assert r.winner == "3.5"
    assert not r.needs_review
    assert r.frames_hit == 5  # 实际参与表决的是最新 5 帧


def test_empty_frames_zero_total() -> None:
    r = vote([], 0)
    assert r.winner is None
    assert r.needs_review
