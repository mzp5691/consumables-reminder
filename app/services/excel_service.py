"""Excel 服务（v0.3 家庭物品模板）：模板下载 / 按类型分支行级校验 / 整批事务导入 / 导出。"""
from __future__ import annotations

import io
import logging
from datetime import date

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from pydantic import ValidationError

from app.config import settings
from app.database import SessionLocal
from app.models.consumable import Consumable
from app.schemas.consumable import ImportFailure, ImportResult, ItemRow, validate_item_branch
from app.utils.responses import ApiError
from app.utils.timeutil import (
    TRIGGER_LABELS,
    add_cycle,
    compute_item_status,
    fmt_qty,
    parse_date_flexible,
    today_shanghai,
)

logger = logging.getLogger(__name__)

TEMPLATE_SHEET = "物品导入"
TEMPLATE_HEADERS = [
    "物品名称*", "分类", "提醒类型*", "上次更换日期", "周期月数", "周期天数",
    "到期日", "当前数量", "提醒阈值", "单位", "备注",
]
EXPORT_HEADERS = TEMPLATE_HEADERS + ["状态标签", "剩余天数", "已超天数", "归档状态"]

HEADER_FILL = PatternFill("solid", fgColor="E8F0FE")
HEADER_FONT = Font(bold=True)

# Excel 中文表头 -> ItemRow 字段
HEADER_FIELD_MAP: dict[str, str] = {
    "物品名称": "name",
    "分类": "category",
    "提醒类型": "trigger_type",
    "上次更换日期": "last_replaced_date",
    "周期月数": "cycle_months",
    "周期天数": "cycle_days",
    "到期日": "expiry_date",
    "当前数量": "current_stock",
    "提醒阈值": "low_stock_threshold",
    "单位": "unit",
    "备注": "remark",
}

# 提醒类型中文/英文互认
_TRIGGER_ALIASES: dict[str, str] = {
    "周期型": "cycle", "周期": "cycle", "cycle": "cycle",
    "保质期型": "expiry", "保质期": "expiry", "expiry": "expiry",
    "库存型": "stock", "库存": "stock", "stock": "stock",
}


def _header_to_field(header: str) -> str:
    text = str(header).strip().rstrip("*").split("(")[0].split("（")[0].strip()
    return HEADER_FIELD_MAP.get(text, text)


def build_template() -> bytes:
    """家庭物品导入模板：含三类型示例行与填表说明。"""
    wb = Workbook()
    ws = wb.active
    ws.title = TEMPLATE_SHEET
    ws.append(TEMPLATE_HEADERS)
    for col in range(1, len(TEMPLATE_HEADERS) + 1):
        cell = ws.cell(row=1, column=col)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center")
        ws.column_dimensions[get_column_letter(col)].width = 16
    # 三类型示例行
    ws.append(["净水器滤芯", "净水", "周期型", "2026-01-01", 6, "", "", "", "", "个",
               "示例：每 6 个月换一次（导入前请删除示例行）"])
    ws.append(["食用油", "厨房", "保质期型", "", "", "", "2027-06-01", "", "", "瓶", "示例：看保质期"])
    ws.append(["洗衣液", "清洁", "库存型", "", "", "", "", 0.5, 1, "瓶", "示例：只剩 0.5 瓶时提醒"])

    guide = wb.create_sheet("填表说明")
    guide.column_dimensions["A"].width = 110
    notes = [
        "【填表说明】",
        "1. 必填：物品名称、提醒类型（周期型/保质期型/库存型）。",
        "2. 周期型：填「上次更换日期」+「周期月数」或「周期天数」（二选一）；系统自动算下次到期日。",
        "3. 保质期型：填「到期日」。",
        "4. 库存型：填「当前数量」+「提醒阈值」+「单位」。",
        "5. 日期支持格式：2026-03-01 / 2026/3/1 / 2026年3月1日 / Excel 日期单元格。",
        "6. 任一行校验失败将整批回滚（不写入任何数据），并返回行级失败原因。",
        f"7. 单次导入上限 {settings.IMPORT_MAX_ROWS} 行。",
    ]
    for i, note in enumerate(notes, start=1):
        guide.cell(row=i, column=1, value=note)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _clean_value(value: object) -> object:
    """空单元格/空白字符串统一归一为 None（否则 int/float 字段会误报解析失败）。"""
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        return text or None
    return value


def _normalize_row(raw: dict) -> dict:
    """行 dict 键归一化（中文表头/字段名均可），提醒类型别名归一，空白值置 None。"""
    normalized: dict = {}
    for key, value in raw.items():
        normalized[_header_to_field(key)] = _clean_value(value)
    trigger = normalized.get("trigger_type")
    if trigger is not None:
        text = str(trigger).strip()
        normalized["trigger_type"] = _TRIGGER_ALIASES.get(text, text or "expiry")
    else:
        normalized["trigger_type"] = "expiry"
    return normalized


def validate_rows(rows: list[dict]) -> tuple[list[ItemRow], list[ImportFailure]]:
    """行级校验：全部通过才允许写入（任一失败整批回滚的前置）。"""
    validated: list[ItemRow] = []
    failures: list[ImportFailure] = []
    for idx, raw in enumerate(rows, start=2):  # Excel 行号从 2 起（1 为表头）
        try:
            row = ItemRow.model_validate(_normalize_row(raw))
            validate_item_branch(row)
            validated.append(row)
        except ValidationError as exc:
            first = exc.errors()[0]
            loc = ".".join(str(x) for x in first.get("loc", []))
            msg = str(first.get("msg", "校验失败")).replace("Value error, ", "")
            failures.append(ImportFailure(row=idx, reason=f"{loc}: {msg}" if loc else msg))
        except ApiError as exc:
            failures.append(ImportFailure(row=idx, reason=exc.message))
    return validated, failures


def parse_upload(data: bytes) -> list[dict]:
    """解析上传的 xlsx 字节流为行 dict 列表（键为模型字段名）。"""
    if len(data) > settings.UPLOAD_MAX_MB * 1024 * 1024:
        raise ValueError(f"文件超过 {settings.UPLOAD_MAX_MB}MB 上限")
    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    ws = wb[TEMPLATE_SHEET] if TEMPLATE_SHEET in wb.sheetnames else wb.active
    rows: list[dict] = []
    headers: list[str] | None = None
    for row in ws.iter_rows(values_only=True):
        if all(v is None or str(v).strip() == "" for v in row):
            continue
        if headers is None:
            headers = [_header_to_field(h) if h else "" for h in row]
            continue
        values = ["" if v is None else (v if not isinstance(v, str) else v.strip()) for v in row]
        rows.append({headers[i]: values[i] for i in range(min(len(headers), len(values)))})
        if len(rows) > settings.IMPORT_MAX_ROWS:
            raise ValueError(f"超出单次导入上限 {settings.IMPORT_MAX_ROWS} 行")
    wb.close()
    return rows


def import_items(rows: list[ItemRow], username: str, session=None) -> int:
    """整批事务写入；任何异常整体回滚。周期型自动算 next_due_date。

    session 可注入（迁移库/演练脚本用）；缺省自建会话。
    """
    own_session = session is None
    if own_session:
        session = SessionLocal()
    try:
        try:
            for item in rows:
                next_due = None
                if item.trigger_type == "cycle":
                    next_due = add_cycle(
                        item.last_replaced_date, item.cycle_months, item.cycle_days
                    )
                session.add(
                    Consumable(
                        name=item.name.strip(),
                        category=(item.category or "其他").strip(),
                        trigger_type=item.trigger_type,
                        unit=item.unit,
                        cycle_months=item.cycle_months,
                        cycle_days=item.cycle_days,
                        last_replaced_date=item.last_replaced_date,
                        next_due_date=next_due,
                        expiry_date=item.expiry_date,
                        current_stock=item.current_stock,
                        low_stock_threshold=item.low_stock_threshold,
                        status=item.status or "in_use",
                        remark=item.remark,
                        created_by=username,
                    )
                )
            session.commit()
        except Exception:
            session.rollback()
            raise
        logger.info("event=excel_import_ok username=%s rows=%s", username, len(rows))
        return len(rows)
    finally:
        if own_session:
            session.close()


def import_upload(data: bytes, username: str, session=None) -> ImportResult:
    """导入全流程：解析 -> 行级校验 ->（无失败才）整批事务写入。"""
    try:
        raw_rows = parse_upload(data)
    except ValueError as exc:
        return ImportResult(success=0, failures=[ImportFailure(row=0, reason=str(exc))])
    if not raw_rows:
        return ImportResult(success=0, failures=[ImportFailure(row=0, reason="未读取到任何数据行")])
    validated, failures = validate_rows(raw_rows)
    if failures:
        logger.info("event=excel_import_rejected username=%s failures=%s", username, len(failures))
        return ImportResult(success=0, failures=failures)
    count = import_items(validated, username, session=session)
    return ImportResult(success=count, failures=[])


def export_items(items: list[dict]) -> bytes:
    """按筛选条件导出（items 来自 item_service.to_view，含现算状态标签）。"""
    wb = Workbook()
    ws = wb.active
    ws.title = TEMPLATE_SHEET
    ws.append(EXPORT_HEADERS)
    for col in range(1, len(EXPORT_HEADERS) + 1):
        cell = ws.cell(row=1, column=col)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
    for item in items:
        ws.append([
            item["name"],
            item["category"],
            item["trigger_type"],
            item["last_replaced_date"] or "",
            item["cycle_months"] or "",
            item["cycle_days"] or "",
            item["expiry_date"] or "",
            item["current_stock_text"] or "",
            item["low_stock_threshold_text"] or "",
            item["unit"],
            item["remark"] or "",
            item["status_label"],
            item["days_left"] if item["days_left"] is not None else "",
            item["overdue_days"] if item["overdue_days"] is not None else "",
            item["status_text"],
        ])
    for col in range(1, len(EXPORT_HEADERS) + 1):
        ws.column_dimensions[get_column_letter(col)].width = 16
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
