"""轮次化去重器：dedup_key 生成（精确公式）+ try_reserve（唯一索引兜底）。

公式（ARCHITECTURE v1.2 §2）：
    raw = f"{subject_type}|{subject_id}|{period_key}|{event_part}|{rule_id}"
    dedup_key = sha1(raw).hexdigest()   # 40 位小写

语义：同轮次同事件只发一次；更换/补货后 period_key 变 → 全部事件重新可发。
"""
from __future__ import annotations

import hashlib
import logging
from typing import Any

from sqlalchemy.exc import IntegrityError

from app.models.notification import Notification
from app.utils.timeutil import now_utc

logger = logging.getLogger(__name__)


def make_key(
    subject_type: str,
    subject_id: int,
    period_key: str,
    event_part: str,
    rule_id: int,
    round_anchor: str | None = None,
) -> str:
    """dedup_key 生成（严格按 v0.3 轮次化公式）。

    round_anchor 为兼容别名参数（与 period_key 二选一，同时给时以 period_key 为准）。
    """
    anchor = period_key or round_anchor or ""
    raw = f"{subject_type}|{subject_id}|{anchor}|{event_part}|{rule_id}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def try_reserve(session, payload: dict[str, Any]) -> Notification | None:
    """扫描事务内先 INSERT notification(status=pending) 占位。

    唯一索引冲突 = 本轮该事件已处理过 -> 返回 None 跳过（不报错不重发）。
    发送永远发生在落库之后。
    """
    row = Notification(status="pending", scheduled_at=now_utc(), **payload)
    try:
        with session.begin_nested():
            session.add(row)
            session.flush()
        return row
    except IntegrityError:
        logger.info(
            "event=dedup_reserve_skipped dedup_key=%s", payload.get("dedup_key", "")
        )
        return None
