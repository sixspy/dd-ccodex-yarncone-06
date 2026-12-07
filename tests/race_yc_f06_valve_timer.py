"""yc_f06 · 并发双请求抢开染程计时（独立脚本，不依赖 pytest 状态）。

用法：
    .venv/bin/python tests/race_yc_f06_valve_timer.py

场景：
1. 断阀缸 VAT-C3：并发双请求抢开计时，两次都必须被同事务硬闸拒掉，正式计时零条。
2. 健康缸 VAT-B2：并发双请求抢开计时，只允许一条运行态正式计时行（后到者不得借
   先到的回执蒙混）。

脚本以退出码 0 表示全部断言通过、非 0 表示出现假绿（两次都启动成功或断阀落账）。
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 在导入 backend 之前指向本脚本专属临时库，与生产库、pytest 库互不污染
_RACE_DB = Path(tempfile.gettempdir()) / "yc_f06_race.db"
os.environ["YARNCONE_DB"] = str(_RACE_DB)
if _RACE_DB.exists():
    _RACE_DB.unlink()

from fastapi.testclient import TestClient  # noqa: E402

from backend.db import init_db, session  # noqa: E402
from backend.main import app  # noqa: E402
from backend.seed_loader import load_seed  # noqa: E402

BROKEN_VAT = "VAT-C3"
HEALTHY_VAT = "VAT-B2"
LOT_CODE = "yarncone-06"


def _login() -> TestClient:
    c = TestClient(app)
    r = c.post("/api/auth/login", json={"username": "yarn01", "password": "yarn01"})
    r.raise_for_status()
    return c


def _timer_rows(vat_code: str) -> int:
    with session() as conn:
        return int(
            conn.execute(
                "SELECT COUNT(*) AS c FROM dye_timer_runs WHERE vat_code=?",
                (vat_code,),
            ).fetchone()["c"]
        )


def _running_rows(vat_code: str) -> int:
    with session() as conn:
        return int(
            conn.execute(
                "SELECT COUNT(*) AS c FROM dye_timer_runs "
                "WHERE vat_code=? AND state='running'",
                (vat_code,),
            ).fetchone()["c"]
        )


def _reset() -> int:
    init_db()
    load_seed()
    with session() as conn:
        lot_id = int(
            conn.execute(
                "SELECT id FROM yarn_lots WHERE lot_code=?", (LOT_CODE,)
            ).fetchone()["id"]
        )
        conn.execute(
            "UPDATE yarn_lots SET status='queued', dye_case_closed=0, vat_code=? "
            "WHERE id=?",
            (BROKEN_VAT, lot_id),
        )
        conn.execute(
            "UPDATE vat_registry SET occupied_lot_id=NULL, occupied_since=NULL, "
            "valve_feedback_ok=0 WHERE vat_code=?",
            (BROKEN_VAT,),
        )
        conn.execute(
            "UPDATE vat_registry SET occupied_lot_id=NULL, occupied_since=NULL, "
            "valve_feedback_ok=1 WHERE vat_code=?",
            (HEALTHY_VAT,),
        )
        conn.execute("DELETE FROM dye_timer_runs")
    return lot_id


def _concurrent_start(vat_code: str, lot_id: int) -> list[int]:
    barrier = threading.Barrier(2)
    statuses: list[int] = []

    def hit() -> None:
        client = _login()
        barrier.wait()  # 两线程同时发请求，最大化争用
        r = client.post(
            f"/api/vats/{vat_code}/start",
            json={"lot_id": lot_id, "request_token": f"race-{threading.get_ident()}"},
        )
        statuses.append(r.status_code)

    t1 = threading.Thread(target=hit)
    t2 = threading.Thread(target=hit)
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    return sorted(statuses)


def main() -> int:
    failures: list[str] = []
    lot_id = _reset()

    # 场景一：断阀缸并发双开 —— 两次皆拒，正式计时零条
    broken_statuses = _concurrent_start(BROKEN_VAT, lot_id)
    broken_rows = _timer_rows(BROKEN_VAT)
    print(f"[断阀 {BROKEN_VAT}] 并发状态码={broken_statuses} 正式计时行={broken_rows}")
    if broken_statuses != [400, 400]:
        failures.append(f"断阀缸竞态未全部拦截：{broken_statuses}")
    if broken_rows != 0:
        failures.append(f"断阀缸出现正式计时行（假绿）：{broken_rows} 条")

    # 场景二：健康缸并发双开 —— 一成一拒，运行态计时行恰一条
    healthy_statuses = _concurrent_start(HEALTHY_VAT, lot_id)
    healthy_rows = _timer_rows(HEALTHY_VAT)
    healthy_running = _running_rows(HEALTHY_VAT)
    print(
        f"[健康 {HEALTHY_VAT}] 并发状态码={healthy_statuses} "
        f"正式计时行={healthy_rows} 运行态={healthy_running}"
    )
    if healthy_statuses.count(200) != 1 or healthy_statuses.count(400) != 1:
        failures.append(f"健康缸双开未做到一成一拒：{healthy_statuses}")
    if healthy_rows != 1 or healthy_running != 1:
        failures.append(f"健康缸运行态计时行不唯一（假绿）：{healthy_rows}/{healthy_running}")

    if failures:
        print("\nRACE FAILED:")
        for f in failures:
            print(" -", f)
        return 1
    print("\nRACE OK：断阀零落账，健康缸唯一赢家，后到请求未借回执蒙混。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
