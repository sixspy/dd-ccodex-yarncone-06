"""yc_f06 · 染缸页秒表只认正式计时账 —— 乙侧展示断言（口径仍为甲写法）。

本文件锁的是「页」的账：染缸页秒表只渲染服务端正式计时账（dye_timer_runs），
本地不自由累加。断阀缸 VAT-C3 开计被同一事务拒掉后，正式账零行，秒表必须停在
零秒不动；同时升温段按钮保持灰色。秒表跳字超过三秒仍无阀反馈，染程不得记成已开始。
"""
from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.db import session
from backend.main import app
from backend.seed_loader import load_seed

VAT_DECK = Path(__file__).resolve().parent.parent / "frontend/assets/js/views/VatDeck.js"
SHIFT_VIEW = Path(__file__).resolve().parent.parent / "frontend/assets/js/views/ShiftDigest.js"
BENCH_VIEW = (
    Path(__file__).resolve().parent.parent / "frontend/assets/js/views/MasterDetailBench.js"
)

client = TestClient(app)


def _login() -> None:
    r = client.post("/api/auth/login", json={"username": "yarn01", "password": "yarn01"})
    assert r.status_code == 200


@pytest.fixture()
def c3_lot() -> int:
    load_seed()
    with session() as conn:
        row = conn.execute(
            "SELECT id FROM yarn_lots WHERE lot_code='yarncone-06'"
        ).fetchone()
        lot_id = int(row["id"])
        conn.execute(
            "UPDATE yarn_lots SET vat_code='VAT-C3', status='queued', "
            "dye_case_closed=0 WHERE id=?",
            (lot_id,),
        )
        conn.execute(
            "UPDATE vat_registry SET occupied_lot_id=NULL, occupied_since=NULL, "
            "valve_feedback_ok=0 WHERE vat_code='VAT-C3'"
        )
        table = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='dye_timer_runs'"
        ).fetchone()
        if table:
            conn.execute("DELETE FROM dye_timer_runs")
    _login()
    return lot_id


def test_stopwatch_contract_zero_without_formal_timer(c3_lot: int) -> None:
    """失败测乙：断阀开计被拒后，染缸页秒表契约（服务端 elapsed_seconds）恒为零。"""
    blocked = client.post("/api/vats/VAT-C3/start", json={"lot_id": c3_lot})
    assert blocked.status_code == 400
    vat = client.get("/api/vats").json()["items"]
    c3 = next(v for v in vat if v["vat_code"] == "VAT-C3")
    # 秒表只表达正式计时账：没有正式行就没有运行态、没有秒数
    assert c3["timer_state"] in (None, "idle")
    assert c3["elapsed_seconds"] == 0
    assert c3["timer_running"] is False


def test_stopwatch_stays_zero_after_more_than_three_seconds(c3_lot: int) -> None:
    """秒表跳字超过三秒仍无阀反馈，染程不得记成已开始。"""
    client.post("/api/vats/VAT-C3/start", json={"lot_id": c3_lot})
    time.sleep(3.05)
    vat = client.get("/api/vats").json()["items"]
    c3 = next(v for v in vat if v["vat_code"] == "VAT-C3")
    assert c3["elapsed_seconds"] == 0
    assert c3["timer_running"] is False
    lot = client.get(f"/api/cones/{c3_lot}").json()["lot"]
    assert lot["status"] != "dyeing"


def test_vat_deck_renders_server_driven_stopwatch_only() -> None:
    """页停在染缸：秒表渲染服务端 elapsed_seconds，禁止本地 setInterval 自由跳字。"""
    source = VAT_DECK.read_text(encoding="utf-8")
    assert "elapsed_seconds" in source            # 秒表读服务端正式账
    assert "timer_running" in source
    assert "setInterval" not in source            # 不允许本地空转秒表
    assert "new Date()" not in source
    # 升温段按钮在阀断时保持灰色（:disabled 绑定阀反馈）
    assert "valve_feedback_ok" in source
    assert ":disabled" in source


def test_heatup_button_greyed_when_valve_wiring_loose(c3_lot: int) -> None:
    """丙缸阀位接线松脱时，升温段按钮保持灰色。"""
    vat = client.get("/api/vats").json()["items"]
    c3 = next(v for v in vat if v["vat_code"] == "VAT-C3")
    assert c3["valve_feedback_ok"] is False
    assert c3["heatup_enabled"] is False


def test_shift_board_marks_c3_valve_down_pending_repair(c3_lot: int) -> None:
    """页停在班次：班次看板上丙缸应写阀断待修，且在染灯不亮。"""
    client.post("/api/vats/VAT-C3/start", json={"lot_id": c3_lot})
    board = client.get("/api/shift-board").json()
    c3 = next(v for v in board["vats"] if v["vat_code"] == "VAT-C3")
    assert c3["valve_feedback_ok"] is False
    assert c3["dyeing_light"] is False
    assert c3["board_status"] == "阀断待修"
    source = SHIFT_VIEW.read_text(encoding="utf-8")
    assert "阀断待修" in source
    assert "board_status" in source


def test_no_borrowed_light_from_neighbour_vat(c3_lot: int) -> None:
    """纱批工作台不得用邻缸 VAT-B2 的阀灯给 VAT-C3 借光：每缸灯只认本缸反馈。"""
    board = client.get("/api/shift-board").json()
    by_code = {v["vat_code"]: v for v in board["vats"]}
    assert by_code["VAT-C3"]["valve_feedback_ok"] is False
    assert by_code["VAT-B2"]["valve_feedback_ok"] is True
    assert by_code["VAT-C3"]["dyeing_light"] is False
    assert by_code["VAT-B2"]["dyeing_light"] is False  # B2 未开计也不应亮
    source = BENCH_VIEW.read_text(encoding="utf-8")
    # 工作台只展示批次所属缸自身的阀态，不出现跨缸借灯逻辑
    assert "VAT-B2" not in source or "valve" not in source.split("VAT-B2")[0][-40:]


def test_bench_timeline_has_no_dye_start(c3_lot: int) -> None:
    """页停在纱批工作台：时间线不得出现染程开计。"""
    client.post("/api/vats/VAT-C3/start", json={"lot_id": c3_lot})
    events = client.get(f"/api/cones/{c3_lot}/timeline").json()["events"]
    assert all(ev["event_kind"] != "dye_start" for ev in events)


def test_empty_temperature_curve_cannot_fabricate_open_vat(c3_lot: int) -> None:
    """温度曲线空着也不得反写一条假开缸：无升温数据时正式计时行仍为零。"""
    with session() as conn:
        table = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='dye_timer_runs'"
        ).fetchone()
        assert table is None or conn.execute(
            "SELECT COUNT(*) AS c FROM dye_timer_runs WHERE vat_code='VAT-C3'"
        ).fetchone()["c"] == 0
    # 不存在温度反写开缸的入口：仅有的开计通道对断阀缸返回 400
    r = client.post("/api/vats/VAT-C3/start", json={"lot_id": c3_lot})
    assert r.status_code == 400
    with session() as conn:
        table = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='dye_timer_runs'"
        ).fetchone()
        assert table is None or conn.execute(
            "SELECT COUNT(*) AS c FROM dye_timer_runs WHERE vat_code='VAT-C3'"
        ).fetchone()["c"] == 0


def test_occupancy_plate_remains_unstarted(c3_lot: int) -> None:
    """断阀缸的占用牌应保持未开计。"""
    client.post("/api/vats/VAT-C3/start", json={"lot_id": c3_lot})
    c3 = next(
        v for v in client.get("/api/vats").json()["items"] if v["vat_code"] == "VAT-C3"
    )
    assert c3["occupied_lot_id"] is None
    assert c3["timer_running"] is False
    assert c3["elapsed_seconds"] == 0


def test_lifecycle_dye_duration_ignores_unstarted_seconds(c3_lot: int) -> None:
    """计时草案上的秒数不得抄进生命周期的染色时长：断阀缸染色时长为零。"""
    time.sleep(1.05)
    snap = client.get(f"/api/lots/{c3_lot}/health").json()
    assert snap["lot"]["status"] != "dyeing"
    assert snap["dye_duration_seconds"] == 0
