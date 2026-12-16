"""迁移库验收（team-lead 2026-11-18 第 4 条）：在真实库副本上跑完整链路。

链路：
  0) 复制 data/app.db.bak_20261117_210501 -> data/tmp/accept_0003.db（不碰线上库）
  1) 打印迁移前 PRAGMA table_info(consumable) 关键列
  2) alembic upgrade head 连跑两次（验证幂等：第二次应为 no-op）
  3) 打印迁移后 PRAGMA + alembic_version + 漂移检查结果
  4) 在迁移库上新增 周期型 / 保质期型 / 库存型 三类物品（QA 报 4001 的路径）
  5) 手动扫描三类规则 -> 各出 1 条提醒
  6) 点"已更换" -> 下一轮到期日重算
  7) 再扫描 -> 旧轮次不再提醒（新轮次按 L 级数重新计时）

用法：
    .venv/Scripts/python.exe scripts/accept_0003_migrated.py
任一断言失败 -> 非 0 退出。
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKUP = REPO_ROOT / "data" / "app.db.bak_20261117_210501"
WORK_DB = REPO_ROOT / "data" / "tmp" / "accept_0003.db"
PY = str(REPO_ROOT / ".venv" / "Scripts" / "python.exe")
if not Path(PY).exists():  # 兼容非 venv 环境
    PY = sys.executable

KEY_COLUMNS = ("quantity", "current_stock", "expiry_date", "next_due_date", "low_stock_threshold")


def step(index: int, title: str) -> None:
    print(f"\n[{index}/7] {title}")


def prisma(table: str) -> list[tuple[str, str, int]]:
    """PRAGMA table_info -> [(列名, 类型, notnull)]。"""
    conn = sqlite3.connect(str(WORK_DB))
    try:
        rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
        return [(r[1], r[2], int(r[3])) for r in rows]
    finally:
        conn.close()


def show_prisma(title: str) -> None:
    rows = prisma("consumable")
    print(f"    {title}（共 {len(rows)} 列，只列关键列）")
    for name, col_type, notnull in rows:
        if name in KEY_COLUMNS:
            flag = "NOT NULL" if notnull else "NULL 可空"
            print(f"      {name:<22}{col_type:<14}{flag}")


def run_alembic(label: str) -> str:
    env = dict(os.environ)
    env["DATABASE_URL"] = f"sqlite:///{WORK_DB.as_posix()}"
    proc = subprocess.run(
        [PY, "-m", "alembic", "upgrade", "head"],
        cwd=str(REPO_ROOT), env=env, capture_output=True, text=True, timeout=180,
    )
    out = (proc.stdout + proc.stderr).strip()
    print(f"    {label} -> exit={proc.returncode}")
    for line in [ln for ln in out.splitlines() if ln.strip()][-6:]:
        print(f"      | {line}")
    assert proc.returncode == 0, f"alembic upgrade {label} 失败：{out[-800:]}"
    return out


def main() -> int:
    if not BACKUP.exists():
        print(f"!!! 备份不存在：{BACKUP}")
        return 2
    WORK_DB.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        target = Path(str(WORK_DB) + suffix)
        if target.exists():
            target.unlink()
    shutil.copy2(BACKUP, WORK_DB)

    step(0, f"复制真实库副本 {BACKUP.name} -> data/tmp/{WORK_DB.name}")
    print(f"    大小 {WORK_DB.stat().st_size / 1024:.0f} KB")

    step(1, "迁移前 PRAGMA table_info(consumable)")
    show_prisma("v0.2 原表")

    step(2, "alembic upgrade head（第 1 次）")
    first = run_alembic("upgrade#1")
    step(2, "alembic upgrade head（第 2 次，验证幂等）")
    second = run_alembic("upgrade#2")
    ran_again = "Running upgrade" in second
    print(f"    第 2 次是否又执行迁移：{'是（不正常）' if ran_again else '否（幂等 ✅）'}")
    assert not ran_again, "第二次 upgrade 仍在执行迁移，不幂等"

    step(3, "迁移后 PRAGMA + 版本 + 漂移检查")
    show_prisma("迁移后表结构")
    notnull_map = {name: notnull for name, _, notnull in prisma("consumable")}
    assert notnull_map.get("current_stock") == 0, "current_stock 仍为 NOT NULL，0003 未生效"
    conn = sqlite3.connect(str(WORK_DB))
    try:
        row = conn.execute("SELECT version_num FROM alembic_version").fetchone()
        version = row[0] if row else ""
    finally:
        conn.close()
    print(f"    alembic_version = {version}")
    assert version == "0003v03nullable", f"版本号不是 0003：{version}"

    env = dict(os.environ)
    env["DATABASE_URL"] = f"sqlite:///{WORK_DB.as_posix()}"
    drift = subprocess.run(
        [PY, str(REPO_ROOT / "scripts" / "check_schema_drift.py"), str(WORK_DB)],
        cwd=str(REPO_ROOT), env=env, capture_output=True, text=True, timeout=120,
    )
    print("    " + (drift.stdout.strip().replace("\n", "\n    ") or "(无输出)"))
    assert drift.returncode == 0, "迁移库仍存在 schema 漂移"

    # ---------- 下面进入应用层：必须在 alembic 之后 import ----------
    os.environ["DATABASE_URL"] = f"sqlite:///{WORK_DB.as_posix()}"
    os.environ["APP_ENV"] = "accept"
    os.environ.setdefault("APP_SECRET_KEY", "accept-secret-key")
    os.environ.setdefault("CONFIG_ENCRYPT_KEY", "accept-fernet-key")
    os.environ["SEND_MIN_INTERVAL_SECONDS"] = "0"
    sys.path.insert(0, str(REPO_ROOT))

    import app.channels  # noqa: E402,F401
    import app.engine.triggers  # noqa: E402,F401
    from app.database import SessionLocal  # noqa: E402
    from app.engine.engine import run_rule  # noqa: E402
    from app.models.channel import Channel  # noqa: E402
    from app.models.notification import Notification  # noqa: E402
    from app.models.reminder_rule import ReminderRule  # noqa: E402
    from app.services import item_service  # noqa: E402
    from app.services.handle_service import handle_item, period_key_of  # noqa: E402
    from app.utils.security import encrypt_config  # noqa: E402
    from app.utils.timeutil import add_months, today_shanghai  # noqa: E402

    today = today_shanghai()
    db = SessionLocal()
    try:
        # 保证有可用通道：迁移库若已有通道就复用，没有就补一个 Mock
        channel = db.query(Channel).order_by(Channel.id).first()
        if channel is None:
            channel = Channel(name="Mock 通道(验收)", channel_type="mock",
                              config=encrypt_config({}), target="", enabled=True)
            db.add(channel)
            db.commit()
            db.refresh(channel)
        if channel.channel_type != "mock":
            channel.channel_type = "mock"
            channel.config = encrypt_config({})
            channel.enabled = True
            db.commit()
        print(f"    使用通道 #{channel.id} type={channel.channel_type}")

        # 迁移库里的三类规则（0002 补的默认规则），确认存在并指向 mock 通道
        rules = {}
        for rule in db.query(ReminderRule).filter(ReminderRule.enabled.is_(True)).all():
            rules.setdefault(rule.trigger_type, rule)
            rule.channel_id = channel.id
        db.commit()
        for tt in ("cycle", "expiry", "stock"):
            assert tt in rules, f"迁移库缺少 {tt} 规则"
            r = rules[tt]
            print(f"    规则 #{r.id} {tt}: advance_days={r.advance_days} policy={r.overdue_policy}")
            r.channel_id = channel.id

        step(4, "在迁移库上新增三类物品（QA 报 4001 的路径）")
        cycle_item = item_service.create_item(
            db,
            {
                "name": "验收-净水器滤芯",
                "category": "净水",
                "trigger_type": "cycle",
                "cycle_months": 6,
                "last_replaced_date": add_months(today, -6),
                "unit": "个",
                "remark": "型号 RO-400（型号按文本存）",
            },
            "accept",
        )
        expiry_item = item_service.create_item(
            db,
            {
                "name": "验收-牛奶",
                "category": "食品",
                "trigger_type": "expiry",
                "expiry_date": today + timedelta(days=1),  # 明天到期 -> 命中"提前 1 天"L1
                "unit": "盒",
            },
            "accept",
        )
        stock_item = item_service.create_item(
            db,
            {
                "name": "验收-洗洁精",
                "category": "清洁",
                "trigger_type": "stock",
                "current_stock": 0.5,
                "low_stock_threshold": 1,
                "unit": "瓶",
            },
            "accept",
        )
        print(f"    周期型 #{cycle_item.id} next_due={cycle_item.next_due_date} "
              f"stock={cycle_item.current_stock} type={type(cycle_item.current_stock).__name__}")
        print(f"    保质期型 #{expiry_item.id} expiry={expiry_item.expiry_date} "
              f"stock={expiry_item.current_stock}")
        print(f"    库存型 #{stock_item.id} current_stock={stock_item.current_stock} "
              f"阈值={stock_item.low_stock_threshold}")
        assert cycle_item.current_stock is None and expiry_item.current_stock is None
        assert float(stock_item.current_stock) == 0.5
        print("    ✓ 三类新增全部成功（不再 NOT NULL 报错）")

        step(5, "手动扫描三类规则")
        sent_by_type = {}
        for tt in ("cycle", "expiry", "stock"):
            summary = run_rule(rules[tt].id, "manual", today)
            sent_by_type[tt] = summary
            print(f"    {tt:<7} 候选 {summary.candidates} / 命中 {summary.hit} / 新占位 {summary.reserved}"
                  f" / 成功 {summary.sent} / 失败 {summary.failed} / 取消 {summary.canceled}")
        print(f"    通知总数 {db.query(Notification).count()}")
        for tt in ("cycle", "expiry", "stock"):
            assert sent_by_type[tt].reserved >= 1, f"{tt} 扫描未产生提醒"
        for row in db.query(Notification).order_by(Notification.id.desc()).limit(3).all():
            print(f"    -> [{row.status}] {row.content[:46]} (period={row.period_key})")

        # 「提前 1 天」与「今天该换(0)」是否互相冲突/重复（team-lead 指定确认项）
        print("    -- 保质期型 L1(提前1天) 与 L0(今天到期) 共存性 --")
        l1 = (
            db.query(Notification)
            .filter(Notification.subject_id == expiry_item.id, Notification.rule_id == rules["expiry"].id)
            .order_by(Notification.id.desc())
            .first()
        )
        tomorrow = today + timedelta(days=1)
        d0 = run_rule(rules["expiry"].id, "manual", tomorrow)  # 到了到期当天 -> L0
        l0 = (
            db.query(Notification)
            .filter(Notification.subject_id == expiry_item.id, Notification.rule_id == rules["expiry"].id)
            .order_by(Notification.id.desc())
            .first()
        )
        print(f"    L1 行 level={l1.trigger_level} period={l1.period_key} dedup={l1.dedup_key[:8]}")
        print(f"    L0 行 level={l0.trigger_level} period={l0.period_key} dedup={l0.dedup_key[:8]}"
              f"（本次新占位 {d0.reserved}）")
        assert l1.id != l0.id, "L0 没有独立成条，被 L1 吞掉了"
        assert l1.period_key == l0.period_key == f"e:{expiry_item.expiry_date}", "同一有效期应共用 period_key"
        assert l1.dedup_key != l0.dedup_key, "L1/L0 去重键相同，会互相顶掉"
        same_day = run_rule(rules["expiry"].id, "manual", tomorrow)  # 同一天重跑
        print(f"    同日重跑：新占位 {same_day.reserved} / 去重跳过 {same_day.skipped_dup}（应为 0 / 1）")
        assert same_day.reserved == 0 and same_day.skipped_dup == 1, "同日重跑又发了一条"
        print("    ✓ 结论：L1 与 L0 是同轮次的两个独立事件，各发一次，不冲突不重复")
        total_before = db.query(Notification).count()

        step(6, "一键『已更换』（周期型）-> 下一轮")
        old_period = period_key_of(cycle_item)
        result = handle_item(db, cycle_item.id, "replaced", today,
                            operator="accept", note="验收更换", cost=199)
        db.refresh(cycle_item)
        print(f"    created={result['created']} / 新 next_due={result['next_due_date']}"
              f" / period {old_period} -> {result['new_period_key']}")
        assert result["created"] is True
        assert result["next_due_date"] == add_months(today, 6).strftime("%Y-%m-%d")
        assert result["new_period_key"] != old_period

        step(7, "再扫描：确认旧轮次不再提醒、记录保留")
        again = run_rule(rules["cycle"].id, "manual", today)
        total_after = db.query(Notification).count()
        print(f"    周期型 命中 {again.hit} / 新占位 {again.reserved} / 去重跳过 {again.skipped_dup}"
              f" / 通知总数 {total_after}（旧轮次记录仍在）")
        assert again.reserved == 0, "旧轮次又被重新提醒了"
        assert total_after == total_before, "历史提醒记录被误删/误增"

        # 新轮次必须能重新计时：跑到"新下次到期日之前 7 天"，应命中 L7 且 period_key 已换新
        new_due = cycle_item.next_due_date
        probe_day = new_due - timedelta(days=7)
        fresh = run_rule(rules["cycle"].id, "manual", probe_day)
        newest = (
            db.query(Notification)
            .filter(Notification.subject_id == cycle_item.id, Notification.rule_id == rules["cycle"].id)
            .order_by(Notification.id.desc())
            .first()
        )
        print(f"    新轮次探针 {probe_day}：新占位 {fresh.reserved} / 命中 {fresh.hit}"
              f" / period={newest.period_key} level={newest.trigger_level}")
        assert fresh.reserved == 1, "新轮次没有重新提醒"
        assert newest.period_key == f"c:{new_due}", "新轮次 period_key 未随下次到期日更新"
        print("    ✓ 通过")

        print("\n=== 验收全部通过：迁移幂等 + 三类可建 + 扫描出提醒 + 一键更换进新轮次 ===")
        return 0
    except AssertionError as exc:
        print(f"\n!!! 验收失败：{exc}")
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
