"""全系统唯一时间工具（v0.3 三类型版）。

约定：
- 任何代码禁止裸调 datetime.now()，统一使用 now_utc() / today_shanghai()。
- 时间戳统一存 UTC；业务日期（expiry_date/next_due_date/handled_date/scan_date）
  为 APP_TIMEZONE 自然日。
- 状态标签（该换了/快到期/该补货/正常）一律 compute_item_status() 现算，
  禁止落状态冗余列。
"""
from __future__ import annotations

import calendar
import logging
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from app.config import settings

logger = logging.getLogger(__name__)

# ---------------- 状态视图（v0.3：三类型统一口径） ----------------
VIEW_DUE = "due"            # 该换了（今天到期 + 已超期）
VIEW_SOON = "soon"          # 快到期（7 天内）
VIEW_STOCK = "stock"        # 该补货（库存不足）
VIEW_NORMAL = "normal"
VIEW_ARCHIVED = "archived"
VIEW_DISABLED = "disabled"

VIEW_LABELS: dict[str, str] = {
    VIEW_DUE: "该换了",
    VIEW_SOON: "快到期",
    VIEW_STOCK: "该补货",
    VIEW_NORMAL: "正常",
    VIEW_ARCHIVED: "已归档",
    VIEW_DISABLED: "已停用",
}

# 颜色固定：红 / 黄 / 橙 / 绿（归档灰）
VIEW_COLORS: dict[str, str] = {
    VIEW_DUE: "red",
    VIEW_SOON: "amber",
    VIEW_STOCK: "orange",
    VIEW_NORMAL: "green",
    VIEW_ARCHIVED: "gray",
    VIEW_DISABLED: "gray",
}

SOON_WINDOW_DAYS = 7  # 快到期窗口（首页"快到期"卡口径）

# 提醒类型
TRIGGER_CYCLE = "cycle"
TRIGGER_EXPIRY = "expiry"
TRIGGER_STOCK = "stock"
TRIGGER_TYPES = (TRIGGER_CYCLE, TRIGGER_EXPIRY, TRIGGER_STOCK)
TRIGGER_LABELS: dict[str, str] = {
    TRIGGER_CYCLE: "周期型（按周期更换）",
    TRIGGER_EXPIRY: "保质期型（到期提醒）",
    TRIGGER_STOCK: "库存型（低库存提醒）",
}
TRIGGER_SHORT_LABELS: dict[str, str] = {
    TRIGGER_CYCLE: "周期型",
    TRIGGER_EXPIRY: "保质期型",
    TRIGGER_STOCK: "库存型",
}


def get_tz() -> ZoneInfo:
    """业务时区（受 APP_TIMEZONE 控制）。"""
    return ZoneInfo(settings.APP_TIMEZONE)


def now_utc() -> datetime:
    """当前 UTC 时间（秒级截断），全系统时间戳唯一入口。"""
    return datetime.now(timezone.utc).replace(microsecond=0)


def now_local() -> datetime:
    """当前业务时区时间。"""
    return datetime.now(get_tz())


def today_shanghai() -> date:
    """当前业务时区自然日，扫描/到期判定统一用它。"""
    return now_local().date()


def to_local(dt: datetime) -> datetime:
    """UTC 时间 -> 业务时区时间；naive 输入按 UTC 处理。"""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(get_tz())


def to_utc(dt: datetime) -> datetime:
    """业务时区时间 -> UTC；naive 输入按业务时区处理。"""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=get_tz())
    return dt.astimezone(timezone.utc)


def as_utc(dt: datetime) -> datetime:
    """按落库约定解释时间：naive 视为 UTC（SQLite 存 UTC 墙钟、读回丢 tzinfo）。"""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def local_day_bounds_utc(day: date) -> tuple[datetime, datetime]:
    """某业务自然日的 [start, end) 区间换算为 UTC 时间，用于按上海自然日过滤。"""
    start_local = datetime.combine(day, time.min, tzinfo=get_tz())
    end_local = start_local + timedelta(days=1)
    return to_utc(start_local), to_utc(end_local)


def local_day_start_utc(day: date) -> datetime:
    return local_day_bounds_utc(day)[0]


def parse_scan_time(scan_time: str) -> tuple[int, int]:
    """解析 'HH:MM'，非法输入回退默认扫描时刻。"""
    try:
        parts = scan_time.strip().split(":")
        hh, mm = int(parts[0]), int(parts[1])
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return hh, mm
    except (ValueError, IndexError, AttributeError):
        pass
    hh, mm = settings.DEFAULT_SCAN_TIME.split(":")
    return int(hh), int(mm)


def next_scan_datetime(scan_time: str, now: datetime | None = None) -> datetime:
    """规则的下一次扫描时刻（业务时区）。"""
    if now is None:
        now = now_local()
    hh, mm = parse_scan_time(scan_time)
    candidate = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if candidate <= now:
        candidate = candidate + timedelta(days=1)
    return candidate


def days_left(due: date, today: date) -> int:
    """剩余自然日天数：0 = 今天到期，负数 = 已过期。"""
    return (due - today).days


def add_months(d: date, months: int) -> date:
    """按月推进日期（月末截断：1-31 + 1 个月 = 2-28/29）。"""
    month_index = d.month - 1 + months
    year = d.year + month_index // 12
    month = month_index % 12 + 1
    day = min(d.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def add_cycle(d: date, months: int | None, days: int | None) -> date:
    """周期推进：优先月，其次天。"""
    if months:
        return add_months(d, int(months))
    if days:
        return d + timedelta(days=int(days))
    return d


def fmt_qty(value: float | None) -> str:
    """数量展示：整数不带小数点（5 而非 5.0），其余保留最多两位。"""
    if value is None:
        return "0"
    number = float(value)
    if abs(number - round(number)) < 1e-9:
        return str(int(round(number)))
    return f"{number:.2f}".rstrip("0").rstrip(".")


@dataclass
class ItemStatus:
    """物品状态标签（现算，不落库）。"""

    view: str
    label: str
    color: str
    days_left: int | None = None
    overdue_days: int | None = None

    @property
    def view_text(self) -> str:
        return VIEW_LABELS.get(self.view, "")

    def as_dict(self) -> dict:
        return {
            "view": self.view,
            "view_text": VIEW_LABELS.get(self.view, ""),
            "label": self.label,
            "color": self.color,
            "days_left": self.days_left,
            "overdue_days": self.overdue_days,
        }


def compute_item_status(item, today: date | None = None) -> ItemStatus:
    """三类型统一状态计算（唯一实现，UI 与首页卡片共用）。

    - 周期型/保质期型：按 next_due_date / expiry_date 算剩余天数
    - 库存型：current_stock <= low_stock_threshold 即"该补货"（不显示天数）
    标签文案固定四种：还剩 N 天 / 今天该换 / 已超 N 天 / 库存 N
    """
    if today is None:
        today = today_shanghai()
    trigger_type = getattr(item, "trigger_type", TRIGGER_EXPIRY) or TRIGGER_EXPIRY
    status = getattr(item, "status", "in_use") or "in_use"

    if status == "archived":
        return ItemStatus(VIEW_ARCHIVED, "已归档", "gray")
    if status == "disabled":
        return ItemStatus(VIEW_DISABLED, "已停用", "gray")

    if trigger_type == TRIGGER_STOCK:
        stock = getattr(item, "current_stock", None)
        threshold = getattr(item, "low_stock_threshold", None)
        label = f"库存 {fmt_qty(stock)}"
        if threshold is not None and stock is not None and float(stock) <= float(threshold):
            return ItemStatus(VIEW_STOCK, label, VIEW_COLORS[VIEW_STOCK])
        return ItemStatus(VIEW_NORMAL, label, VIEW_COLORS[VIEW_NORMAL])

    due = (
        getattr(item, "next_due_date", None)
        if trigger_type == TRIGGER_CYCLE
        else getattr(item, "expiry_date", None)
    )
    if due is None:
        return ItemStatus(VIEW_NORMAL, "未设置日期", "gray")
    dl = days_left(due, today)
    if dl < 0:
        return ItemStatus(VIEW_DUE, f"已超 {-dl} 天", VIEW_COLORS[VIEW_DUE], dl, -dl)
    if dl == 0:
        return ItemStatus(VIEW_DUE, "今天该换", VIEW_COLORS[VIEW_DUE], 0, 0)
    if dl <= SOON_WINDOW_DAYS:
        return ItemStatus(VIEW_SOON, f"还剩 {dl} 天", VIEW_COLORS[VIEW_SOON], dl, None)
    return ItemStatus(VIEW_NORMAL, f"还剩 {dl} 天", VIEW_COLORS[VIEW_NORMAL], dl, None)


_DATE_SEPARATORS = ("-", "/", ".", "年", "月", "日")


def parse_date_flexible(value: object) -> date | None:
    """宽松日期解析：兼容 2026-3-1 / 2026/3/1 / 2026-03-01 / datetime / Excel 序列日期。"""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    # 去掉时间部分：2026-03-01 09:00:00 / 2026-03-01T09:00
    for sep in (" ", "T"):
        if sep in text:
            text = text.split(sep)[0]
    # 中文日期归一：2026年3月1日 -> 2026-3-1
    text = text.replace("年", "-").replace("月", "-").replace("日", "").strip("-")
    if text.isdigit() and len(text) == 8:
        try:
            return date(int(text[:4]), int(text[4:6]), int(text[6:8]))
        except ValueError:
            return None
    for sep in _DATE_SEPARATORS:
        if sep in text:
            parts = [p for p in text.split(sep) if p.strip()]
            if len(parts) == 3:
                try:
                    return date(int(parts[0]), int(parts[1]), int(parts[2]))
                except ValueError:
                    continue
    return None


def format_date(d: date | None) -> str:
    return d.strftime("%Y-%m-%d") if d else ""


def format_datetime(dt: datetime | None) -> str:
    if dt is None:
        return ""
    return to_local(dt).strftime("%Y-%m-%d %H:%M:%S")
