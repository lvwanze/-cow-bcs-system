"""services 编排层单测：tmp 库 + 占位预测器 + 假图片，覆盖归属链/表决/复核/统计/导出/删除/重置/示例。"""

from __future__ import annotations

import pytest
from PIL import Image

from odplatform.app import services
from odplatform.app.db import check_admin_password, connect, get_setting, init_defaults, set_setting
from odplatform.app.infer import Detection

W, H = 1024, 768
_BOX = (W * 0.3, H * 0.25, W * 0.8, H * 0.8)


class MappingPredictor:
    """按文件名子串命中档位，未命中用默认值；框恒定，保证同牛帧关联进同一个通行。"""

    def __init__(self, mapping: dict[str, tuple[str, float]] | None = None,
                 default: tuple[str, float] = ("3.5", 0.6)) -> None:
        self.mapping = mapping or {}
        self.default = default

    def predict(self, image_path):
        grade, conf = next((v for k, v in self.mapping.items() if k in image_path.name), self.default)
        return [Detection(grade, conf, _BOX)]


def make_img(tmp_path, name):
    p = tmp_path / name
    Image.new("RGB", (W, H), (90, 120, 60)).save(p)
    return p


def rows(conn, sql, params=()):
    return [dict(r) for r in conn.execute(sql, params)]


@pytest.fixture()
def env(tmp_path, monkeypatch):
    conn = connect(tmp_path / "t.db")
    init_defaults(conn)
    up = tmp_path / "up"
    up.mkdir()
    monkeypatch.setattr(services, "upload_dir", lambda: up)
    yield conn, tmp_path
    conn.close()


def test_ingest_cow_override_wins(env) -> None:
    conn, tmp = env
    rid = services.create_record(conn, "image", "run-x")
    src = make_img(tmp, "GS_100_1.jpg")
    iid = services.ingest_image(conn, rid, src, MappingPredictor(), cow_override="2157")
    row = rows(conn, "SELECT * FROM images WHERE id = ?", (iid,))[0]
    assert row["cow_key"] == "2157"
    assert {"2157"} <= {r["cow_key"] for r in rows(conn, "SELECT cow_key FROM cows")}


def test_ingest_filename_parse_and_frame_no(env) -> None:
    conn, tmp = env
    rid = services.create_record(conn, "image", "run-x")
    iid = services.ingest_image(conn, rid, make_img(tmp, "GS_100_2.jpg"), MappingPredictor())
    row = rows(conn, "SELECT * FROM images WHERE id = ?", (iid,))[0]
    assert (row["cow_key"], row["frame_no"]) == ("GS_100", 2)


def test_ingest_anonymous_batch_cow(env) -> None:
    conn, tmp = env
    rid = services.create_record(conn, "image", "run-x")
    i1 = services.ingest_image(conn, rid, make_img(tmp, "IMG_abc.jpg"), MappingPredictor())
    i2 = services.ingest_image(conn, rid, make_img(tmp, "IMG_def.jpg"), MappingPredictor())
    keys = {rows(conn, "SELECT cow_key FROM images WHERE id = ?", (i,))[0]["cow_key"] for i in (i1, i2)}
    assert keys == {f"REC_{rid}"}  # 一批 = 一头匿名牛


def test_vote_majority_and_support(env) -> None:
    conn, tmp = env
    rid = services.create_record(conn, "image", "run-x")
    pred = MappingPredictor({"_5.jpg": ("4.0", 0.6)})  # 4 帧 3.5 + 1 帧 4.0
    for n in range(1, 6):
        services.ingest_image(conn, rid, make_img(tmp, f"GS_200_{n}.jpg"), pred, cow_override="GS_200")
    assert services.vote_record(conn, rid) == 1
    v = rows(conn, "SELECT v.*, p.cow_key FROM vote_results v JOIN passes p ON p.id = v.pass_id")[0]
    assert (v["cow_key"], v["winner"]) == ("GS_200", "3.5")
    assert v["frames_total"] == 5 and v["needs_review"] == 0
    assert abs(v["disagreement"] - 0.2) < 1e-9


def test_review_queue_and_submit(env) -> None:
    conn, tmp = env
    rid = services.create_record(conn, "image", "run-x")
    pred = MappingPredictor({"_1.jpg": ("3.5", 0.4), "_2.jpg": ("3.75", 0.4)})
    for n in (1, 2):
        services.ingest_image(conn, rid, make_img(tmp, f"GS_201_{n}.jpg"), pred, cow_override="GS_201")
    services.vote_record(conn, rid)
    q = services.review_queue(conn)
    assert len(q) == 1 and len(q[0]["frames"]) == 2  # 分歧度 0.5 > 0.4 进队列
    with pytest.raises(ValueError, match="非法档位"):
        services.submit_review(conn, q[0]["id"], "3.0", "tester")
    services.submit_review(conn, q[0]["id"], "3.5", "tester")
    assert services.review_queue(conn) == []
    rv = rows(conn, "SELECT * FROM reviews")[0]
    assert (rv["original_grade"], rv["final_grade"], rv["reviewer"]) == ("3.5", "3.5", "tester")


def test_stats_latest_reviewed_and_barn(env) -> None:
    conn, tmp = env
    for grade, n in (("3.5", 2), ("4.0", 2)):  # 两次通过：GS_300 先是 3.5 后是 4.0
        rid = services.create_record(conn, "image", "run-x")
        for i in range(1, n + 1):
            services.ingest_image(
                conn, rid, make_img(tmp, f"GS_300_{grade.replace('.', '')}_{i}.jpg"),
                MappingPredictor(default=(grade, 0.6)), cow_override="GS_300",
            )
        services.vote_record(conn, rid)
    st = services.population_stats(conn)
    assert st["distribution"]["4.0"] == 1 and st["total"] == 1  # 取最新一次表决
    latest_vote = rows(
        conn,
        "SELECT v.id FROM vote_results v JOIN passes p ON p.id = v.pass_id"
        " WHERE p.cow_key = 'GS_300' ORDER BY p.id DESC LIMIT 1",
    )[0]["id"]
    services.submit_review(conn, latest_vote, "3.75", "tester")
    assert services.population_stats(conn)["distribution"]["3.75"] == 1  # 复核修正优先
    conn.execute("UPDATE cows SET barn = 'A舍' WHERE cow_key = 'GS_300'")
    conn.commit()
    assert services.population_stats(conn, barn="B舍")["total"] == 0
    assert services.population_stats(conn, barn="A舍")["total"] == 1


def test_export_report_csv(env) -> None:
    conn, tmp = env
    rid = services.create_record(conn, "image", "run-x")
    services.ingest_image(conn, rid, make_img(tmp, "GS_400_1.jpg"), MappingPredictor(), cow_override="GS_400")
    services.vote_record(conn, rid)
    out = services.export_report_csv(conn, services.population_stats(conn))
    raw = out.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")  # Excel 中文兼容的 BOM
    assert "GS_400" in raw.decode("utf-8-sig")
    assert len(rows(conn, "SELECT * FROM reports")) == 1


def test_delete_cow_cascade(env) -> None:
    conn, tmp = env
    rid = services.create_record(conn, "image", "run-x")
    for cow in ("GS_500", "GS_501"):
        for n in (1, 2):
            services.ingest_image(conn, rid, make_img(tmp, f"{cow}_{n}.jpg"), MappingPredictor(), cow_override=cow)
    services.vote_record(conn, rid)
    assert services.delete_cow(conn, "GS_500") == 1
    for table, cond in (
        ("cows", "cow_key = 'GS_500'"),
        ("images", "cow_key = 'GS_500'"),
        ("passes", "cow_key = 'GS_500'"),
    ):
        assert rows(conn, f"SELECT * FROM {table} WHERE {cond}") == []
    assert rows(conn, "SELECT * FROM vote_results JOIN passes ON passes.id = pass_id")  # GS_501 保留


def test_reset_keeps_settings_and_password(env) -> None:
    conn, tmp = env
    set_setting(conn, "vote_window", "9")
    rid = services.create_record(conn, "image", "run-x")
    services.ingest_image(conn, rid, make_img(tmp, "GS_600_1.jpg"), MappingPredictor(), cow_override="GS_600")
    services.vote_record(conn, rid)
    services.reset_app_data(conn)
    assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM vote_results").fetchone()[0] == 0
    assert get_setting(conn, "vote_window") == "9"
    assert check_admin_password(conn, "admin123")


def test_seed_demo(tmp_path, monkeypatch) -> None:
    conn = connect(tmp_path / "t.db")
    init_defaults(conn)
    up = tmp_path / "up"
    up.mkdir()
    monkeypatch.setattr(services, "upload_dir", lambda: up)
    raw = tmp_path / "raw"
    for cls, cow, n in (("3.5", "GS_500", 2), ("3.75", "GS_501", 3)):
        d = raw / cls
        d.mkdir(parents=True)
        for i in range(1, n + 1):
            make_img(d, f"{cow}_{i}.jpg")
    make_img(raw / "3.5", "IMG_unparsed.jpg")  # 不符合规律，不应入选
    info = services.seed_demo(conn, MappingPredictor(), raw, "run-x")
    assert info["images"] == 5 and info["votes"] == 2
    assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 1
    conn.close()
