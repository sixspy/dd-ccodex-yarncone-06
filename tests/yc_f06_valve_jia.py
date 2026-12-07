"""yc_f06 · 断阀缸 VAT-C3 禁开染程计时 —— 甲写法账面断言。

主链路：染缸阀反馈断禁开染程计时（valve_feedback_blocks_dye_timer）。
正确性口径择定【甲写法】：染程计时启动与阀反馈齐套纳入同一数据库事务，
反馈断则开计失败，正式计时行零增。全项目只此一本正式计时账，禁止影子草案
升正、禁止混用计时账（见 yc_f06_timer_yi 的口径锁定）。

夹具：VAT-C3 阀反馈接线松脱（valve_feedback_ok=0），纱批 yarncone-06 挂在缸沿。
"""
from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from backend.db import session
from backend.main import app
from backend.seed_loader import load_seed
from backend.vats import service as vat_svc

client = TestClient(app)


def _login() -> None:
    r = client.post("/api/auth/login", json={"username": "yarn01", "password": "yarn01"})
    assert r.status_code == 200


def _lot_id(conn: sqlite3.Connection, lot_code: str) -> int:
    row = conn.execute(
        "SELECT id FROM yarn_lots WHERE lot_code=?", (lot_code,)
    ).fetchone()
    return int(row["id"])


def _formal_timer_rows(conn: sqlite3.Connection, vat_code: str) -> int:
    """正式计时账行数（不存在该表时视为零行，同时在另测里锁定表结构）。"""
    table = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='dye_timer_runs'"
    ).fetchone()
    if not table:
        return 0
    return int(
        conn.execute(
            "SELECT COUNT(*) AS c FROM dye_timer_runs WHERE vat_code=?", (vat_code,)
        ).fetchone()["c"]
    )


@pytest.fixture()
def c3_lot() -> int:
    """复位 VAT-C3 与其挂批，保证每个用例都从「断阀、未开计」出发。"""
    load_seed()
    with session() as conn:
        lot_id = _lot_id(conn, "yarncone-06")
        conn.execute(
            "UPDATE yarn_lots SET vat_code='VAT-C3', status='queued', "
            "dye_case_closed=0 WHERE id=?",
            (lot_id,),
        )
        conn.execute(
            "UPDATE vat_registry SET occupied_lot_id=NULL, occupied_since=NULL, "
            "valve_feedback_ok=0 WHERE vat_code='VAT-C3'"
        )
        conn.execute(
            "DELETE FROM dye_timeline WHERE lot_id=? AND event_kind='dye_start'",
            (lot_id,),
        )
        table = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='dye_timer_runs'"
        ).fetchone()
        if table:
            conn.execute("DELETE FROM dye_timer_runs WHERE vat_code='VAT-C3'")
    _login()
    return lot_id


def test_formal_timer_row_zero_when_valve_broken(c3_lot: int) -> None:
    """失败测甲：断阀时染缸服务不得写入正式计时行（先红：表与账尚不存在）。"""
    with pytest.raises(ValueError):
        vat_svc.start_dye_cycle("VAT-C3", c3_lot, actor="络筒一线")

    with session() as conn:
        assert _formal_timer_rows(conn, "VAT-C3") == 0
        vat = conn.execute(
            "SELECT valve_feedback_ok, occupied_lot_id FROM vat_registry "
            "WHERE vat_code='VAT-C3'"
        ).fetchone()
        lot = conn.execute(
            "SELECT status FROM yarn_lots WHERE id=?", (c3_lot,)
        ).fetchone()
        # 断阀缸的占用牌保持未开计
        assert int(vat["valve_feedback_ok"]) == 0
        assert vat["occupied_lot_id"] is None
        assert lot["status"] != "dyeing"


def test_valve_and_timer_share_one_transaction(c3_lot: int) -> None:
    """甲写法核心：阀反馈校验与计时行写入是同一事务，失败则整体回滚、零副作用。"""
    r = client.post("/api/vats/VAT-C3/start", json={"lot_id": c3_lot})
    assert r.status_code == 400

    with session() as conn:
        assert _formal_timer_rows(conn, "VAT-C3") == 0
        # 无占用牌、无染程开计时间线、批次未被推进到染色中
        assert conn.execute(
            "SELECT occupied_lot_id FROM vat_registry WHERE vat_code='VAT-C3'"
        ).fetchone()["occupied_lot_id"] is None
        assert conn.execute(
            "SELECT COUNT(*) AS c FROM dye_timeline "
            "WHERE lot_id=? AND event_kind='dye_start'",
            (c3_lot,),
        ).fetchone()["c"] == 0
        assert conn.execute(
            "SELECT status FROM yarn_lots WHERE id=?", (c3_lot,)
        ).fetchone()["status"] == "queued"


def test_timer_start_on_healthy_valve_writes_exactly_one_row() -> None:
    """对照面：阀反馈正常时，一次开计在正式账里恰好一行（先红：无计时表）。"""
    load_seed()
    with session() as conn:
        lot_id = _lot_id(conn, "yarncone-06")
        conn.execute(
            "UPDATE yarn_lots SET vat_code='VAT-B2', status='queued', "
            "dye_case_closed=0 WHERE id=?",
            (lot_id,),
        )
        conn.execute(
            "UPDATE vat_registry SET occupied_lot_id=NULL, occupied_since=NULL, "
            "valve_feedback_ok=1 WHERE vat_code='VAT-B2'"
        )
        table = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='dye_timer_runs'"
        ).fetchone()
        if table:
            conn.execute("DELETE FROM dye_timer_runs WHERE vat_code='VAT-B2'")
    _login()
    r = client.post("/api/vats/VAT-B2/start", json={"lot_id": lot_id})
    assert r.status_code == 200, r.text
    with session() as conn:
        assert _formal_timer_rows(conn, "VAT-B2") == 1
        row = conn.execute(
            "SELECT * FROM dye_timer_runs WHERE vat_code='VAT-B2'"
        ).fetchone()
        assert row["state"] == "running"


def test_no_shadow_ledger_anywhere() -> None:
    """口径锁定（甲）：库里不允许出现影子草案计时表，杜绝双账混用。"""
    load_seed()
    with session() as conn:
        names = {
            r["name"]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
    assert "dye_timer_runs" in names  # 正式账必须存在
    assert not any("shadow" in n.lower() or "draft" in n.lower() for n in names)


def test_foreman_password_cannot_override_broken_valve(c3_lot: int) -> None:
    """鉴权服务里的班长口令不能顶替阀位灯：带任何越权字段仍被同一事务拒掉。"""
    r = client.post(
        "/api/vats/VAT-C3/start",
        json={"lot_id": c3_lot, "request_token": "foreman-override",
              "foreman_password": "yarn01", "override": True},
    )
    assert r.status_code == 400
    with session() as conn:
        assert _formal_timer_rows(conn, "VAT-C3") == 0


def test_timeline_never_records_dye_start_for_broken_valve(c3_lot: int) -> None:
    """纱批工作台时间线不得出现染程开计。"""
    for _ in range(2):
        client.post("/api/vats/VAT-C3/start", json={"lot_id": c3_lot})
    events = client.get(f"/api/cones/{c3_lot}/timeline").json()["events"]
    assert all(ev["event_kind"] != "dye_start" for ev in events)
    assert all("染程开计" not in ev["title"] for ev in events)


def test_lifecycle_not_advanced_to_dyeing(c3_lot: int) -> None:
    """生命周期服务不得把该批推进到染色中。"""
    client.post("/api/vats/VAT-C3/start", json={"lot_id": c3_lot})
    r = client.get(f"/api/lots/{c3_lot}/health")
    assert r.status_code == 200
    assert r.json()["lot"]["status"] != "dyeing"


def test_outbound_refuses_broken_valve_vat(c3_lot: int) -> None:
    """出库签服务不得因秒表走过而放行：断阀缸上的批次必须停手。"""
    client.post("/api/vats/VAT-C3/start", json={"lot_id": c3_lot})
    with session() as conn:
        conn.execute(
            "UPDATE yarn_lots SET colorfast_pending=0, dye_case_closed=1, "
            "status='dyed' WHERE id=?",
            (c3_lot,),
        )
    r = client.post("/api/outbound/sign", json={"lot_id": c3_lot})
    assert r.status_code == 400
    with session() as conn:
        assert conn.execute(
            "SELECT COUNT(*) AS c FROM outbound_slips WHERE lot_id=?", (c3_lot,)
        ).fetchone()["c"] == 0
