"""frames.py 的单元测试。"""

from odplatform.vote.frames import parse_sample_id, within_one

GRADES = ("3.25", "3.5", "3.75", "4.0", "4.25")


def test_parse_gs_cow() -> None:
    assert parse_sample_id("3.5/GS_1028_7.jpg") == ("GS_1028", 7)


def test_parse_ym_cow() -> None:
    assert parse_sample_id("4.0/YM_17_120.jpg") == ("YM_17", 120)


def test_parse_single_image() -> None:
    assert parse_sample_id("3.75/L-i1036.jpg") == ("L-i1036", None)


def test_parse_unknown_stem() -> None:
    assert parse_sample_id("3.25/weird_name.png") == ("weird_name", None)


def test_within_one() -> None:
    assert within_one("3.5", "3.75", GRADES)
    assert within_one("4.25", "4.25", GRADES)
    assert not within_one("3.25", "3.75", GRADES)
    assert not within_one("3.25", "4.0", GRADES)
