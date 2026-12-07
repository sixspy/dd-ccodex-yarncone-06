"""染缸开程、阀态校验、占用登记。

计时账口径（甲写法）：阀反馈校验与正式计时行（dye_timer_runs）写入在**同一数据库
事务**内齐套完成——阀反馈断则事务整体回滚，正式计时行零增、占用牌不挂、时间线不记、
批次不推进。系统中只有这一本正式计时账，不存在影子草案表，也不存在阀恢复后的自动升正。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

from backend.cones.service import append_timeline_event, get_lot
from backend.db import row_to_dict, session, utc_now
from backend.pending_cuts import dual_request_vat_occupancy
from backend.pending_cuts import valve_feedback_blocks_dye_timer
from backend.pending_cuts import wrong_dye_rollback_or_shadow


def _elapsed_seconds(started_at: str, stopped_at: str | None = None) -> int:
    start = datetime.fromisoformat(started_at)
    end = datetime.fromisoformat(stopped_at) if stopped_at else datetime.now(timezone.utc)
    return max(0, int((end - start).total_seconds()))


def _active_timer(conn: sqlite3.Connection, vat_code: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM dye_timer_runs WHERE vat_code=? AND state='running' "
        "ORDER BY id DESC LIMIT 1",
        (vat_code,),
    ).fetchone()


def _with_timer_view(item: dict[str, Any], conn: sqlite3.Connection) -> dict[str, Any]:
    """给缸视图挂秒表契约：秒表只表达正式计时账，无正式运行行即停在零秒。"""
    item["valve_feedback_ok"] = bool(item.get("valve_feedback_ok"))
    run = _active_timer(conn, item["vat_code"])
    item["timer_state"] = "running" if run else "idle"
    item["timer_running"] = bool(run)
    item["elapsed_seconds"] = _elapsed_seconds(run["started_at"]) if run else 0
    item["timer_id"] = int(run["id"]) if run else None
    # 升温段按钮：阀反馈断（接线松脱）即保持灰色，不接受任何口令顶替
    item["heatup_enabled"] = bool(item["valve_feedback_ok"])
    return item


def list_vats() -> list[dict[str, Any]]:
    with session() as conn:
        rows = conn.execute(
            "SELECT vat_code, capacity_kg, valve_feedback_ok, occupied_lot_id, occupied_since "
            "FROM vat_registry ORDER BY vat_code"
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            item = row_to_dict(r)
            if item and item.get("occupied_lot_id"):
                item["occupied_lot"] = get_lot(int(item["occupied_lot_id"]))
            out.append(_with_timer_view(item, conn))  # type: ignore[arg-type]
    return out


def get_vat(vat_code: str) -> dict[str, Any] | None:
    with session() as conn:
        row = conn.execute(
            "SELECT * FROM vat_registry WHERE vat_code=?", (vat_code,)
        ).fetchone()
        item = row_to_dict(row)
        if item:
            item = _with_timer_view(item, conn)
    return item


def dye_duration_for_lot(lot_id: int) -> int:
    """生命周期可读的染色时长：只汇总正式计时账，无正式行即为 0 秒。"""
    with session() as conn:
        rows = conn.execute(
            "SELECT started_at, stopped_at FROM dye_timer_runs WHERE lot_id=?",
            (lot_id,),
        ).fetchall()
    return sum(
        _elapsed_seconds(r["started_at"], r["stopped_at"]) for r in rows
    )


def start_dye_cycle(
    vat_code: str,
    lot_id: int,
    *,
    actor: str,
    request_token: str | None = None,
) -> dict[str, Any]:
    vat = get_vat(vat_code)
    if not vat:
        raise ValueError("染缸未登记")
    lot = get_lot(lot_id)
    if not lot:
        raise ValueError("纱批不存在")
    occupancy_stub = dual_request_vat_occupancy.check(
        {"vat_code": vat_code, "lot_id": lot_id, "token": request_token}
    )
    try:
        with session() as conn:
            # 同一事务内锁定本缸行，阀态只认本缸反馈，邻缸灯不能借光
            row = conn.execute(
                "SELECT valve_feedback_ok, occupied_lot_id FROM vat_registry "
                "WHERE vat_code=? ",
                (vat_code,),
            ).fetchone()
            # 甲写法：硬闸落在事务里，断阀即抛错回滚，正式计时行零增
            valve_feedback_blocks_dye_timer.enforce(
                {"vat_code": vat_code, "valve_feedback_ok": row["valve_feedback_ok"]}
            )
            if row and row["occupied_lot_id"] and int(row["occupied_lot_id"]) != lot_id:
                raise ValueError(dual_request_vat_occupancy.RULE_LABEL)

            existing = _active_timer(conn, vat_code)
            if existing:
                # 同 token 重放：幂等取回原回执；异 token/无 token 的后来者明确被拒，
                # 不得借先到的回执蒙混
                if request_token and existing["request_token"] == request_token:
                    return {
                        "ok": True,
                        "vat_code": vat_code,
                        "lot_id": lot_id,
                        "timer_id": int(existing["id"]),
                        "replayed": True,
                        "occupancy_stub": occupancy_stub,
                    }
                raise ValueError(dual_request_vat_occupancy.RULE_LABEL)

            started_at = utc_now()
            cur = conn.execute(
                "INSERT INTO dye_timer_runs(vat_code,lot_id,request_token,started_at,state) "
                "VALUES(?,?,?,?, 'running')",
                (vat_code, lot_id, request_token, started_at),
            )
            timer_id = int(cur.lastrowid)
            conn.execute(
                "UPDATE vat_registry SET occupied_lot_id=?, occupied_since=? WHERE vat_code=?",
                (lot_id, started_at, vat_code),
            )
            conn.execute(
                "UPDATE yarn_lots SET status=?, vat_code=? WHERE id=?",
                ("dyeing", vat_code, lot_id),
            )
            append_timeline_event(
                conn,
                lot_id,
                "dye_start",
                "染程开计",
                f"染缸 {vat_code} 开始染色循环",
                actor,
            )
    except sqlite3.IntegrityError as exc:
        # 库层唯一约束兜底：并发双开只有一条运行态计时行能落账
        raise ValueError(dual_request_vat_occupancy.RULE_LABEL) from exc
    return {
        "ok": True,
        "vat_code": vat_code,
        "lot_id": lot_id,
        "timer_id": timer_id,
        "replayed": False,
        "occupancy_stub": occupancy_stub,
    }


def close_dye_case(vat_code: str, lot_id: int, actor: str) -> dict[str, Any]:
    with session() as conn:
        run = _active_timer(conn, vat_code)
        if run:
            conn.execute(
                "UPDATE dye_timer_runs SET state='stopped', stopped_at=? WHERE id=?",
                (utc_now(), int(run["id"])),
            )
        conn.execute(
            "UPDATE yarn_lots SET dye_case_closed=1, status=? WHERE id=?",
            ("dyed", lot_id),
        )
        conn.execute(
            "UPDATE vat_registry SET occupied_lot_id=NULL, occupied_since=NULL WHERE vat_code=?",
            (vat_code,),
        )
        append_timeline_event(
            conn,
            lot_id,
            "dye_close",
            "染程结案",
            f"染缸 {vat_code} 染色循环结案",
            actor,
        )
    return {"ok": True}


def preview_wrong_dye_policy(lot_id: int) -> dict[str, Any]:
    return wrong_dye_rollback_or_shadow.check({"lot_id": lot_id})


def set_valve_feedback(vat_code: str, ok: bool) -> dict[str, Any]:
    with session() as conn:
        conn.execute(
            "UPDATE vat_registry SET valve_feedback_ok=? WHERE vat_code=?",
            (1 if ok else 0, vat_code),
        )
    # 甲写法无影子账：阀恢复不会自动产生或升正任何计时行，重新开计仍须走完整事务
    return {"vat_code": vat_code, "valve_feedback_ok": ok}
