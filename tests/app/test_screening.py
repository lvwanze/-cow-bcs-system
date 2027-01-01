"""screening.py 的单元测试。"""

from odplatform.app.infer import Detection
from odplatform.app.screening import FrameObs, ScreenRule, build_passes, iou, screen_frame


def _det(grade: str = "3.5", conf: float = 0.8, box: tuple = (100, 100, 500, 400)) -> Detection:
    return Detection(grade, conf, box)


def test_screen_drops_no_detection() -> None:
    assert not screen_frame([], 640, 480).kept


def test_screen_drops_edge_box() -> None:
    assert (
        screen_frame([_det(box=(2, 100, 500, 400))], 640, 480, ScreenRule(edge_tol=8)).kept is False
    )


def test_screen_drops_small_box() -> None:
    assert screen_frame([_det(box=(100, 100, 120, 110))], 640, 480).kept is False


def test_screen_keeps_good_box() -> None:
    assert screen_frame([_det()], 640, 480).kept


def test_iou_values() -> None:
    assert iou((0, 0, 10, 10), (0, 0, 10, 10)) == 1.0
    assert iou((0, 0, 10, 10), (20, 20, 30, 30)) == 0.0
    assert abs(iou((0, 0, 10, 10), (5, 0, 15, 10)) - 1 / 3) < 1e-9


def test_build_passes_links_and_splits() -> None:
    obs = [
        FrameObs(1, _det(box=(100, 100, 500, 400))),
        FrameObs(2, _det(box=(105, 102, 505, 402))),
        FrameObs(3, _det(box=(0, 0, 60, 60))),  # IoU≈0 → 断
        FrameObs(9, _det(box=(1, 1, 61, 61))),  # 帧距 6 > max_gap → 断
    ]
    passes = build_passes(obs)
    assert [len(p) for p in passes] == [2, 1, 1]


def test_build_passes_out_of_order() -> None:
    obs = [FrameObs(2, _det()), FrameObs(1, _det())]
    assert build_passes(obs)[0][0].frame_no == 1
