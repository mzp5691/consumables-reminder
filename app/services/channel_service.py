"""通道服务：CRUD + config 加密落库 + 测试连通 + 今日额度视图。"""
from __future__ import annotations

import logging

from sqlalchemy.orm import Session

import app.channels  # noqa: F401 触发通道注册
from app.channels.base import NON_RETRYABLE_KINDS
from app.channels.executor import create_channel_instance, today_success_count
from app.config import settings
from app.engine.renderer import render_test_message
from app.models.channel import CHANNEL_TYPE_LABELS, Channel
from app.models.reminder_rule import ReminderRule
from app.utils.responses import ApiError, CODE_NOT_FOUND, CODE_PARAM
from app.utils.security import encrypt_config
from app.utils.timeutil import format_datetime, now_utc

logger = logging.getLogger(__name__)

# 各通道类型需要哪些 config 键（新建表单默认值来自环境变量）
CHANNEL_CONFIG_FIELDS: dict[str, list[str]] = {
    "pushplus": ["token"],
    "wxpusher": ["app_token", "url"],
    "wecom_webhook": ["webhook_url"],
    "mock": [],
}


def get_channel(db: Session, channel_id: int) -> Channel:
    row = db.get(Channel, channel_id)
    if row is None:
        raise ApiError(CODE_NOT_FOUND, f"通道不存在：{channel_id}", http_status=404)
    return row


def default_config(channel_type: str) -> dict:
    """新建通道表单默认值：PUSHPLUS_TOKEN / WXPUSHER_APP_TOKEN 仅作默认，主配置加密落库。"""
    if channel_type == "pushplus" and settings.PUSHPLUS_TOKEN:
        return {"token": settings.PUSHPLUS_TOKEN}
    if channel_type == "wxpusher" and settings.WXPUSHER_APP_TOKEN:
        return {"app_token": settings.WXPUSHER_APP_TOKEN}
    return {}


def to_view(db: Session, row: Channel) -> dict:
    usage = today_success_count(row.id)
    return {
        "id": row.id,
        "name": row.name,
        "channel_type": row.channel_type,
        "channel_type_text": CHANNEL_TYPE_LABELS.get(row.channel_type, row.channel_type),
        "target": row.target,
        "enabled": bool(row.enabled),
        "last_test_at": format_datetime(row.last_test_at) if row.last_test_at else None,
        "last_test_result": row.last_test_result,
        "today_sent": usage,
        "today_budget": settings.channel_budget(row.id),
        "config_keys": CHANNEL_CONFIG_FIELDS.get(row.channel_type, []),
    }


def create_channel(db: Session, payload: dict) -> Channel:
    channel_type = payload["channel_type"]
    if channel_type not in CHANNEL_TYPE_LABELS:
        raise ApiError(CODE_PARAM, f"通道类型非法：{channel_type}")
    config = payload.get("config") or default_config(channel_type)
    row = Channel(
        name=payload["name"],
        channel_type=channel_type,
        config=encrypt_config(config),
        target=payload.get("target", ""),
        enabled=bool(payload.get("enabled", True)),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def update_channel(db: Session, channel_id: int, payload: dict) -> Channel:
    row = get_channel(db, channel_id)
    if "name" in payload and payload["name"]:
        row.name = payload["name"]
    if "channel_type" in payload and payload["channel_type"] != row.channel_type:
        if payload["channel_type"] not in CHANNEL_TYPE_LABELS:
            raise ApiError(CODE_PARAM, f"通道类型非法：{payload['channel_type']}")
        row.channel_type = payload["channel_type"]
        row.config = encrypt_config(payload.get("config") or default_config(row.channel_type))
    elif "config" in payload and payload["config"]:
        row.config = encrypt_config(payload["config"])
    if "target" in payload:
        row.target = payload.get("target", "")
    if "enabled" in payload:
        row.enabled = bool(payload["enabled"])
    db.commit()
    db.refresh(row)
    return row


def delete_channel(db: Session, channel_id: int) -> None:
    row = get_channel(db, channel_id)
    in_use = db.query(ReminderRule).filter(ReminderRule.channel_id == channel_id).count()
    if in_use:
        raise ApiError(CODE_PARAM, f"通道被 {in_use} 条规则使用，请先调整规则后再删除")
    db.delete(row)
    db.commit()


def test_channel(db: Session, channel_id: int) -> dict:
    """测试连通性：发一条测试消息并留痕。"""
    row = get_channel(db, channel_id)
    impl = create_channel_instance(row)
    result = impl.send(row.target, render_test_message(format_datetime(now_utc()), "通道测试"))
    row.last_test_at = now_utc()
    row.last_test_result = "success" if result["ok"] else str(result["error_kind"])
    db.commit()
    if not result["ok"] and result["error_kind"] in NON_RETRYABLE_KINDS:
        logger.warning(
            "event=channel_test_failed channel_id=%s error_kind=%s raw=%s",
            channel_id, result["error_kind"], result["raw_error"],
        )
    return {"ok": result["ok"], "error_kind": result["error_kind"], "raw_error": result["raw_error"]}
