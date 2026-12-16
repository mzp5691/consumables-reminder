"""QA P6：聚合消息 due_count/soon_count/stock_count 口径验证（进程内，独立临时库）。

预期语义（扫描命中统计，与首页三卡无关）：
- due_count  = 命中 subjects 中 compute_item_status.view=='due' 的条数（已超期+今天，任意日期型类型）
- soon_count = view=='soon'（剩 1..7 天，周期型/保质期型都算）
- stock_count= view=='stock'（低库存）
用聚合模板渲染一帧，核对计数与文案。
"""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
_TMP = Path(tempfile.mkdtemp(prefix="qa_render_"))
os.environ["APP_ENV"] = "test"
os.environ["DATABASE_URL"] = f"sqlite:///{(_TMP / 'r.db').as_posix()}"
os.environ["APP_SECRET_KEY"] = "qa-render-secret"
os.environ["CONFIG_ENCRYPT_KEY"] = "qa-render-fernet"
os.environ["SEND_MIN_INTERVAL_SECONDS"] = "0"
os.environ["LOG_DIR"] = str(_TMP / "logs")

sys.path.insert(0, str(REPO_ROOT))

from app.engine.renderer import render_aggregate  # noqa: E402
from app.engine.subject import ReminderSubject  # noqa: E402
from app.models.reminder_rule import ReminderRule  # noqa: E402

RESULTS = []


def check(label, cond, detail=""):
    RESULTS.append((label, bool(cond), detail))
    print(f"  {'PASS' if cond else 'FAIL'}  {label}" + (f"  [{detail}]" if detail else ""))


TODAY = date(2026, 3, 8)

rule = ReminderRule(
    name="聚合规则", subject_type="consumable", trigger_type="cycle", scope_type="all",
    scope_value=[], advance_days=[7, 3, 0], scan_time="09:00", overdue_policy="followup",
    followup_interval_days=2, followup_max_days=60, aggregate_threshold=0, channel_id=1,
    message_template="【该换了】{name}",
    aggregate_template=("【家里这些该处理了】{today}「{rule_name}」共 {total_count} 条："
                        "该换了 {due_count} / 快到期 {soon_count} / 该补货 {stock_count}。最紧急：{first_lines}"),
    enabled=True,
)

subjects = [
    # 周期型：已超 3 天 → due；今天 → due；剩 5 天 → soon；剩 10 天（正常，本不应进扫描命中，此处验证计数器仍只数 due/soon/stock）
    ReminderSubject("consumable", 1, "周期-超3天", "cycle", TODAY - timedelta(days=3), "in_use"),
    ReminderSubject("consumable", 2, "周期-今天", "cycle", TODAY, "in_use"),
    ReminderSubject("consumable", 3, "周期-剩5天", "cycle", TODAY + timedelta(days=5), "in_use"),
    ReminderSubject("consumable", 4, "周期-剩10天", "cycle", TODAY + timedelta(days=10), "in_use"),
    # 保质期型：已过期 1 天 → due；剩 2 天 → soon
    ReminderSubject("consumable", 5, "保质-超1天", "expiry", TODAY - timedelta(days=1), "in_use"),
    ReminderSubject("consumable", 6, "保质-剩2天", "expiry", TODAY + timedelta(days=2), "in_use"),
    # 库存型：低库存 → stock
    ReminderSubject("consumable", 7, "库存-低", "stock", None, "in_use",
                    metric={"current_stock": 0.5, "low_stock_threshold": 1, "unit": "瓶"}),
    # 库存充足 → normal，不计入
    ReminderSubject("consumable", 8, "库存-足", "stock", None, "in_use",
                    metric={"current_stock": 5, "low_stock_threshold": 1, "unit": "瓶"}),
]

text = render_aggregate(rule.aggregate_template, subjects, rule, TODAY)
print("  渲染结果:", text)
check("total_count = 8（扫描命中全量）", "共 8 条" in text, text[:60])
check("due_count = 3（周期超3+周期今天+保质超1，扫描命中统计）", "该换了 3" in text)
check("soon_count = 2（周期剩5+保质剩2）", "快到期 2" in text)
check("stock_count = 1（低库存 1 条）", "该补货 1" in text)
check("due_count/soon_count/stock_count 与首页三卡口径无耦合（含剩10天也不混入）",
      "该换了 3" in text and "快到期 2" in text)
check("最紧急行含已超期条目", "周期-超3天" in text)

passed = sum(1 for _, ok, _ in RESULTS if ok)
print(f"\n=== QA聚合口径 {passed}/{len(RESULTS)} PASS ===")
sys.exit(0 if passed == len(RESULTS) else 1)
