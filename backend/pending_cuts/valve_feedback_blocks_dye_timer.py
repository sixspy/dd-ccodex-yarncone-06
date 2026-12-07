"""裁切：染缸阀反馈断禁开染程计时。

正确性口径（甲写法）：阀反馈校验与正式计时行写入在同一数据库事务内完成，
反馈断则整体回滚、正式计时行零增。本模块只提供硬闸，不承接任何影子草案秒数，
全项目唯一计时账为 backend.db.dye_timer_runs。
"""

from __future__ import annotations

from typing import Any

RULE_LABEL = "染缸阀反馈断禁开染程计时"


def check(context: dict[str, Any] | None = None) -> dict[str, Any]:
    """只读预检：返回当前缸阀态与裁决，不产生任何写入。"""
    ctx = context or {}
    valve_ok = bool(ctx.get("valve_feedback_ok"))
    return {
        "status": "ok" if valve_ok else "blocked",
        "rule": RULE_LABEL,
        "module": "valve_feedback_blocks_dye_timer",
        "context": ctx,
    }


def enforce(context: dict[str, Any]) -> None:
    """硬闸：阀反馈断（含邻缸借光——只认本缸 valve_feedback_ok）即拒开计。"""
    if not bool(context.get("valve_feedback_ok")):
        raise ValueError(RULE_LABEL)
