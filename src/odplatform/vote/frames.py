"""单帧检测结果与文件名来源解析。"""

from __future__ import annotations

import re
from dataclasses import dataclass

# GS_1003_7 / YM_1003_7：牧场前缀_牛只编号_帧号；L-i1036 / R-i1036：单张图，自成一组
_COW_PATTERN = re.compile(r"^(GS|YM)_(\d+)_(\d+)$")
_SINGLE_PATTERN = re.compile(r"^[LR]-i\d+$")


@dataclass(frozen=True)
class FrameHit:
    """一帧里对同一头牛的一次检测结论。

    Args:
        image: 样本编号，形如 ``3.5/GS_1028_1.jpg``（类别目录/文件名）。
        cow_key: 牛只分组键，如 ``GS_1028``；单张图用去掉扩展名的文件名本身。
        frame_no: 帧号；单张图为 ``None``。
        grade: 识别出的档位（类别名）。
        conf: 该框的置信度；漏检帧为 ``0.0``。
    """

    image: str
    cow_key: str
    frame_no: int | None
    grade: str
    conf: float


def parse_sample_id(sample_id: str) -> tuple[str, int | None]:
    """从样本编号解析牛只分组键与帧号。

    Args:
        sample_id: 形如 ``3.5/GS_1028_1.jpg`` 的样本编号。

    Returns:
        (分组键, 帧号)。无法识别来源的文件名以去扩展名后的整体自成一组（帧号 ``None``）。
    """

    stem = sample_id.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    m = _COW_PATTERN.match(stem)
    if m:
        return f"{m.group(1)}_{m.group(2)}", int(m.group(3))
    if _SINGLE_PATTERN.match(stem):
        return stem, None
    return stem, None


def grade_index(grade: str, grades: tuple[str, ...]) -> int:
    """档位在其有序序列中的下标；档位名按数值排序，用于「相差不超过一档」判断。"""

    return grades.index(grade)


def within_one(a: str, b: str, grades: tuple[str, ...]) -> bool:
    """两个档位是否相同或相邻（有序档位下标差不超过 1）。"""

    return abs(grade_index(a, grades) - grade_index(b, grades)) <= 1
