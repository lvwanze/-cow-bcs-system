"""库表定义与初始化：通用三表 + 业务五表。"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
from pathlib import Path

from odplatform.common.errors import OdpError
from odplatform.common.paths import area_dir

# 档位顺序即编号，定死不改（与数据集 classes 一致）
GRADES: tuple[str, ...] = ("3.25", "3.5", "3.75", "4.0", "4.25")

_SCHEMA = """
-- 通用
CREATE TABLE IF NOT EXISTS records (            -- 检测记录（一次批量识别任务）
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,                   -- ISO 时间
    source_kind TEXT NOT NULL CHECK (source_kind IN ('image','video')),
    model_ref TEXT NOT NULL,                    -- 模型引用（runs 路径），不存副本
    conf_thresholds TEXT NOT NULL,              -- 当时各类阈值 JSON
    note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS reports (            -- 统计报告快照
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    scope TEXT NOT NULL,                        -- 如 barn=A;date=2027-01
    payload_json TEXT NOT NULL,                 -- 五档分布结果
    exported_path TEXT                          -- 导出的 CSV/HTML 路径，可空
);
CREATE TABLE IF NOT EXISTS operation_logs (     -- 操作留痕
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);
-- 业务
CREATE TABLE IF NOT EXISTS cows (               -- 牛只档案
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cow_key TEXT NOT NULL UNIQUE,               -- 如 GS_1028（文件名解析）
    barn TEXT NOT NULL DEFAULT '',              -- 牛舍，手动录入
    note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS images (             -- 导入画面（含被筛掉的）
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    record_id INTEGER NOT NULL REFERENCES records(id),
    path TEXT NOT NULL,
    cow_key TEXT NOT NULL DEFAULT '',
    frame_no INTEGER,
    kept INTEGER NOT NULL DEFAULT 1,            -- 筛选：1 通过 0 剔除
    drop_reason TEXT NOT NULL DEFAULT ''        -- 无框/贴边/过小
);
CREATE TABLE IF NOT EXISTS bcs_results (        -- 逐帧档位识别结果
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    image_id INTEGER NOT NULL REFERENCES images(id),
    grade TEXT NOT NULL,
    conf REAL NOT NULL,
    box TEXT NOT NULL                           -- x1,y1,x2,y2 逗号分隔
);
CREATE TABLE IF NOT EXISTS passes (             -- 通行事件：同一头牛的一段连续帧
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cow_key TEXT NOT NULL,
    record_id INTEGER NOT NULL REFERENCES records(id),
    started_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS vote_results (       -- 表决结论（帧结果存 bcs_results，这里存聚合）
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pass_id INTEGER NOT NULL REFERENCES passes(id),
    winner TEXT,                                -- 空 = 无法表决
    support REAL NOT NULL,
    disagreement REAL NOT NULL,
    frames_total INTEGER NOT NULL,
    frames_hit INTEGER NOT NULL,
    needs_review INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS reviews (            -- 人工复核（修正记录留存，可回流训练）
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vote_result_id INTEGER NOT NULL REFERENCES vote_results(id),
    original_grade TEXT NOT NULL,
    final_grade TEXT NOT NULL,
    reviewer TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (           -- 系统设置（键值）
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
-- 索引理由：档案/统计按牛只与时间查；复核队列按 needs_review+分歧度排；外键回查
CREATE INDEX IF NOT EXISTS idx_images_record ON images(record_id);
CREATE INDEX IF NOT EXISTS idx_images_cow ON images(cow_key);
CREATE INDEX IF NOT EXISTS idx_bcs_image ON bcs_results(image_id);
CREATE INDEX IF NOT EXISTS idx_votes_review ON vote_results(needs_review, disagreement DESC);
CREATE INDEX IF NOT EXISTS idx_cows_barn ON cows(barn);
"""

_DEFAULT_SETTINGS = {
    "conf_min": "0.25",  # 全局最低置信度（各类阈值以模型说明为准，这里是兜底）
    "vote_window": "5",  # 投票帧数（0 = 整组全投）
    "vote_min_coverage": "0.6",  # 有检出帧占比下限
    "review_disagreement": "0.4",  # 分歧度超过则复核
    "review_min_conf": "0.35",  # 胜出均分低于则复核
    "admin_password_hash": "",  # 加盐哈希：pbkdf2$盐$哈希
}


class AppDbError(OdpError):
    """业务库操作失败。"""


def connect(db_path: Path) -> sqlite3.Connection:
    """打开业务库（自动建表），返回连接（行按列名访问）。"""

    try:
        conn = sqlite3.connect(db_path)
    except sqlite3.Error as exc:
        raise AppDbError(f"打开业务库失败：{exc}", hint=f"检查 {db_path} 是否可写") from exc
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(_SCHEMA)
    return conn


def init_defaults(conn: sqlite3.Connection) -> None:
    """写入默认设置与初始管理员密码（幂等：已存在则不动）。"""

    for key, value in _DEFAULT_SETTINGS.items():
        conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (key, value))
    if not conn.execute("SELECT value FROM settings WHERE key='admin_password_hash'").fetchone()[
        "value"
    ]:
        set_admin_password(conn, "admin123")
    conn.commit()


def get_setting(conn: sqlite3.Connection, key: str) -> str:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if row is None:
        raise AppDbError(f"没有设置项：{key}", hint=f"可选：{', '.join(_DEFAULT_SETTINGS)}")
    return row["value"]


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    if key not in _DEFAULT_SETTINGS:
        raise AppDbError(f"不认识的设置项：{key}", hint=f"可选：{', '.join(_DEFAULT_SETTINGS)}")
    conn.execute(
        "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()


def set_admin_password(conn: sqlite3.Connection, plain: str) -> None:
    """存加盐哈希，不存明文。"""

    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", plain.encode(), salt.encode(), 200_000).hex()
    set_setting(conn, "admin_password_hash", f"pbkdf2${salt}${digest}")


def check_admin_password(conn: sqlite3.Connection, plain: str) -> bool:
    stored = get_setting(conn, "admin_password_hash")
    try:
        _, salt, digest = stored.split("$")
    except ValueError:
        return False
    calc = hashlib.pbkdf2_hmac("sha256", plain.encode(), salt.encode(), 200_000).hex()
    return secrets.compare_digest(calc, digest)


def log_operation(conn: sqlite3.Connection, actor: str, action: str, detail: str = "") -> None:
    conn.execute(
        "INSERT INTO operation_logs(created_at, actor, action, detail) VALUES (datetime('now','localtime'), ?, ?, ?)",
        (actor, action, detail),
    )
    conn.commit()


def default_db_path() -> Path:
    """业务库默认位置：<工作区>/var/cow_bcs.db（应用私有运行数据，不进 git）。"""

    return area_dir("var") / "cow_bcs.db"
