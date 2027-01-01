"""记录编排：导入 → 逐帧识别 → 筛选 → 帧间关联 → 多帧表决 → 入库。"""

from __future__ import annotations

import json
import logging
import re
import shutil
import sqlite3
from pathlib import Path

from odplatform.app.db import GRADES, get_setting, log_operation
from odplatform.app.infer import Detection, Predictor
from odplatform.app.screening import FrameObs, ScreenRule, build_passes, screen_frame
from odplatform.common.paths import area_dir
from odplatform.vote.frames import FrameHit, parse_sample_id
from odplatform.vote.voting import VoteConfig, vote

logger = logging.getLogger(__name__)


def upload_dir() -> Path:
    """上传画面存放目录：<工作区>/var/app_uploads（只存路径，库里不存二进制）。"""

    d = area_dir("var") / "app_uploads"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _settings_to_config(conn: sqlite3.Connection) -> VoteConfig:
    window = int(get_setting(conn, "vote_window"))
    return VoteConfig(
        window=window if window > 0 else None,
        min_coverage=float(get_setting(conn, "vote_min_coverage")),
        review_disagreement=float(get_setting(conn, "review_disagreement")),
        review_min_conf=float(get_setting(conn, "review_min_conf")),
    )


def create_record(
    conn: sqlite3.Connection, source_kind: str, model_ref: str, note: str = ""
) -> int:
    """开一条检测记录，返回 id。"""
    thresholds = ""
    cur = conn.execute(
        "INSERT INTO records(created_at, source_kind, model_ref, conf_thresholds, note)"
        " VALUES (datetime('now','localtime'), ?, ?, ?, ?)",
        (source_kind, model_ref, thresholds, note),
    )
    conn.commit()
    return int(cur.lastrowid)


def ingest_image(
    conn: sqlite3.Connection,
    record_id: int,
    src: Path,
    predictor: Predictor,
    img_size: tuple[int, int] = (640, 480),
    cow_override: str = "",
) -> int:
    """收一张图：存文件、识别、筛选、写 bcs_results。返回 image_id。

    牛只归属优先级：显式选择（cow_override，牛场主流程）→ 文件名规律解析
    （数据集/按编号存档的牧场）→ 批次匿名牛（REC_<record_id>，一次上传视为同一头）。
    """

    dst = upload_dir() / f"r{record_id}_{src.name}"
    if not dst.exists():
        shutil.copyfile(src, dst)
    dets = predictor.predict(dst)
    if img_size == (640, 480):  # 未显式传尺寸时读真实图幅
        from PIL import Image

        with Image.open(dst) as im:
            img_size = im.size
    verdict = screen_frame(dets, img_size[0], img_size[1], ScreenRule())
    # 解析用原始文件名（去掉入库时加的 r<record>_ 前缀），否则牛只编号被污染
    original_name = dst.name.removeprefix(f"r{record_id}_")
    parsed_key, frame_no = parse_sample_id(original_name)
    if cow_override:
        cow_key = cow_override
    elif parsed_key == original_name.rsplit(".", 1)[0]:
        # 文件名不符合任何已知规律：整批视作同一头匿名牛
        cow_key = f"REC_{record_id}"
    else:
        cow_key = parsed_key
    cur = conn.execute(
        "INSERT INTO images(record_id, path, cow_key, frame_no, kept, drop_reason)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (record_id, str(dst), cow_key, frame_no, int(verdict.kept), verdict.reason),
    )
    image_id = int(cur.lastrowid)
    for d in dets:
        conn.execute(
            "INSERT INTO bcs_results(image_id, grade, conf, box) VALUES (?, ?, ?, ?)",
            (image_id, d.grade, d.conf, ",".join(str(v) for v in d.box)),
        )
    conn.execute("INSERT OR IGNORE INTO cows(cow_key) VALUES (?)", (cow_key,))
    conn.commit()
    return image_id


def vote_record(conn: sqlite3.Connection, record_id: int) -> int:
    """对该记录已筛选通过的帧做关联+表决，写 passes 与 vote_results，返回表决条数。"""

    rows = conn.execute(
        "SELECT i.id, i.cow_key, i.frame_no, b.grade, b.conf, b.box FROM images i"
        " JOIN bcs_results b ON b.image_id = i.id"
        " WHERE i.record_id = ? AND i.kept = 1 ORDER BY i.cow_key, i.frame_no",
        (record_id,),
    ).fetchall()
    total_by_cow = {
        r["cow_key"]: r["n"]
        for r in conn.execute(
            "SELECT cow_key, COUNT(*) AS n FROM images WHERE record_id = ? AND kept = 1 GROUP BY cow_key",
            (record_id,),
        )
    }
    by_cow: dict[str, list[FrameObs]] = {}
    for r in rows:
        box = tuple(float(v) for v in r["box"].split(","))
        by_cow.setdefault(r["cow_key"], []).append(
            FrameObs(r["frame_no"] or 0, Detection(r["grade"], r["conf"], box))
        )
    cfg = _settings_to_config(conn)
    n_votes = 0
    for cow_key, obs in by_cow.items():
        for seg in build_passes(obs):
            cur = conn.execute(
                "INSERT INTO passes(cow_key, record_id, started_at) VALUES (?, ?, datetime('now','localtime'))",
                (cow_key, record_id),
            )
            pass_id = int(cur.lastrowid)
            hits = [
                FrameHit(f"{cow_key}#{o.frame_no}", cow_key, o.frame_no, o.det.grade, o.det.conf)
                for o in seg
            ]
            result = vote(hits, total_by_cow.get(cow_key, len(seg)), cfg)
            conn.execute(
                "INSERT INTO vote_results(pass_id, winner, support, disagreement, frames_total,"
                " frames_hit, needs_review, reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    pass_id,
                    result.winner,
                    result.support,
                    result.disagreement,
                    result.frames_total,
                    result.frames_hit,
                    int(result.needs_review),
                    result.reason,
                ),
            )
            n_votes += 1
    conn.commit()
    log_operation(conn, "system", "vote", f"record={record_id} votes={n_votes}")
    return n_votes


def review_queue(conn: sqlite3.Connection, limit: int = 50) -> list[dict]:
    """待复核清单：needs_review 优先、分歧度降序；带帧级证据。"""

    rows = conn.execute(
        "SELECT v.id, v.pass_id, p.cow_key, p.record_id, v.winner, v.support, v.disagreement,"
        " v.frames_total, v.frames_hit, v.reason FROM vote_results v JOIN passes p ON p.id = v.pass_id"
        " WHERE v.needs_review = 1 ORDER BY v.disagreement DESC LIMIT ?",
        (limit,),
    ).fetchall()
    out = []
    for r in rows:
        frame_rows = conn.execute(
            "SELECT i.path, i.frame_no, b.grade, b.conf FROM images i JOIN bcs_results b ON b.image_id = i.id"
            " WHERE i.record_id = ? AND i.cow_key = ? AND i.kept = 1"
            " ORDER BY i.frame_no",
            (r["record_id"], r["cow_key"]),
        ).fetchall()
        d = dict(r)
        d["frames"] = [dict(f) for f in frame_rows]
        out.append(d)
    return out


def submit_review(
    conn: sqlite3.Connection, vote_result_id: int, final_grade: str, reviewer: str
) -> None:
    """提交人工复核：修正档位留痕；final 与 winner 不同即修正。"""

    if final_grade not in GRADES:
        raise ValueError(f"非法档位：{final_grade}，可选：{', '.join(GRADES)}")
    row = conn.execute("SELECT winner FROM vote_results WHERE id = ?", (vote_result_id,)).fetchone()
    if row is None:
        raise ValueError(f"没有表决结果 {vote_result_id}")
    conn.execute(
        "INSERT INTO reviews(vote_result_id, original_grade, final_grade, reviewer, created_at)"
        " VALUES (?, ?, ?, ?, datetime('now','localtime'))",
        (vote_result_id, row["winner"] or "", final_grade, reviewer),
    )
    conn.execute("UPDATE vote_results SET needs_review = 0 WHERE id = ?", (vote_result_id,))
    conn.commit()
    log_operation(conn, reviewer, "review", f"vote={vote_result_id} -> {final_grade}")


def cow_history(conn: sqlite3.Connection, cow_key: str) -> list[dict]:
    """一头牛的历次档位（按表决时间升序），供个体曲线。"""

    rows = conn.execute(
        "SELECT v.id AS vote_id, v.winner, v.disagreement, v.frames_hit, p.started_at,"
        " (SELECT final_grade FROM reviews r WHERE r.vote_result_id = v.id ORDER BY r.id DESC LIMIT 1) AS reviewed"
        " FROM vote_results v JOIN passes p ON p.id = v.pass_id WHERE p.cow_key = ?"
        " ORDER BY p.id",
        (cow_key,),
    ).fetchall()
    return [dict(r) for r in rows]


def population_stats(conn: sqlite3.Connection, barn: str = "", since: str = "") -> dict:
    """群体五档分布：按牛舍/日期过滤，取每牛最新一次有效表决（复核修正优先）。"""

    where, params = [], []
    if barn:
        where.append("c.barn = ?")
        params.append(barn)
    if since:
        where.append("p.started_at >= ?")
        params.append(since)
    sql = (
        "SELECT p.cow_key, COALESCE(rv.final_grade, v.winner) AS grade, p.started_at,"
        " ROW_NUMBER() OVER (PARTITION BY p.cow_key ORDER BY p.id DESC) AS rn"
        " FROM vote_results v JOIN passes p ON p.id = v.pass_id"
        " LEFT JOIN cows c ON c.cow_key = p.cow_key"
        " LEFT JOIN reviews rv ON rv.vote_result_id = v.id"
        f" {'WHERE ' + ' AND '.join(where) if where else ''}"
    )
    rows = conn.execute(sql, params).fetchall()
    dist = {g: 0 for g in GRADES}
    unknown = 0
    latest = []
    for r in rows:
        if r["rn"] != 1:
            continue
        if r["grade"] in dist:
            dist[r["grade"]] += 1
        else:
            unknown += 1
        latest.append({"cow_key": r["cow_key"], "grade": r["grade"], "at": r["started_at"]})
    total = sum(dist.values())
    return {
        "distribution": dist,
        "total": total,
        "unknown": unknown,
        "within_one": None,
        "latest": latest,
    }


def export_report_csv(conn: sqlite3.Connection, stats: dict) -> Path:
    """把群体统计导出成 CSV，返回文件路径。"""

    out = area_dir("var") / "app_reports" / f"stats_{len(stats['latest'])}.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    lines = ["cow_key,grade,at"] + [
        f"{r['cow_key']},{r['grade']},{r['at']}" for r in stats["latest"]
    ]
    out.write_text("\n".join(lines), encoding="utf-8-sig")
    cur = conn.execute(
        "INSERT INTO reports(created_at, scope, payload_json, exported_path)"
        " VALUES (datetime('now','localtime'), ?, ?, ?)",
        (
            json.dumps({"n": len(stats["latest"])}, ensure_ascii=False),
            json.dumps(stats["distribution"]),
            str(out),
        ),
    )
    conn.commit()
    logger.info("报告 #%s 导出到 %s", cur.lastrowid, out)
    return out


def reset_app_data(conn: sqlite3.Connection) -> None:
    """重置：清空业务数据但保留设置与档案表结构。"""

    for table in (
        "reviews",
        "vote_results",
        "passes",
        "bcs_results",
        "images",
        "records",
        "reports",
    ):
        conn.execute(f"DELETE FROM {table}")
    conn.execute("DELETE FROM operation_logs WHERE actor != 'system'")
    conn.commit()
    log_operation(conn, "admin", "reset", "重置演示数据")


def extract_video_frames(src: Path, out_dir: Path, stride_ms: float = 500.0, max_frames: int = 60) -> list[Path]:
    """从视频按时间间隔抽帧存成 jpg，返回帧文件路径列表。

    Args:
        src: 视频文件。
        out_dir: 帧输出目录。
        stride_ms: 抽帧间隔（毫秒），默认 2 帧/秒。
        max_frames: 上限，防止超长视频撑爆库。
    """

    import cv2

    cap = cv2.VideoCapture(str(src))
    if not cap.isOpened():
        raise ValueError(f"打不开视频：{src}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    step = max(1, round(stride_ms / 1000.0 * fps))
    frames: list[Path] = []
    idx = 0
    while len(frames) < max_frames:
        ok, img = cap.read()
        if not ok:
            break
        if idx % step == 0:
            out = out_dir / f"v_{src.stem}_{idx:05d}.jpg"
            cv2.imwrite(str(out), img)
            frames.append(out)
        idx += 1
    cap.release()
    return frames


def delete_cow(conn: sqlite3.Connection, cow_key: str) -> int:
    """删除牛只档案及其全部业务数据（图片行、识别、通行、表决、复核），返回删除的表决数。

    文件本身留在 var/app_uploads，由重置/清理统一管理，避免误删磁盘。
    """

    image_ids = [r["id"] for r in conn.execute("SELECT id FROM images WHERE cow_key = ?", (cow_key,))]
    vote_ids = [
        r["id"]
        for r in conn.execute(
            "SELECT v.id FROM vote_results v JOIN passes p ON p.id = v.pass_id WHERE p.cow_key = ?",
            (cow_key,),
        )
    ]
    if vote_ids:
        marks = ",".join("?" * len(vote_ids))
        conn.execute(f"DELETE FROM reviews WHERE vote_result_id IN ({marks})", vote_ids)
    pass_ids = [
        r["id"] for r in conn.execute("SELECT id FROM passes WHERE cow_key = ?", (cow_key,))
    ]
    if pass_ids:
        marks = ",".join("?" * len(pass_ids))
        conn.execute(f"DELETE FROM vote_results WHERE pass_id IN ({marks})", pass_ids)
        conn.execute(f"DELETE FROM passes WHERE id IN ({marks})", pass_ids)
    if image_ids:
        marks = ",".join("?" * len(image_ids))
        conn.execute(f"DELETE FROM bcs_results WHERE image_id IN ({marks})", image_ids)
        conn.execute(f"DELETE FROM images WHERE id IN ({marks})", image_ids)
    conn.execute("DELETE FROM cows WHERE cow_key = ?", (cow_key,))
    conn.commit()
    log_operation(conn, "admin", "delete_cow", f"{cow_key} votes={len(vote_ids)}")
    return len(vote_ids)


def seed_demo(
    conn: sqlite3.Connection,
    predictor: Predictor,
    raw_dir: Path,
    model_ref: str,
    frames_per_cow: int = 12,
) -> dict:
    """生成示例数据：每个档位目录挑帧数最多的 GS 牛只的前 N 帧，走完整入库+表决流程。

    Args:
        conn: 业务库连接。
        predictor: 预测器（无 torch 环境可为占位）。
        raw_dir: 数据集原始目录（data/raw/cow_bcs）。
        model_ref: 记录用的模型运行引用。
        frames_per_cow: 每档取帧上限。

    Returns:
        {record_id, images, votes}。

    Raises:
        ValueError: 目录下没有任何可解析的 GS_ 图片。
    """

    picked: list[Path] = []
    for cls_dir in sorted(raw_dir.glob("*")):
        if not cls_dir.is_dir():
            continue
        per_cow: dict[str, list[Path]] = {}
        for jpg in cls_dir.glob("GS_*.jpg"):
            m = re.match(r"GS_(\d+)_", jpg.stem)
            if m:
                per_cow.setdefault(m.group(1), []).append(jpg)
        if per_cow:
            best = max(per_cow.values(), key=len)
            picked.extend(sorted(best, key=lambda p: int(p.stem.rsplit("_", 1)[1]))[:frames_per_cow])
    if not picked:
        raise ValueError(f"{raw_dir} 下没有 GS_/YM_ 图片，无法生成示例")
    record_id = create_record(conn, "image", model_ref, "示例数据")
    for src in picked:
        ingest_image(conn, record_id, src, predictor)
    n_votes = vote_record(conn, record_id)
    log_operation(conn, "system", "seed", f"record={record_id} images={len(picked)}")
    return {"record_id": record_id, "images": len(picked), "votes": n_votes}
