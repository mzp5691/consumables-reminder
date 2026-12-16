"""Excel 导入导出测试（v0.3 家庭物品模板）：按类型分支校验、整批回滚、日期自适应。"""
from __future__ import annotations

import io
from datetime import date

from openpyxl import Workbook, load_workbook

from app.database import SessionLocal
from app.models.consumable import Consumable
from app.services.excel_service import (
    build_template,
    export_items,
    import_upload,
    parse_date_flexible,
    validate_rows,
)
from app.utils.timeutil import add_months, compute_item_status, parse_scan_time


def _build_xlsx(rows):
    wb = Workbook()
    ws = wb.active
    ws.title = "物品导入"
    ws.append(["物品名称*", "分类", "提醒类型*", "上次更换日期", "周期月数", "周期天数",
               "到期日", "当前数量", "提醒阈值", "单位", "备注"])
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_template_downloadable_and_parsable():
    data = build_template()
    wb = load_workbook(io.BytesIO(data))
    assert "物品导入" in wb.sheetnames
    assert "填表说明" in wb.sheetnames
    headers = [c.value for c in wb["物品导入"][1]]
    assert "提醒类型*" in headers


def test_date_flexible_parsing():
    assert parse_date_flexible("2026-3-1") == date(2026, 3, 1)
    assert parse_date_flexible("2026/3/1") == date(2026, 3, 1)
    assert parse_date_flexible("2026年3月1日") == date(2026, 3, 1)
    assert parse_date_flexible("20260301") == date(2026, 3, 1)
    assert parse_date_flexible("abc") is None
    assert parse_date_flexible("") is None


def test_add_months_month_end_clamp():
    assert add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert add_months(date(2026, 3, 8), 6) == date(2026, 9, 8)


def test_row_level_branch_validation():
    """按 trigger_type 分支校验：周期型缺上次更换日期/周期、库存型缺阈值都要行级失败。"""
    rows = [
        {"物品名称*": "滤芯OK", "分类": "净水", "提醒类型*": "周期型",
         "上次更换日期": "2026/1/1", "周期月数": 6},
        {"物品名称*": "滤芯缺日期", "分类": "净水", "提醒类型*": "周期型", "周期月数": 6},
        {"物品名称*": "滤芯缺周期", "分类": "净水", "提醒类型*": "周期型", "上次更换日期": "2026-01-01"},
        {"物品名称*": "洗衣液缺阈值", "分类": "清洁", "提醒类型*": "库存型", "当前数量": 0.5},
        {"物品名称*": "食用油缺到期", "分类": "厨房", "提醒类型*": "保质期型"},
        {"物品名称*": "坏类型", "分类": "其他", "提醒类型*": "未知型"},
    ]
    validated, failures = validate_rows(rows)
    assert len(validated) == 1
    assert validated[0].trigger_type == "cycle"
    assert {f.row for f in failures} == {3, 4, 5, 6, 7}


def test_import_any_failure_rolls_back_whole_batch():
    """任一行失败 -> 整批回滚，存量数据不受影响。"""
    session = SessionLocal()
    session.add(Consumable(name="存量滤芯", category="净水", trigger_type="cycle",
                           cycle_months=6, last_replaced_date=date(2026, 1, 1),
                           next_due_date=date(2026, 7, 1), status="in_use", created_by="seed"))
    session.commit()
    before = session.query(Consumable).count()

    data = _build_xlsx([
        ["新滤芯", "净水", "周期型", "2026-01-01", 6, "", "", "", "", "个", ""],
        ["坏行", "净水", "周期型", "", 6, "", "", "", "", "个", ""],  # 缺上次更换日期
        ["新大米", "厨房", "库存型", "", "", "", "", 2, 5, "袋", ""],
    ])
    result = import_upload(data, "tester")
    assert result.success == 0
    assert len(result.failures) == 1 and result.failures[0].row == 3
    assert "上次更换日期" in result.failures[0].reason or "必填" in result.failures[0].reason
    assert session.query(Consumable).count() == before
    session.close()


def test_import_success_three_types():
    """三类型混合导入成功：周期型自动算 next_due，库存/保质期字段正确落库。"""
    data = _build_xlsx([
        ["滤芯A", "净水", "周期型", "2026-01-01", 6, "", "", "", "", "个", ""],
        ["食用油", "厨房", "保质期型", "", "", "", "2027-06-01", "", "", "瓶", ""],
        ["洗衣液", "清洁", "库存型", "", "", "", "", 0.5, 1, "瓶", ""],
    ])
    result = import_upload(data, "tester")
    assert result.success == 3 and result.failures == []
    session = SessionLocal()
    cycle = session.query(Consumable).filter(Consumable.name == "滤芯A").one()
    assert cycle.next_due_date == date(2026, 7, 1)
    expiry = session.query(Consumable).filter(Consumable.name == "食用油").one()
    assert expiry.expiry_date == date(2027, 6, 1)
    stock = session.query(Consumable).filter(Consumable.name == "洗衣液").one()
    assert float(stock.current_stock) == 0.5 and float(stock.low_stock_threshold) == 1.0
    session.close()


def test_invalid_expiry_date_fails_row():
    """非法日期必须行级失败，禁止静默入库。"""
    data = _build_xlsx([
        ["坏日期", "厨房", "保质期型", "", "", "", "abc", "", "", "瓶", ""],
    ])
    result = import_upload(data, "tester")
    assert result.success == 0
    assert any("日期格式无法识别" in f.reason for f in result.failures)


def test_export_contains_status_label():
    view_items = [{
        "name": "滤芯", "category": "净水", "trigger_type": "cycle",
        "last_replaced_date": "2026-01-01", "cycle_months": 6, "cycle_days": None,
        "next_due_date": "2026-07-01", "expiry_date": "", "current_stock": None,
        "current_stock_text": "", "low_stock_threshold": None,
        "low_stock_threshold_text": "", "unit": "个", "remark": "",
        "status_label": "还剩 7 天", "days_left": 7, "overdue_days": None, "status_text": "在用",
    }]
    data = export_items(view_items)
    wb = load_workbook(io.BytesIO(data))
    ws = wb.active
    headers = [c.value for c in ws[1]]
    assert "状态标签" in headers and "剩余天数" in headers
    values = [c.value for c in ws[2]]
    assert values[headers.index("状态标签")] == "还剩 7 天"
    assert values[headers.index("剩余天数")] == 7


def test_status_compute_boundaries():
    """compute_item_status：今天该换 / 还剩 N 天 / 已超 N 天 / 库存 N。"""
    today = date(2026, 3, 8)
    from types import SimpleNamespace

    cycle = SimpleNamespace(trigger_type="cycle", status="in_use",
                            next_due_date=today, expiry_date=None)
    assert compute_item_status(cycle, today).label == "今天该换"
    cycle.next_due_date = date(2026, 3, 1)
    st = compute_item_status(cycle, today)
    assert st.label == "已超 7 天" and st.view == "due"
    cycle.next_due_date = date(2026, 3, 15)
    assert compute_item_status(cycle, today).view == "soon"

    stock = SimpleNamespace(trigger_type="stock", status="in_use", current_stock=0.5,
                            low_stock_threshold=1, unit="瓶")
    assert compute_item_status(stock, today).label == "库存 0.5"
    stock.current_stock = 3
    assert compute_item_status(stock, today).view == "normal"


def test_scan_time_parse_fallback():
    assert parse_scan_time("09:05") == (9, 5)
    assert parse_scan_time("bad") == (9, 0)
