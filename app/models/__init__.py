"""ORM 模型汇总（Alembic autogenerate 与 metadata 建表依赖此处全部导入）。"""
from app.models.audit_log import AuditLog
from app.models.base import Base
from app.models.channel import Channel
from app.models.consumable import Consumable
from app.models.notification import Notification
from app.models.reminder_rule import ReminderRule
from app.models.replacement_log import ReplacementLog
from app.models.scan_run import ScanRun
from app.models.user import User

__all__ = [
    "Base",
    "AuditLog",
    "Channel",
    "Consumable",
    "Notification",
    "ReminderRule",
    "ReplacementLog",
    "ScanRun",
    "User",
]
