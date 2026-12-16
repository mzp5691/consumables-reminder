"""QA Round1 服务层审计：三卡口径（独立库 qa/qa_audit.db，不碰 data/app.db）。

验证点：
  P1 并集等价：due∪soon∪stock 与旧口径（按日期混排：dl<=0 该换 / 1<=dl<=7 快到期 / 低库存）逐 ID 等价，
     8 天窗口外物品两边都不出现；all tab 两边等价。
  P2 互斥：due 与 soon 无交集；各 view 无 SQL 重复行。
  P3 排序：due/soon 已超期在前（超期天数降序）→ 剩余天数升序；stock 按库存升序。
  P4 边界：还剩 7 天在卡内、还剩 8 天在卡外（周期型/保质期型各一）。
  P5 附带探针：遗留混合行（周期型带 expiry_date）在新旧口径下的行为（不作为 PASS/FAIL 依据，仅上报）。
"""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
_TMP = Path(tempfile.mkdtemp(prefix="qa_audit_"))
os.environ["APP_ENV"] = "test"
os.environ["DATABASE_URL"] = f"sqlite:///{(_TMP / 'qa_audit.db').as_posix()}"
os.environ["APP_SECRET_KEY"] = "qa-audit-secret"
os.environ["CONFIG_ENCRYPT_KEY"] = "qa-audit-fernet"
os.environ["SEND_MIN_INTERVAL_SECONDS"] = "0"
os.environ["LOG_DIR"] = str(_TMP / "logs")
os.environ["CHANNEL_DAILY_BUDGET"] = "100"

sys.path.insert(0, str(REPO_ROOT))

import app.channels  # noqa: E402,F401
import app.engine.triggers  # noqa: E402,F401
from app.database import SessionLocal, engine, init_db  # noqa: E402
import app.models  # noqa: E402,F401
from app.models.base import Base  # noqa: E402
from app.models.consumable import Consumable  # noqa: E402
from app.services.item_service import list_items  # noqa: E402
from app.utils.timeutil import add_months, today_shanghai  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(label: str, cond: bool, detail: str = "") -> None:
    RESULTS.append((label, bool(cond), detail))
    print(f"  {'PASS' if cond else 'FAIL'}  {label}" + (f"  [{detail}]" if detail else ""))


TODAY = today_shanghai()


def seed() -> dict[int, str]:
    init_db()
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    rows: list[Consumable] = []
    spec = [
        # (name, type, offset_days)  offset<0 已超期/已过期
        ("周期-超9天", "cycle", -9),
        ("周期-超5天", "cycle", -5),
        ("周期-今天", "cycle", 0),
        ("周期-剩3天", "cycle", 3),
        ("周期-剩7天", "cycle", 7),
        ("周期-剩8天", "cycle", 8),
        ("保质-超6天", "expiry", -6),
        ("保质-超2天", "expiry", -2),
        ("保质-今天", "expiry", 0),
        ("保质-剩3天", "expiry", 3),
        ("保质-剩7天", "expiry", 7),
        ("保质-剩8天", "expiry", 8),
    ]
    for name, ttype, off in spec:
        if ttype == "cycle":
            next_due = TODAY + timedelta(days=off)
            rows.append(Consumable(
                name=name, category="周期", trigger_type="cycle", unit="个",
                cycle_months=6, last_replaced_date=add_months(next_due, -6),
                next_due_date=next_due, status="in_use", created_by="qa",
            ))
        else:
            rows.append(Consumable(
                name=name, category="保质", trigger_type="expiry", unit="瓶",
                expiry_date=TODAY + timedelta(days=off), status="in_use", created_by="qa",
            ))
    # 库存型：低库存 2 条（不同库存量）+ 充足 1 条
    rows.append(Consumable(name="库存-低1", category="库存", trigger_type="stock", unit="瓶",
                           current_stock=0.5, low_stock_threshold=1, status="in_use", created_by="qa"))
    rows.append(Consumable(name="库存-低2", category="库存", trigger_type="stock", unit="瓶",
                           current_stock=1, low_stock_threshold=3, status="in_use", created_by="qa"))
    rows.append(Consumable(name="库存-充足", category="库存", trigger_type="stock", unit="瓶",
                           current_stock=5, low_stock_threshold=1, status="in_use", created_by="qa"))
    # 归档（今天到期）不进任何卡
    rows.append(Consumable(name="保质-归档今天", category="保质", trigger_type="expiry", unit="瓶",
                           expiry_date=TODAY, status="archived", created_by="qa"))
    session = SessionLocal()
    try:
        session.add_all(rows)
        session.commit()
        return {r.id: r.name for r in rows}
    finally:
        session.close()


def names_of(view: str) -> list[str]:
    s = SessionLocal()
    try:
        page = list_items(s, view=view, page=1, size=100, today=TODAY)
        return [i["name"] for i in page["items"]]
    finally:
        s.close()


def ids_of(view: str) -> set[int]:
    s = SessionLocal()
    try:
        page = list_items(s, view=view, page=1, size=100, today=TODAY)
        return {i["id"] for i in page["items"]}
    finally:
        s.close()


def row_map() -> dict[str, Consumable]:
    s = SessionLocal()
    try:
        return {r.name: r for r in s.query(Consumable).all()}
    finally:
        s.close()


def old_views(m: dict[str, Consumable]) -> dict[str, set[int]]:
    """旧口径推导（按日期混排，不区分 trigger_type）：dl<=0 该换 / 1<=dl<=7 快到期 / 低库存。"""
    soon_end = TODAY + timedelta(days=7)
    due, soon, stock = set(), set(), set()
    for r in m.values():
        if r.status == "archived":
            continue
        if r.trigger_type == "stock":
            if (r.current_stock is not None and r.low_stock_threshold is not None
                    and r.current_stock <= r.low_stock_threshold):
                stock.add(r.id)
            continue
        eff = r.next_due_date if r.trigger_type == "cycle" else r.expiry_date
        if eff is None:
            continue
        if eff <= TODAY:
            due.add(r.id)
        elif eff <= soon_end:
            soon.add(r.id)
    return {"due": due, "soon": soon, "stock": stock}


def main() -> int:
    m = row_map()
    old = old_views(m)
    new_due, new_soon, new_stock = ids_of("due"), ids_of("soon"), ids_of("stock")
    new_all = ids_of("all")
    due_n, soon_n, stock_n = names_of("due"), names_of("soon"), names_of("stock")

    print("[P1] 并集等价（新三卡 vs 旧口径推导）")
    check("due 卡 = 周期型超期/今天/剩3/剩7（互斥新口径）",
          due_n == ["周期-超9天", "周期-超5天", "周期-今天", "周期-剩3天", "周期-剩7天"],
          str(due_n))
    check("soon 卡 = 保质期型超期/今天/剩3/剩7",
          soon_n == ["保质-超6天", "保质-超2天", "保质-今天", "保质-剩3天", "保质-剩7天"],
          str(soon_n))
    check("stock 卡 = 低库存两条（充足不进）",
          set(stock_n) == {"库存-低1", "库存-低2"}, str(stock_n))
    new_union = new_due | new_soon | new_stock
    old_union = old["due"] | old["soon"] | old["stock"]
    check("并集等价：new due∪soon∪stock == 旧口径全集", new_union == old_union,
          f"仅新有={sorted(m[i] for i in new_union - old_union)} "
          f"仅旧有={sorted(m[i] for i in old_union - new_union)}")
    check("旧该换卡 ⊆ 新 due∪soon∪stock（不丢已超期混排物品）",
          old["due"] <= new_union)
    check("旧快到期卡 ⊆ 新 due∪soon∪stock（不丢7天内混排物品）",
          old["soon"] <= new_union)
    check("周期剩8天/保质剩8天 两边都不出现",
          ("周期-剩8天" not in due_n + soon_n + stock_n)
          and ("保质-剩8天" not in due_n + soon_n + stock_n)
          and m.get("周期-剩8天").id not in old_union and m.get("保质-剩8天").id not in old_union)
    check("库存充足不进任何卡", "库存-充足" not in due_n + soon_n + stock_n)
    non_archived = {r.id for r in m.values() if r.status != "archived"}
    check("all tab = 全部非归档（新旧等价，归档仍不出现）",
          new_all == non_archived and new_all >= new_union, f"all={len(new_all)}")
    check("归档物品（今天到期）不进任何卡/all",
          "保质-归档今天" not in due_n + soon_n + stock_n
          and all(r.id not in new_all for r in m.values() if r.status == "archived"))

    print("[P2] 互斥与重复行")
    check("due ∩ soon = 空", not (new_due & new_soon))
    check("due ∩ stock = 空", not (new_due & new_stock))
    check("soon ∩ stock = 空", not (new_soon & new_stock))
    for view in ("due", "soon", "stock", "all"):
        ids = ids_of(view)
        s = SessionLocal()
        total = list_items(s, view=view, page=1, size=1, today=TODAY)["total"]
        s.close()
        check(f"{view} view 无重复行（集合大小==total）", len(ids) == total,
              f"distinct={len(ids)} total={total}")

    print("[P3] 排序")
    check("due 卡排序：已超期在前(超期天数降序)→剩余天数升序",
          due_n == ["周期-超9天", "周期-超5天", "周期-今天", "周期-剩3天", "周期-剩7天"], str(due_n))
    check("soon 卡排序：已过期在前(降序)→剩余天数升序",
          soon_n == ["保质-超6天", "保质-超2天", "保质-今天", "保质-剩3天", "保质-剩7天"], str(soon_n))
    s = SessionLocal()
    stock_rows = list_items(s, view="stock", page=1, size=50, today=TODAY)["items"]
    s.close()
    stocks = [float(i["current_stock"]) for i in stock_rows]
    check("stock 卡排序：current_stock 升序（口径不变）", stocks == sorted(stocks), str(stocks))
    gaps = [float(i["low_stock_threshold"]) - float(i["current_stock"]) for i in stock_rows]
    print(f"  NOTE  缺口={gaps}（库存升序≠严格缺口升序，仅当阈值不同时分歧；口径『库存型不变』以库存升序为准）")

    print("[P5] 附带探针：遗留混合行（周期型带 expiry_date=今天，非本次改动引入路径）")
    s = SessionLocal()
    legacy = Consumable(name="遗留混合行", category="净水", trigger_type="cycle", unit="个",
                        cycle_months=6, last_replaced_date=add_months(TODAY + timedelta(days=20), -6),
                        next_due_date=TODAY + timedelta(days=20),
                        expiry_date=TODAY, status="in_use", created_by="qa")
    legacy2 = Consumable(name="遗留混合行2", category="厨房", trigger_type="expiry", unit="瓶",
                         expiry_date=TODAY + timedelta(days=20),
                         next_due_date=TODAY, status="in_use", created_by="qa")
    s.add_all([legacy, legacy2])
    s.commit()
    lid, lid2 = legacy.id, legacy2.id
    s.close()
    d2, s2, k2 = ids_of("due"), ids_of("soon"), ids_of("stock")
    old_after = old_views(row_map())
    # 旧口径（与 compute_item_status 同款：cycle 看 next_due / expiry 看 expiry_date）：
    # 遗留混合行的"另一类型残留日期"两边都不生效 → 新旧并集仍等价
    check("探针记录（不判成败）：遗留混合行新旧口径行为一致（都不命中）",
          lid not in (d2 | s2 | k2) and lid not in (old_after["due"] | old_after["soon"] | old_after["stock"]),
          f"new_hit={lid in (d2 | s2 | k2)} old_hit={lid in (old_after['due'] | old_after['soon'] | old_after['stock'])}")
    check("探针记录（不判成败）：反向混合行（expiry 带 stale next_due）新旧一致",
          lid2 not in (d2 | s2 | k2) and lid2 not in (old_after["due"] | old_after["soon"] | old_after["stock"]),
          f"new_hit={lid2 in (d2 | s2 | k2)} old_hit={lid2 in (old_after['due'] | old_after['soon'] | old_after['stock'])}")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"\n=== QA服务层审计 {passed}/{total} PASS ===")
    if passed != total:
        for label, ok, detail in RESULTS:
            if not ok:
                print(f"  FAILED: {label} [{detail}]")
        return 1
    return 0


if __name__ == "__main__":
    seed()
    sys.exit(main())
