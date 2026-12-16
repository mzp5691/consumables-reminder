"""提醒规则 schema（v0.3：overdue_policy + followup_interval_days + followup_max_days）。"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.reminder_rule import (
    DEFAULT_ADVANCE_DAYS,
    DEFAULT_TEMPLATES,
    OVERDUE_POLICIES,
    SCOPE_ALL,
    SCOPE_CATEGORY,
    SCOPE_SUBJECTS,
)
from app.utils.timeutil import TRIGGER_TYPES


class RuleIn(BaseModel):
    """规则新增/编辑请求体。"""

    name: str = Field(min_length=1, max_length=100)
    subject_type: str = "consumable"
    trigger_type: str = "cycle"
    scope_type: str = SCOPE_ALL
    scope_value: list[str | int] = []
    advance_days: list[int] = Field(default_factory=list)
    scan_time: str = "09:00"
    overdue_policy: str = "followup"
    followup_interval_days: int = Field(default=2, ge=1, le=365)
    followup_max_days: int = Field(default=60, ge=0, le=3650)
    aggregate_threshold: int = Field(default=5, ge=0, le=1000)
    channel_id: int
    message_template: str | None = None
    aggregate_template: str | None = None
    enabled: bool = True

    @field_validator("trigger_type")
    @classmethod
    def _check_trigger_type(cls, v: str) -> str:
        if v not in TRIGGER_TYPES:
            raise ValueError(f"提醒类型非法：{v}")
        return v

    @field_validator("scope_type")
    @classmethod
    def _check_scope(cls, v: str) -> str:
        if v not in (SCOPE_ALL, SCOPE_CATEGORY, SCOPE_SUBJECTS):
            raise ValueError(f"范围类型非法：{v}")
        return v

    @field_validator("overdue_policy")
    @classmethod
    def _check_policy(cls, v: str) -> str:
        if v not in OVERDUE_POLICIES:
            raise ValueError(f"逾期策略非法：{v}")
        return v

    @field_validator("advance_days")
    @classmethod
    def _check_advance(cls, v: list[int]) -> list[int]:
        cleaned: list[int] = []
        for d in v:
            if not 0 <= d <= 365:
                raise ValueError(f"提前天数须在 0~365 之间：{d}")
            if d not in cleaned:
                cleaned.append(d)
        return sorted(cleaned, reverse=True)

    @field_validator("scan_time")
    @classmethod
    def _check_scan_time(cls, v: str) -> str:
        parts = v.strip().split(":")
        if len(parts) != 2:
            raise ValueError("scan_time 格式应为 HH:MM")
        hh, mm = int(parts[0]), int(parts[1])
        if not (0 <= hh <= 23 and 0 <= mm <= 59):
            raise ValueError("scan_time 时刻非法")
        return f"{hh:02d}:{mm:02d}"

    @model_validator(mode="after")
    def _fill_defaults(self) -> "RuleIn":
        if self.scope_type in (SCOPE_CATEGORY, SCOPE_SUBJECTS) and not self.scope_value:
            raise ValueError("按类别/指定物品配置范围时，范围值不能为空")
        if self.scope_type == SCOPE_ALL:
            self.scope_value = []
        if not self.advance_days:
            self.advance_days = list(DEFAULT_ADVANCE_DAYS.get(self.trigger_type, [0]))
        if not self.message_template:
            self.message_template = DEFAULT_TEMPLATES.get(self.trigger_type, "")
        return self


class RuleOut(BaseModel):
    """规则响应体。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    subject_type: str
    trigger_type: str
    trigger_type_text: str = ""
    scope_type: str
    scope_value: list[Any] | None = None
    advance_days: list[int]
    scan_time: str
    overdue_policy: str
    overdue_policy_text: str = ""
    followup_interval_days: int
    followup_max_days: int
    aggregate_threshold: int
    channel_id: int
    channel_name: str = ""
    message_template: str
    aggregate_template: str = ""
    enabled: bool
    next_scan_at: str = ""
    retired_placeholders: list[str] = []
