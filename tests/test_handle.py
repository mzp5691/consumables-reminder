"""一键处理测试（P0-15/17 + H-2 幂等）：轮次重置、双击幂等、动作校验、状态视图。"""
from __future__ import annotations

import io
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy import func

from app.config import settings
from app.main import app
from app.models.consumable import Consumable
from app.models.replacement_log import ReplacementLog
from app.services.auth_service import create_user
from app.services.handle_service import handle_item, list_history, list_item_history
from app.services.item_service import list_items
from app.utils.responses import ApiError
from app.utils.timeutil import add_months
from tests.conftest import FAKE_TODAY


def test_cycle_handle_resets_next_due(db, make_item):
    """周期型：已更换 → 下次到期 = 处理日期 + 周期（用户最在意的一条）。"""
    item = make_item("净水器滤芯", due_offset=-3, months=6)
    result = handle_item(db, item.id, "replaced", FAKE_TODAY, note="换了新滤芯", operator="alice")
    assert result["created"] is True
    expected = add_months(FAKE_TODAY, 6)
    assert result["next_due_date"] == expected.strftime("%Y-%m-%d")
    db.refresh(item)
    assert item.last_replaced_date == FAKE_TODAY
    assert item.next_due_date == expected
    assert item.last_handled_at is not None
    assert item.status == "in_use"  # 周期型永不归档，进入下一轮


def test_handle_double_click_idempotent(db, make_item):
    """双击/网络重试：只产生一条日志、下次到期日只重算一次、不报错（H-2）。"""
    item = make_item("滤芯", due_offset=-2, months=6)
    first = handle_item(db, item.id, "replaced", FAKE_TODAY, operator="alice")
    db.refresh(item)
    next_due_after_first = item.next_due_date

    second = handle_item(db, item.id, "replaced", FAKE_TODAY, operator="alice")
    assert first["created"] is True
    assert second["created"] is False
    assert "已处理过" in second["message"]
    assert db.query(func.count(ReplacementLog.id)).scalar() == 1
    db.refresh(item)
    assert item.next_due_date == next_due_after_first  # 未被二次推进


def test_action_type_mismatch_rejected(db, make_item):
    """动作与类型不匹配 → 2004（cycle 只能 replaced / stock 只能 restocked）。"""
    cycle_item = make_item("滤芯", trigger_type="cycle")
    with pytest.raises(ApiError) as exc:
        handle_item(db, cycle_item.id, "consumed", FAKE_TODAY, operator="tester")
    assert exc.value.code == 2004

    stock_item = make_item("洗衣液", trigger_type="stock", stock=0.5, threshold=1)
    with pytest.raises(ApiError) as exc2:
        handle_item(db, stock_item.id, "replaced", FAKE_TODAY, operator="tester")
    assert exc2.value.code == 2004


def test_stock_restock_default_and_explicit(db, make_item):
    """库存型：已补货 → 数量恢复（默认阈值 2 倍，可手填）。"""
    item = make_item("洗衣液", trigger_type="stock", stock=0.5, threshold=1)
    r1 = handle_item(db, item.id, "restocked", FAKE_TODAY, operator="tester")
    db.refresh(item)
    assert float(item.current_stock) == 2.0  # 阈值 1 × 2

    item2 = make_item("纸巾", trigger_type="stock", stock=0, threshold=2)
    handle_item(db, item2.id, "restocked", FAKE_TODAY, operator="tester", quantity=10)
    db.refresh(item2)
    assert float(item2.current_stock) == 10.0


def test_expiry_consumed_archives(db, make_item):
    """保质期型：已用完 → 归档，主列表消失，'历史归档'可见，不再提醒。"""
    item = make_item("食用油", trigger_type="expiry", due_offset=-1)
    handle_item(db, item.id, "consumed", FAKE_TODAY, operator="tester", note="吃完了")
    db.refresh(item)
    assert item.status == "archived"

    assert all(i["id"] != item.id for i in list_items(db, page=1, size=50)["items"])
    archived = list_items(db, view="archived", page=1, size=50)["items"]
    assert any(i["id"] == item.id for i in archived)


def test_history_timeline(db, make_item):
    """处理历史：按物品可查时间线，备注/金额/操作人留痕。"""
    item = make_item("滤芯", due_offset=-1, months=6)
    handle_item(db, item.id, "replaced", FAKE_TODAY - timedelta(days=180), operator="alice", note="第一次", cost=199)
    handle_item(db, item.id, "replaced", FAKE_TODAY, operator="bob", note="第二次")
    timeline = list_item_history(db, item.id)
    assert len(timeline) == 2
    assert timeline[0]["handled_date"] >= timeline[1]["handled_date"]  # 倒序
    assert timeline[0]["action_label"] == "已更换"
    assert any(h["cost"] == 199.0 for h in timeline)
    global_history = list_history(db)
    assert global_history["total"] == 2
    assert global_history["items"][0]["subject_name"] == "滤芯"


def test_item_views_and_status_labels(db, make_item):
    """三卡视图口径与状态标签：due=只装周期型 / soon=只装保质期型 / stock=库存型。

    口径（卡片按提醒类型划分）：每张卡内保留完整紧迫度梯度
    （已超期/已过期(红) → 今天(红) → 还剩N天(黄)），窗口统一为今天+7 天。
    """
    make_item("该换A", due_offset=0)                                # 周期型 今天
    make_item("已超B", due_offset=-5)                               # 周期型 已超 5 天
    make_item("周期3天C", due_offset=3)                             # 周期型 还剩 3 天
    make_item("周期正常D", due_offset=20)                           # 周期型 不进任何卡
    make_item("牛奶", trigger_type="expiry", due_offset=3)          # 保质期型 还剩 3 天
    make_item("酸奶", trigger_type="expiry", due_offset=-2)         # 保质期型 已超 2 天
    make_item("该补货E", trigger_type="stock", stock=0.5, threshold=1)
    make_item("库存足F", trigger_type="stock", stock=5, threshold=1)
    make_item("归档G", due_offset=0, status="archived")

    due = list_items(db, view="due", page=1, size=50, today=FAKE_TODAY)
    soon = list_items(db, view="soon", page=1, size=50, today=FAKE_TODAY)
    stock = list_items(db, view="stock", page=1, size=50, today=FAKE_TODAY)
    allv = list_items(db, view="all", page=1, size=50, today=FAKE_TODAY)

    # 卡片按类型划分：due 只含周期型，soon 只含保质期型（互斥且覆盖 7 天窗口全梯度）
    assert {i["name"] for i in due["items"]} == {"该换A", "已超B", "周期3天C"}
    assert {i["name"] for i in soon["items"]} == {"牛奶", "酸奶"}
    assert {i["name"] for i in stock["items"]} == {"该补货E"}
    # 排序：已超期在前（超期天数降序），其余按剩余天数升序
    assert [i["name"] for i in due["items"]] == ["已超B", "该换A", "周期3天C"]
    assert [i["name"] for i in soon["items"]] == ["酸奶", "牛奶"]
    # 并集不丢物品（原来按日期混排时 due∪soon 的全部物品仍被覆盖）
    union = (
        {i["name"] for i in due["items"]}
        | {i["name"] for i in soon["items"]}
        | {i["name"] for i in stock["items"]}
    )
    assert union == {"该换A", "已超B", "周期3天C", "牛奶", "酸奶", "该补货E"}
    assert "归档G" not in {i["name"] for i in allv["items"]}  # 归档默认不展示

    labels = {i["name"]: i["status_label"] for i in allv["items"]}
    assert labels["该换A"] == "今天该换"
    assert labels["已超B"] == "已超 5 天"
    assert labels["周期3天C"] == "还剩 3 天"
    assert labels["牛奶"] == "还剩 3 天"
    assert labels["酸奶"] == "已超 2 天"
    assert labels["该补货E"] == "库存 0.5"
    assert labels["库存足F"] == "库存 5"

    colors = {i["name"]: i["status_color"] for i in allv["items"]}
    assert colors["周期3天C"] == "amber" and colors["牛奶"] == "amber"
    assert colors["该换A"] == "red" and colors["已超B"] == "red" and colors["酸奶"] == "red"


def test_due_card_only_cycle_type(db, make_item):
    """周期型还剩 3 天 → 在「该换了」卡（含还剩N天黄标），不在「快到期」卡。"""
    item = make_item("周期3天", due_offset=3)
    due_ids = {i["id"] for i in list_items(db, view="due", page=1, size=50, today=FAKE_TODAY)["items"]}
    soon_ids = {i["id"] for i in list_items(db, view="soon", page=1, size=50, today=FAKE_TODAY)["items"]}
    assert item.id in due_ids
    assert item.id not in soon_ids


def test_soon_card_only_expiry_type(db, make_item):
    """保质期型还剩 3 天 → 在「快到期」卡（含还剩N天黄标），不在「该换了」卡。"""
    item = make_item("牛奶", trigger_type="expiry", due_offset=3)
    due_ids = {i["id"] for i in list_items(db, view="due", page=1, size=50, today=FAKE_TODAY)["items"]}
    soon_ids = {i["id"] for i in list_items(db, view="soon", page=1, size=50, today=FAKE_TODAY)["items"]}
    assert item.id in soon_ids
    assert item.id not in due_ids


def test_overdue_sorted_first_in_each_card(db, make_item):
    """两类各自已超期/已过期 → 分别落在对应卡，且排在最前（超期天数降序）。"""
    make_item("周期超2天", due_offset=-2)
    make_item("周期今天", due_offset=0)
    make_item("周期3天后", due_offset=3)
    make_item("食品过期1天", trigger_type="expiry", due_offset=-1)
    make_item("食品过期4天", trigger_type="expiry", due_offset=-4)
    make_item("食品5天后", trigger_type="expiry", due_offset=5)

    due_names = [i["name"] for i in list_items(db, view="due", page=1, size=50, today=FAKE_TODAY)["items"]]
    soon_names = [i["name"] for i in list_items(db, view="soon", page=1, size=50, today=FAKE_TODAY)["items"]]
    assert due_names == ["周期超2天", "周期今天", "周期3天后"]
    assert soon_names == ["食品过期4天", "食品过期1天", "食品5天后"]


def test_no_item_dropped_from_three_cards(db, make_item):
    """口径迁移不丢物品：due ∪ soon ∪ stock 覆盖 7 天窗口内全部日期型 + 低库存型。"""
    make_item("周期超期", due_offset=-1)
    make_item("周期7天后", due_offset=7)          # 窗口边界（<= 今天+7）
    make_item("周期8天后", due_offset=8)          # 窗口外 → 不进任何卡
    make_item("食品过期", trigger_type="expiry", due_offset=-1)
    make_item("食品7天后", trigger_type="expiry", due_offset=7)
    make_item("食品8天后", trigger_type="expiry", due_offset=8)  # 窗口外
    make_item("低库存", trigger_type="stock", stock=0, threshold=2)

    def names(view):
        return {i["name"] for i in list_items(db, view=view, page=1, size=50, today=FAKE_TODAY)["items"]}

    union = names("due") | names("soon") | names("stock")
    assert union == {"周期超期", "周期7天后", "食品过期", "食品7天后", "低库存"}
    assert "周期8天后" not in union and "食品8天后" not in union


def test_early_replace_allowed(db, make_item):
    """提前更换（还没到期就换）：允许，按实际日期重算，旧轮次记录保留。"""
    item = make_item("滤芯", due_offset=10, months=6)
    result = handle_item(db, item.id, "replaced", FAKE_TODAY, operator="alice")
    assert result["created"] is True
    assert result["next_due_date"] == add_months(FAKE_TODAY, 6).strftime("%Y-%m-%d")
    assert result["new_period_key"] == "c:" + add_months(FAKE_TODAY, 6).strftime("%Y-%m-%d")


def test_backfill_past_handled_date(db, make_item):
    """补记过去日期：按填的日期算（不是今天），并进入新轮次。"""
    item = make_item("滤芯", due_offset=5, months=6)
    past = FAKE_TODAY - timedelta(days=20)
    result = handle_item(db, item.id, "replaced", past, operator="bob", note="上个月换的")
    expected = add_months(past, 6)
    assert result["next_due_date"] == expected.strftime("%Y-%m-%d")
    db.refresh(item)
    assert item.last_replaced_date == past
    assert item.next_due_date == expected


def test_operator_required(db, make_item):
    """每人一个账号：操作人必填（留痕可追溯），空操作人 -> 1001。"""
    item = make_item("滤芯", due_offset=-1)
    with pytest.raises(ApiError) as exc:
        handle_item(db, item.id, "replaced", FAKE_TODAY, operator="")
    assert exc.value.code == 1001
    with pytest.raises(ApiError) as exc2:
        handle_item(db, item.id, "replaced", FAKE_TODAY, operator="   ")
    assert exc2.value.code == 1001
    assert db.query(func.count(ReplacementLog.id)).scalar() == 0


def test_log_records_operator_and_cost(db, make_item):
    """日志必须落操作人；成本可空（型号只存文本，不做文件/图片）。"""
    item = make_item("滤芯", due_offset=-1)
    handle_item(db, item.id, "replaced", FAKE_TODAY, operator="alice", cost=199.5)
    log = db.query(ReplacementLog).one()
    assert log.operator == "alice"
    assert float(log.cost) == 199.5


# ---------------- API 护栏（鉴权 / 5MB 上限） ----------------

@pytest.fixture
def client(db):
    create_user(db, "admin", "admin123", "admin")
    with TestClient(app) as c:
        yield c


def _xlsx(rows: list[list]) -> bytes:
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


def test_api_unauthenticated_3001(client):
    r = client.get("/api/consumables")
    assert r.status_code == 401 and r.json()["code"] == 3001


def test_excel_over_size_limit_rejected(client, monkeypatch):
    """超过 UPLOAD_MAX_MB 的上传必须 1002 拒绝（用 MB=0 让小文件超限）。"""
    client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
    monkeypatch.setattr(settings, "UPLOAD_MAX_MB", 0)
    data = _xlsx([["滤芯", "净水", "周期型", "2026-01-01", 6, "", "", "", "", "个", ""]])
    r = client.post("/api/consumables/import", files={"file": ("big.xlsx", data, "application/octet-stream")})
    assert r.json()["code"] == 1002


def test_api_handle_and_history_flow(db, make_item):
    """API 层：handle 返回 created/next_due，重复提交 created=false。"""
    item = make_item("滤芯", due_offset=-1, months=6)
    from app.api.consumables import handle_item as api_handle
    from app.schemas.handle import HandleRequest
    from app.models.user import ROLE_ADMIN

    class _U:
        role = ROLE_ADMIN
        username = "tester"

    payload = HandleRequest(action="replaced", handled_date=FAKE_TODAY, note="api")
    r1 = api_handle(item.id, payload, user=_U(), db=db)
    r2 = api_handle(item.id, payload, user=_U(), db=db)
    assert r1["data"]["created"] is True
    assert r2["data"]["created"] is False
    assert db.query(func.count(ReplacementLog.id)).scalar() == 1
