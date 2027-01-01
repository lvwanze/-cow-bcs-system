"""db.py 的单元测试。"""

import sqlite3
from pathlib import Path

import pytest

from odplatform.app.db import (
    AppDbError,
    check_admin_password,
    connect,
    get_setting,
    init_defaults,
    log_operation,
    set_admin_password,
    set_setting,
)


@pytest.fixture()
def db(tmp_path: Path):
    conn = connect(tmp_path / "t.db")
    init_defaults(conn)
    yield conn
    conn.close()


def test_schema_tables_exist(db) -> None:
    names = {r["name"] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {
        "records",
        "reports",
        "operation_logs",
        "cows",
        "images",
        "bcs_results",
        "passes",
        "vote_results",
        "reviews",
        "settings",
    } <= names


def test_init_defaults_idempotent(db, tmp_path: Path) -> None:
    set_setting(db, "vote_window", "9")
    init_defaults(db)  # 再跑一次不应覆盖用户改过的值
    assert get_setting(db, "vote_window") == "9"


def test_unknown_setting_rejected(db) -> None:
    with pytest.raises(AppDbError):
        set_setting(db, "no_such_key", "1")


def test_admin_password_hash_roundtrip(db) -> None:
    assert check_admin_password(db, "admin123")
    set_admin_password(db, "another-pass")
    assert not check_admin_password(db, "admin123")
    assert check_admin_password(db, "another-pass")
    stored = get_setting(db, "admin_password_hash")
    assert stored.startswith("pbkdf2$")
    assert "another-pass" not in stored  # 不存明文


def test_log_operation(db) -> None:
    log_operation(db, "tester", "reset", "演示重置")
    row = db.execute("SELECT * FROM operation_logs").fetchone()
    assert row["actor"] == "tester" and row["action"] == "reset"


def test_foreign_keys_enforced(db) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO images(record_id, path) VALUES (999, 'x.jpg')")
