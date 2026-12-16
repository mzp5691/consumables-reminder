"""页面级自检（v0.3）：9 个页面 200 + 一键处理双击幂等 + 三卡口径 + 账号管理页。

用独立临时库（data/verify_v03.db），不碰 data/app.db；控制台逐项打印 PASS/FAIL。
"""
from __future__ import annotations

import os
import sys
from datetime import timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = REPO_ROOT / "data" / "verify_v03.db"
DB_PATH.parent.mkdir(parents=True, exist_ok=True)
if DB_PATH.exists():
    with open(DB_PATH, "wb"):
        pass
    DB_PATH.unlink()

os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH.as_posix()}"
os.environ["APP_ENV"] = "test"
os.environ["APP_SECRET_KEY"] = "verify-secret-key"
os.environ["CONFIG_ENCRYPT_KEY"] = "verify-fernet-key"
os.environ["SEND_MIN_INTERVAL_SECONDS"] = "0"

sys.path.insert(0, str(REPO_ROOT))

from fastapi.testclient import TestClient  # noqa: E402

import app.channels  # noqa: E402,F401
import app.engine.triggers  # noqa: E402,F401
from app.database import SessionLocal, init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models.consumable import Consumable  # noqa: E402
from app.services.auth_service import create_user  # noqa: E402
from app.utils.timeutil import add_months, today_shanghai  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(label: str, condition: bool, detail: str = "") -> None:
    RESULTS.append((label, bool(condition), detail))
    print(f"  {'PASS' if condition else 'FAIL'}  {label}" + (f"  ({detail})" if detail else ""))


def seed() -> dict:
    today = today_shanghai()
    session = SessionLocal()
    try:
        cycle_item = Consumable(
            name="净水器滤芯", category="净水", trigger_type="cycle", unit="个",
            cycle_months=6, last_replaced_date=add_months(today, -6),
            next_due_date=today, status="in_use", created_by="verify",
        )
        soon_item = Consumable(
            name="牙刷头", category="个护", trigger_type="cycle", cycle_days=90,
            last_replaced_date=today - timedelta(days=87), next_due_date=today + timedelta(days=3),
            status="in_use", created_by="verify",
        )
        stock_item = Consumable(
            name="洗衣液", category="清洁", trigger_type="stock", unit="瓶",
            current_stock=0.5, low_stock_threshold=1, status="in_use", created_by="verify",
        )
        expiry_item = Consumable(
            name="食用油", category="厨房", trigger_type="expiry", unit="瓶",
            expiry_date=today + timedelta(days=5), status="in_use", created_by="verify",
        )
        archived_item = Consumable(
            name="老数据滤芯", category="其他", trigger_type="expiry",
            expiry_date=today, status="archived", created_by="verify",
        )
        session.add_all([cycle_item, soon_item, stock_item, expiry_item, archived_item])
        session.commit()
        ids = {
            "cycle": cycle_item.id, "soon": soon_item.id, "stock": stock_item.id,
            "expiry": expiry_item.id, "archived": archived_item.id,
        }
        return ids
    finally:
        session.close()


def main() -> int:
    init_db()
    ids = seed()
    session = SessionLocal()
    create_user(session, "admin", "admin123", "admin")
    create_user(session, "alice", "alice123", "operator")
    session.close()

    today = today_shanghai()
    with TestClient(app) as client:
        print("\n[1] 登录")
        r = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
        check("POST /api/auth/login", r.status_code == 200 and r.json()["code"] == 0)

        print("\n[2] 页面可访问性（v0.3 路由）")
        for path in ("/", "/items", "/pending", "/history", "/rules", "/channels",
                     "/notifications", "/members", "/items/new",
                     f"/items/{ids['cycle']}/edit"):
            resp = client.get(path)
            check(f"GET {path}", resp.status_code == 200, f"status={resp.status_code}")

        print("\n[3] 首页三卡口径（该换了=周期型 / 快到期=保质期型 / 该补货=库存型）")
        home = client.get("/api/home/summary").json()["data"]
        cards = {c["view"]: c for c in home["cards"]}
        due_names = {i["name"] for i in cards["due"]["items"]}
        soon_names = {i["name"] for i in cards["soon"]["items"]}
        stock_names = {i["name"] for i in cards["stock"]["items"]}
        check("该换了 = 只含周期型（含今天/7天内/已超期）",
              due_names == {"净水器滤芯", "牙刷头"}, str(sorted(due_names)))
        check("快到期 = 只含保质期型（含今天/7天内/已过期）",
              soon_names == {"食用油"}, str(sorted(soon_names)))
        check("该补货 = 库存不足", "洗衣液" in stock_names, str(sorted(stock_names)))
        check("两类卡片互斥（无物品同时进两卡）", not (due_names & soon_names))
        check("归档不进入任何卡", "老数据滤芯" not in (due_names | soon_names | stock_names))
        check("每卡最多 5 条", all(len(c["items"]) <= 5 for c in home["cards"]))
        check("卡片带口径副标题", cards["due"]["subtitle"] == "周期型物品"
              and cards["soon"]["subtitle"] == "保质期型物品",
              f"{cards['due']['subtitle']}/{cards['soon']['subtitle']}")

        print("\n[4] 状态标签文案按类型不同")
        items = client.get("/api/consumables?view=all&size=50").json()["data"]["items"]
        labels = {i["name"]: i["status_label"] for i in items}
        check("周期型今天到期 -> 今天该换", labels["净水器滤芯"] == "今天该换", labels["净水器滤芯"])
        check("周期型 3 天后 -> 还剩 3 天", labels["牙刷头"] == "还剩 3 天", labels["牙刷头"])
        check("库存型 -> 库存 0.5（不带天数）", labels["洗衣液"] == "库存 0.5", labels["洗衣液"])
        colors = {i["name"]: i["status_color"] for i in items}
        check("颜色固定（红/黄/橙）",
              colors["净水器滤芯"] == "red" and colors["牙刷头"] == "amber"
              and colors["洗衣液"] == "orange")

        print("\n[5] 一键处理（≤2 次点击）与双击幂等")
        body = {"action": "replaced", "handled_date": today.isoformat(), "note": "verify"}
        first = client.post(f"/api/consumables/{ids['cycle']}/handle", json=body).json()
        second = client.post(f"/api/consumables/{ids['cycle']}/handle", json=body).json()
        check("首次处理 created=true", first["data"]["created"] is True)
        check("重复提交 created=false（幂等）", second["data"]["created"] is False)
        expected_due = add_months(today, 6).isoformat()
        check("周期型立即给出新到期日", first["data"]["next_due_date"] == expected_due,
              first["data"]["next_due_date"])
        check("new_period_key 已变", first["data"]["new_period_key"] == f"c:{expected_due}")
        hist = client.get(f"/api/consumables/{ids['cycle']}/history").json()["data"]
        check("双击只产生 1 条日志", len(hist) == 1, f"logs={len(hist)}")
        check("日志记录操作人", hist[0]["operator"] == "admin", hist[0]["operator"])

        print("\n[6] 库存型补货 → 解除提醒")
        restock = client.post(
            f"/api/consumables/{ids['stock']}/handle",
            json={"action": "restocked", "handled_date": today.isoformat(), "quantity": 3},
        ).json()
        check("补货 created=true", restock["data"]["created"] is True)
        after_stock = client.get("/api/home/counts").json()["data"]
        check("该补货计数归零", after_stock.get("stock") == 0, str(after_stock))

        print("\n[7] 类型与动作不匹配 -> 2004")
        bad = client.post(
            f"/api/consumables/{ids['expiry']}/handle",
            json={"action": "replaced", "handled_date": today.isoformat()},
        ).json()
        check("动作/类型不匹配返回 2004", bad["code"] == 2004, bad.get("message", ""))

        print("\n[8] 家庭成员账号管理页")
        members = client.get("/api/users").json()["data"]
        check("成员列表可读（2 个账号）", len(members) == 2, str([m["username"] for m in members]))
        new_user = client.post(
            "/api/users", json={"username": "bob", "password": "bob12345", "role": "operator"}
        ).json()
        check("管理员可新增成员", new_user["code"] == 0)
        bob_id = new_user["data"]["id"]
        check("重置密码", client.post(
            f"/api/users/{bob_id}/password", json={"password": "newpass123"}
        ).json()["code"] == 0)
        check("停用成员", client.post(
            f"/api/users/{bob_id}/enabled", json={"enabled": False}
        ).json()["data"]["enabled"] is False)
        check("停用后无法登录", client.post(
            "/api/auth/login", json={"username": "bob", "password": "newpass123"}
        ).json()["code"] in (3001, 3002))

        print("\n[9] 家庭成员（非 admin）看不到账号管理")
        client.post("/api/auth/login", json={"username": "alice", "password": "alice123"})
        check("operator 访问 /api/users -> 3002",
              client.get("/api/users").json()["code"] == 3002)
        check("operator 访问 /members 被重定向", client.get("/members", follow_redirects=False)
              .status_code in (302, 307))

        print("\n[10] 页面 HTML 关键元素（表单动态显隐 / 改期确认 / 一键按钮）")
        form_html = client.get(f"/items/{ids['soon']}/edit").text
        check("表单含三段 data-section（只显示所选类型的字段）",
              form_html.count('data-section="') == 3,
              f"count={form_html.count('data-section=')}")
        check("改期二次确认已接线", "改期会按新日期重新计时" in form_html)
        list_html = client.get("/items").text
        check("清单页有一键处理按钮", "openHandleModal(" in list_html)
        check("清单页已移除批次号/供应商/存放地点",
              all(k not in list_html for k in ("批次号", "供应商", "存放地点")))
        check("清单页保留历史归档入口", "历史归档" in list_html)
        notif_html = client.get("/notifications").text
        check("提醒记录页有 canceled 状态", "已取消" in notif_html)

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"\n=== {passed}/{total} 项通过 ===")
    if passed != total:
        for label, ok, detail in RESULTS:
            if not ok:
                print(f"  FAILED: {label} {detail}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
