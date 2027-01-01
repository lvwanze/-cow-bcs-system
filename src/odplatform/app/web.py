"""Web 应用：六功能路由 + 系统设置 + 首次初始化。

启动：uv run uvicorn odplatform.app.web:app --port 8300
"""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from odplatform.app import services
from odplatform.app.db import (
    GRADES,
    check_admin_password,
    connect,
    default_db_path,
    get_setting,
    init_defaults,
    set_admin_password,
    set_setting,
)
from odplatform.app.infer import make_predictor

_HERE = Path(__file__).parent
_MODEL_RUN = "var/cloud-runs/train/20261231-222705-de0a"  # 主模型（cow-bcs-prod）

logger = logging.getLogger(__name__)

_state: dict = {}


def _db() -> sqlite3.Connection:
    return _state["db"]


def _predictor():
    if _state.get("predictor") is None:
        _state["predictor"] = make_predictor(Path(_MODEL_RUN))
    return _state["predictor"]


def _autoseed() -> None:
    """首次运行后台灌示例数据：不阻塞启动，失败只记日志不影响页面。"""

    from odplatform.common.paths import get_workspace

    try:
        raw = get_workspace() / "data" / "raw" / "cow_bcs"
        if not raw.is_dir():
            logger.info("未找到 %s，跳过自动示例数据", raw)
            return
        conn = connect(default_db_path())
        try:
            info = services.seed_demo(conn, _predictor(), raw, _MODEL_RUN)
        finally:
            conn.close()
        logger.info(
            "自动示例数据完成：记录 #%s，%s 帧，%s 段表决",
            info["record_id"], info["images"], info["votes"],
        )
    except Exception:
        logger.warning("自动示例数据失败（不影响使用，可在页面手动初始化）", exc_info=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    db = connect(default_db_path())
    init_defaults(db)
    _state["db"] = db
    _state["predictor"] = None
    if db.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 0:
        threading.Thread(target=_autoseed, name="autoseed", daemon=True).start()
    yield
    db.close()


app = FastAPI(title="奶牛体况档位识别与群体状态统计", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=_HERE / "static"), name="static")
templates = Jinja2Templates(directory=str(_HERE / "templates"))


def _page(request: Request, name: str, **ctx):
    return templates.TemplateResponse(request, name, {"grades": GRADES, **ctx})


# ---------- 页面 ----------


@app.get("/")
async def page_home(request: Request):
    records = _db().execute("SELECT * FROM records ORDER BY id DESC LIMIT 10").fetchall()
    return _page(request, "home.html", records=records)


@app.get("/record/{record_id}")
async def page_record(request: Request, record_id: int):
    rec = _db().execute("SELECT * FROM records WHERE id = ?", (record_id,)).fetchone()
    if rec is None:
        raise HTTPException(404, "记录不存在")
    return _page(request, "record.html", rec=rec)


@app.get("/reviews")
async def page_reviews(request: Request):
    return _page(request, "reviews.html")


@app.get("/cows")
async def page_cows(request: Request):
    return _page(request, "cows.html")


@app.get("/cow/{cow_key}")
async def page_cow(request: Request, cow_key: str):
    return _page(request, "cow.html", cow_key=cow_key)


@app.get("/stats")
async def page_stats(request: Request):
    return _page(request, "stats.html")


@app.get("/settings")
async def page_settings(request: Request):
    return _page(request, "settings.html")


# ---------- 功能①②：导入 + 档位识别 ----------


_VIDEO_SUFFIXES = {".mp4", ".avi", ".mov", ".mkv"}


@app.post("/api/records")


async def api_create_record(
    files: Annotated[list[UploadFile], File()],
    note: Annotated[str, Form()] = "",
    cow_key: Annotated[str, Form()] = "",
):
    """一次上传 = 一个记录；选牛则整批归该牛，未选时按文件名自动、否则批次匿名牛。"""

    udir = services.upload_dir()
    db = _db()
    kind = "image"
    for f in files:
        if Path(f.filename or "").suffix.lower() in _VIDEO_SUFFIXES:
            kind = "video"
            break
    record_id = services.create_record(db, kind, _MODEL_RUN, note)
    if cow_key:
        db.execute("INSERT OR IGNORE INTO cows(cow_key) VALUES (?)", (cow_key,))
        db.commit()
    n_ok = n_drop = 0
    rec_dir = udir / f"r{record_id}"
    rec_dir.mkdir(exist_ok=True)
    for f in files:
        name = Path(f.filename or "").name
        if not name:
            continue
        dst = rec_dir / name
        dst.write_bytes(await f.read())
        sources = [dst]
        if dst.suffix.lower() in _VIDEO_SUFFIXES:
            kind_dir = udir / f"v{record_id}"
            kind_dir.mkdir(exist_ok=True)
            try:
                sources = services.extract_video_frames(dst, kind_dir)
            except ValueError:
                continue
        for frame in sources:
            image_id = services.ingest_image(db, record_id, frame, _predictor(), cow_override=cow_key)
            kept = db.execute("SELECT kept FROM images WHERE id = ?", (image_id,)).fetchone()["kept"]
            n_ok += kept
            n_drop += 1 - kept
    n_votes = services.vote_record(db, record_id)
    return {"record_id": record_id, "cow_key": cow_key, "kept": n_ok, "dropped": n_drop, "votes": n_votes}


@app.get("/api/records")
async def api_records():
    return [dict(r) for r in _db().execute("SELECT * FROM records ORDER BY id DESC").fetchall()]


@app.get("/api/records/{record_id}")
async def api_record_detail(record_id: int):
    db = _db()
    images = [
        dict(r)
        for r in db.execute("SELECT * FROM images WHERE record_id = ? ORDER BY id", (record_id,))
    ]
    for img in images:
        img["dets"] = [
            dict(r)
            for r in db.execute("SELECT * FROM bcs_results WHERE image_id = ?", (img["id"],))
        ]
    votes = [
        dict(r)
        for r in db.execute(
            "SELECT v.*, p.cow_key FROM vote_results v JOIN passes p ON p.id = v.pass_id"
            " WHERE p.record_id = ? ORDER BY v.disagreement DESC",
            (record_id,),
        )
    ]
    return {"images": images, "votes": votes}


@app.get("/api/images/{image_id}/file")
async def api_image_file(image_id: int):
    row = _db().execute("SELECT path FROM images WHERE id = ?", (image_id,)).fetchone()
    if row is None or not Path(row["path"]).is_file():
        raise HTTPException(404, "图片不存在")
    return FileResponse(row["path"])


# ---------- 功能④：复核 ----------


@app.get("/api/reviews")
async def api_review_queue():
    return services.review_queue(_db())


@app.post("/api/reviews/{vote_result_id}")
async def api_submit_review(
    vote_result_id: int, grade: str, reviewer: str = "admin", password: str = ""
):
    if password and not check_admin_password(_db(), password):
        raise HTTPException(403, "管理员密码不正确")
    try:
        services.submit_review(_db(), vote_result_id, grade, reviewer)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True}


# ---------- 功能⑤：牛只档案 ----------


@app.get("/api/cows")
async def api_cows():
    return [dict(r) for r in _db().execute("SELECT * FROM cows ORDER BY cow_key").fetchall()]


@app.post("/api/cows")
async def api_create_cow(cow_key: str, barn: str = ""):
    if not re.fullmatch(r"[\w\u4e00-\u9fff-]{1,32}", cow_key):
        raise HTTPException(400, f"牛号不合法：{cow_key}（1~32 位中文/字母/数字/-/_）")
    _db().execute("INSERT OR IGNORE INTO cows(cow_key, barn) VALUES (?, ?)", (cow_key, barn))
    _db().commit()
    return {"ok": True}


@app.delete("/api/cows/{cow_key}")
async def api_delete_cow(cow_key: str, password: str = ""):
    if not check_admin_password(_db(), password):
        raise HTTPException(403, "管理员密码不正确")
    n = services.delete_cow(_db(), cow_key)
    return {"ok": True, "votes_removed": n}


@app.post("/api/cows/{cow_key}/barn")
async def api_cow_barn(cow_key: str, barn: str):
    _db().execute(
        "INSERT INTO cows(cow_key, barn) VALUES (?, ?) ON CONFLICT(cow_key) DO UPDATE SET barn = excluded.barn",
        (cow_key, barn),
    )
    _db().commit()
    return {"ok": True}


@app.get("/api/cows/{cow_key}/history")
async def api_cow_history(cow_key: str):
    return services.cow_history(_db(), cow_key)


# ---------- 功能⑥：统计 ----------


@app.get("/api/stats")
async def api_stats(barn: str = "", since: str = ""):
    return services.population_stats(_db(), barn=barn, since=since)


@app.get("/api/stats/export")
async def api_stats_export(barn: str = ""):
    stats = services.population_stats(_db(), barn=barn)
    path = services.export_report_csv(_db(), stats)
    return FileResponse(path, filename=path.name, media_type="text/csv")


# ---------- 系统设置 ----------


@app.get("/api/settings")
async def api_settings():
    return {
        k: get_setting(_db(), k)
        for k in (
            "conf_min",
            "vote_window",
            "vote_min_coverage",
            "review_disagreement",
            "review_min_conf",
        )
    }


@app.put("/api/settings")
async def api_update_settings(body: dict):
    allowed = {
        "conf_min",
        "vote_window",
        "vote_min_coverage",
        "review_disagreement",
        "review_min_conf",
    }
    for key, value in body.items():
        if key not in allowed:
            raise HTTPException(400, f"不允许的设置项：{key}")
        set_setting(_db(), key, str(value))
    return {"ok": True}


@app.post("/api/settings/password")
async def api_change_password(old: str, new: str):
    if not check_admin_password(_db(), old):
        raise HTTPException(403, "旧密码不正确")
    if len(new) < 6:
        raise HTTPException(400, "新密码至少 6 位")
    set_admin_password(_db(), new)
    return {"ok": True}


@app.post("/api/reset")
async def api_reset(password: str = ""):
    if not check_admin_password(_db(), password):
        raise HTTPException(403, "管理员密码不正确")
    services.reset_app_data(_db())
    return {"ok": True}


@app.post("/api/seed")
async def api_seed():
    """初始化示例数据：取数据集若干牛只的代表帧跑完整流程（无 torch 时用占位预测器）。"""

    from odplatform.common.paths import get_workspace

    raw = get_workspace() / "data" / "raw" / "cow_bcs"
    try:
        return services.seed_demo(_db(), _predictor(), raw, _MODEL_RUN)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
