"""注册表：SubjectRegistry + TriggerRegistry + ChannelRegistry。

约定：本模块不得 import 具体实现，实现方在自己的模块里调用 register_* 完成注册，
依赖方向 infra -> domain。
"""
from __future__ import annotations

from typing import Type

from app.engine.subject import SubjectAdapter
from app.utils.responses import CODE_INTERNAL, fail

SUBJECT_REGISTRY: dict[str, Type] = {}
TRIGGER_REGISTRY: dict[str, Type] = {}
CHANNEL_REGISTRY: dict[str, Type] = {}


def register_subject(subject_type: str):
    """注册对象类型适配器：@register_subject("consumable")。"""

    def decorator(cls):
        SUBJECT_REGISTRY[subject_type] = cls
        cls.subject_type = subject_type
        return cls

    return decorator


def register_trigger(trigger_type: str):
    """注册触发算法：@register_trigger("cycle")。"""

    def decorator(cls):
        TRIGGER_REGISTRY[trigger_type] = cls
        cls.trigger_type = trigger_type
        return cls

    return decorator


def register_channel(channel_type: str):
    """注册通知通道：@register_channel("pushplus")。"""

    def decorator(cls):
        CHANNEL_REGISTRY[channel_type] = cls
        cls.channel_type = channel_type
        return cls

    return decorator


def get_subject_adapter(subject_type: str):
    """按类型取适配器（实例）；未注册抛内部错误。"""
    cls = SUBJECT_REGISTRY.get(subject_type)
    if cls is None:
        raise fail(CODE_INTERNAL, f"未注册的对象类型：{subject_type}", http_status=500)
    return cls()


def get_trigger(trigger_type: str):
    """按类型取触发算法（实例）；未注册抛内部错误。"""
    cls = TRIGGER_REGISTRY.get(trigger_type)
    if cls is None:
        raise fail(CODE_INTERNAL, f"未注册的触发类型：{trigger_type}", http_status=500)
    return cls()


def get_channel_class(channel_type: str):
    """按类型取通道实现类；未注册抛内部错误。"""
    cls = CHANNEL_REGISTRY.get(channel_type)
    if cls is None:
        raise fail(CODE_INTERNAL, f"未注册的通道类型：{channel_type}", http_status=500)
    return cls


__all__ = [
    "SUBJECT_REGISTRY",
    "TRIGGER_REGISTRY",
    "CHANNEL_REGISTRY",
    "register_subject",
    "register_trigger",
    "register_channel",
    "get_subject_adapter",
    "get_trigger",
    "get_channel_class",
    "SubjectAdapter",
]
