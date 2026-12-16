"""v0.3 冒烟演练（不碰 data/app.db，用独立 data/smoke_v03.db）。

演练链路（每步打印结果，任一断言失败即非 0 退出）：
  ① 建 Mock 通道 + 周期型规则（7/3/0 + 追提醒 2 天/上限 60 天）
  ② 建物品：净水器滤芯，上次更换 = 6 个月前（使下次到期正好 7 天后 -> 命中 L7）
  ③ 扫描 -> 应发出 1 条"该换了"（success）
  ④ 同日重跑 -> 0 新增（同轮同级只发一次）
  ⑤ 点"已更换"（一键处理）-> next_due 推进 6 个月，period_key 变化
  ⑥ 再扫描 -> 不产生旧轮次提醒（hit=0 / 新增 0），历史轮次记录仍在

用法：
    .venv/Scripts/python.exe scripts/smoke_v03.py
"""
from __future__ import annotations

import os
import sys
from datetime import timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = REPO_ROOT / "data" / "smoke_v03.db"

# 必须在 import app 之前设置（config 在 import 时实例化）
DB_PATH.parent.mkdir(parents=True, exist_ok=True)
if DB_PATH.exists():
    DB_PATH.unlink()
os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH.as_posix()}"
os.environ["APP_ENV"] = "smoke"
os.environ["APP_SECRET_KEY"] = "smoke-secret-key"
os.environ["CONFIG_ENCRYPT_KEY"] = "smoke-fernet-key"
os.environ["CHANNEL_DAILY_BUDGET"] = "100"
os.environ["SEND_MIN_INTERVAL_SECONDS"] = "0"

sys.path.insert(0, str(REPO_ROOT))

import app.channels  # noqa: E402,F401 注册通道
import app.engine.triggers  # noqa: E402,F401 注册 Trigger
from app.database import SessionLocal, init_db  # noqa: E402
from app.engine.engine import run_rule  # noqa: E402
from app.models.channel import Channel  # noqa: E402
from app.models.notification import Notification  # noqa: E402
from app.models.reminder_rule import OVERDUE_FOLLOWUP, ReminderRule  # noqa: E402
from app.services import item_service  # noqa: E402
from app.services.handle_service import handle_item, list_item_history, period_key_of  # noqa: E402
from app.utils.security import encrypt_config  # noqa: E402
from app.utils.timeutil import add_months, today_shanghai  # noqa: E402


def step(index: int, title: str) -> None:
    print(f"\n[{index}/6] {title}")


def main() -> int:
    today = today_shanghai()
    init_db()
    db = SessionLocal()
    try:
        step(1, "建 Mock 通道 + 周期型规则")
        channel = Channel(
            name="Mock 通道", channel_type="mock", config=encrypt_config({}),
            target="", enabled=True,
        )
        db.add(channel)
        db.commit()
        db.refresh(channel)
        rule = ReminderRule(
            name="周期型默认（7/3/0 追提醒）",
            subject_type="consumable",
            trigger_type="cycle",
            scope_type="all",
            scope_value=[],
            advance_days=[7, 3, 0],
            scan_time="09:00",
            overdue_policy=OVERDUE_FOLLOWUP,
            followup_interval_days=2,
            followup_max_days=60,
            aggregate_threshold=0,
            channel_id=channel.id,
            message_template="【该换了】{name} 还有 {days_left} 天到更换周期（{next_due_date}），可以准备更换了。",
            aggregate_template="【家里这些该处理了】{today} 共 {total_count} 条：{first_lines}",
            enabled=True,
        )
        db.add(rule)
        db.commit()
        db.refresh(rule)
        print(f"    通道 #{channel.id} {channel.name} / 规则 #{rule.id} {rule.name}")

        step(2, "建物品：净水器滤芯（6 个月周期）")
        last_replaced = add_months(today + timedelta(days=7), -6)
        item = item_service.create_item(
            db,
            {
                "name": "净水器滤芯",
                "category": "净水",
                "trigger_type": "cycle",
                "cycle_months": 6,
                "last_replaced_date": last_replaced,
                "unit": "个",
                "remark": "型号 RO-400",
            },
            "smoke",
        )
        days_ago = (today - last_replaced).days
        print(
            f"    物品 #{item.id} {item.name}：上次更换 {last_replaced}（{days_ago} 天前）"
            f"，下次到期 {item.next_due_date}，period_key={period_key_of(item)}"
        )

        step(3, "第一次扫描：应发出 1 条『该换了』")
        summary = run_rule(rule.id, "manual", today)
        rows = db.query(Notification).filter(Notification.rule_id == rule.id).all()
        print(
            f"    候选 {summary.candidates} / 命中 {summary.hit} / 新占位 {summary.reserved}"
            f" / 发送成功 {summary.sent} / 失败 {summary.failed} / 取消 {summary.canceled}"
        )
        for row in rows:
            print(f"    -> [{row.status}] {row.content}  (period={row.period_key}, event={row.event_kind})")
        assert summary.reserved == 1 and summary.sent == 1, "第一次扫描未按预期发出 1 条"
        assert rows and rows[0].period_key == f"c:{item.next_due_date}", "period_key 不符合 c:<下次到期日>"
        print("    ✓ 通过")

        step(4, "同日重跑：0 新增（同轮同级只发一次）")
        again = run_rule(rule.id, "manual", today)
        total_after = db.query(Notification).count()
        print(
            f"    命中 {again.hit} / 新占位 {again.reserved} / 去重跳过 {again.skipped_dup}"
            f" / 通知总数 {total_after}"
        )
        assert again.reserved == 0 and again.skipped_dup == 1 and total_after == 1, "重跑去重失效"
        print("    ✓ 通过")

        step(5, "一键『已更换』：进入新轮次")
        old_period = period_key_of(item)
        result = handle_item(
            db, item.id, "replaced", today, operator="smoke", note="换了新滤芯", cost=199
        )
        db.refresh(item)
        print(
            f"    created={result['created']} / 下次到期 {result['next_due_date']}"
            f" / 新 period_key {result['new_period_key']}（旧 {old_period}）"
        )
        assert result["created"] is True
        assert result["next_due_date"] == add_months(today, 6).strftime("%Y-%m-%d")
        assert result["new_period_key"] != old_period, "轮次锚点未变化"
        print("    ✓ 通过")

        step(6, "再扫描：旧轮次不再提醒，历史记录仍在")
        after = run_rule(rule.id, "manual", today)
        total_final = db.query(Notification).count()
        history = list_item_history(db, item.id)
        print(
            f"    命中 {after.hit} / 新占位 {after.reserved}"
            f" / 通知总数 {total_final}（旧轮次记录保留）/ 处理日志 {len(history)} 条"
        )
        print(f"    新 period_key = {period_key_of(item)}")
        assert after.hit == 0 and after.reserved == 0, "旧轮次仍在产生提醒"
        assert total_final == 1, "历史轮次通知记录被误删"
        assert len(history) == 1 and history[0]["operator"] == "smoke"
        print("    ✓ 通过")

        print("\n=== 冒烟全部通过：扫描->提醒->一键更换->重新计时->旧轮次不再提醒 ===")
        return 0
    except AssertionError as exc:
        print(f"\n!!! 冒烟失败：{exc}")
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
