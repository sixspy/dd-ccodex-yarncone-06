"""yc_f06 · 双请求抢开染程计时 —— 争用断言。

夹具仍为 VAT-C3 断阀缸（先复现秒表空转场景），并对健康缸 VAT-B2 做并发双开：
两次开计时请求不允许都把秒表启动成功；断阀缸上无论多少次并发，正式计时都是零条。
另用线程并发直打服务层，覆盖数据库层唯一约束。
"""
from __future__ import annotations

import threading

import pytest
from fastapi.testclient import TestClient

from backend.db import session
from backend.main import app
from backend.seed_loader import load_seed
from backend.vats import service as vat_svc


def _client() -> TestClient:
    c = TestClient(app)
    r = c.post("/api/auth/login", json={"username": "yarn01", "password": "yarn01"})
    assert r.status_code == 200
    return c


@pytest.fixture()
def reset_vats() -> dict[str, int]:
    load_seed()
    with session() as conn:
        row = conn.execute(
            "SELECT id FROM yarn_lots WHERE lot_code='yarncone-06'"
        ).fetchone()
        lot_id = int(row["id"])
        conn.execute(
            "UPDATE yarn_lots SET status='queued', dye_case_closed=0 WHERE id=?",
            (lot_id,),
        )
        conn.execute(
            "UPDATE vat_registry SET occupied_lot_id=NULL, occupied_since=NULL, "
            "valve_feedback_ok=0 WHERE vat_code='VAT-C3'"
        )
        conn.execute(
            "UPDATE vat_registry SET occupied_lot_id=NULL, occupied_since=NULL, "
            "valve_feedback_ok=1 WHERE vat_code='VAT-B2'"
        )
        conn.execute(
            "UPDATE yarn_lots SET vat_code='VAT-B2' WHERE id=?", (lot_id,)
        )
        table = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='dye_timer_runs'"
        ).fetchone()
        if table:
            conn.execute("DELETE FROM dye_timer_runs")
    return {"lot_id": lot_id}


def _timer_rows(vat_code: str) -> int:
    with session() as conn:
        table = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='dye_timer_runs'"
        ).fetchone()
        if not table:
            return 0
        return int(
            conn.execute(
                "SELECT COUNT(*) AS c FROM dye_timer_runs WHERE vat_code=?",
                (vat_code,),
            ).fetchone()["c"]
        )


def test_race_broken_valve_double_start_zero_formal_rows(reset_vats) -> None:
    """争用失败测（断阀侧）：两次并发开计时都必须失败，正式计时零条。"""
    lot_id = reset_vats["lot_id"]
    results: list[int] = []
    barrier = threading.Barrier(2)

    def hit() -> None:
        c = _client()
        barrier.wait()
        r = c.post("/api/vats/VAT-C3/start", json={"lot_id": lot_id})
        results.append(r.status_code)

    t1 = threading.Thread(target=hit)
    t2 = threading.Thread(target=hit)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert sorted(results) == [400, 400]
    assert _timer_rows("VAT-C3") == 0


def test_race_healthy_vat_only_one_timer_starts(reset_vats) -> None:
    """争用失败测（健康侧）：两次开计时请求不允许都把秒表启动成功。"""
    lot_id = reset_vats["lot_id"]
    outcomes: list[int] = []
    barrier = threading.Barrier(2)

    def hit() -> None:
        c = _client()
        barrier.wait()
        r = c.post("/api/vats/VAT-B2/start", json={"lot_id": lot_id})
        outcomes.append(r.status_code)

    t1 = threading.Thread(target=hit)
    t2 = threading.Thread(target=hit)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    success = [code for code in outcomes if code == 200]
    rejected = [code for code in outcomes if code != 200]
    assert len(success) == 1
    assert len(rejected) == 1
    assert _timer_rows("VAT-B2") == 1


def test_service_layer_concurrent_insert_single_winner(reset_vats) -> None:
    """直打服务层的并发：数据库唯一约束兜底，只有一个运行态计时行。"""
    lot_id = reset_vats["lot_id"]
    errors: list[Exception] = []
    barrier = threading.Barrier(2)

    def call_start() -> None:
        barrier.wait()
        try:
            vat_svc.start_dye_cycle("VAT-B2", lot_id, actor="争用工")
        except Exception as exc:  # noqa: BLE001 - 争用失败是预期分支
            errors.append(exc)

    t1 = threading.Thread(target=call_start)
    t2 = threading.Thread(target=call_start)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert len(errors) == 1
    assert _timer_rows("VAT-B2") == 1
    with session() as conn:
        running = conn.execute(
            "SELECT COUNT(*) AS c FROM dye_timer_runs "
            "WHERE vat_code='VAT-B2' AND state='running'"
        ).fetchone()["c"]
    assert int(running) == 1


def test_late_request_cannot_hide_behind_early_receipt(reset_vats) -> None:
    """双请求里后到的那次不得借先到的回执蒙混：不同 request_token 必须明确被拒。"""
    lot_id = reset_vats["lot_id"]
    c = _client()
    first = c.post(
        "/api/vats/VAT-B2/start",
        json={"lot_id": lot_id, "request_token": "token-early"},
    )
    assert first.status_code == 200
    late = c.post(
        "/api/vats/VAT-B2/start",
        json={"lot_id": lot_id, "request_token": "token-late"},
    )
    assert late.status_code == 400
    assert _timer_rows("VAT-B2") == 1


def test_same_token_replay_is_idempotent_not_a_second_timer(reset_vats) -> None:
    """同 token 重放只取回原回执，不得产生第二条计时行。"""
    lot_id = reset_vats["lot_id"]
    c = _client()
    r1 = c.post(
        "/api/vats/VAT-B2/start",
        json={"lot_id": lot_id, "request_token": "same-token"},
    )
    r2 = c.post(
        "/api/vats/VAT-B2/start",
        json={"lot_id": lot_id, "request_token": "same-token"},
    )
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.json().get("timer_id") == r2.json().get("timer_id")
    assert _timer_rows("VAT-B2") == 1


def test_foreman_signature_invalid_before_valve_recovery(reset_vats) -> None:
    """阀反馈恢复前班长签字无效：带班长 token 的断阀开计仍被拒。"""
    lot_id = reset_vats["lot_id"]
    c = _client()
    r = c.post(
        "/api/vats/VAT-C3/start",
        json={"lot_id": lot_id, "request_token": "foreman-sign-off"},
    )
    assert r.status_code == 400
    assert _timer_rows("VAT-C3") == 0
