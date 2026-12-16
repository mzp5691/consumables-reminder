"""v0.2 -> v0.3 数据迁移辅助（Alembic 0002 之后的幂等收尾工具）。

职责（可重复执行，不破坏数据）：
1. 把 consumable_v02_bak 备份表导出为 xlsx（退役字段留档，供人工核对）
2. 历史仓库数据归档：无有效期/无到期日的行 -> status='archived'
3. 规则模板清洗：含退役占位符的 message_template 改写为 v0.3 默认模板，输出替换清单
4. 三套默认规则补齐（存在通道且尚无对应类型规则时插入）

用法：
    python scripts/migrate_v02_to_v03.py            # 在当前 DATABASE_URL 上执行
    python scripts/migrate_v02_to_v03.py --dry-run  # 只打印将要做的变更
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import sqlalchemy as sa  # noqa: E402
from openpyxl import Workbook  # noqa: E402

from app.database import engine  # noqa: E402
from app.models.reminder_rule import (  # noqa: E402
    DEFAULT_ADVANCE_DAYS,
    DEFAULT_AGGREGATE_TEMPLATE,
    DEFAULT_TEMPLATES,
    RETIRED_PLACEHOLDERS,
)

PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")


def export_backup_xlsx(dry_run: bool) -> None:
    """把 consumable_v02_bak 导出为 xlsx（退役字段留档）。"""
    with engine.connect() as conn:
        exists = conn.execute(
            sa.text("SELECT name FROM sqlite_master WHERE type='table' AND name='consumable_v02_bak'")
        ).fetchone()
        if not exists:
            print("[备份] 未发现 consumable_v02_bak（可能已是全新库），跳过")
            return
        rows = conn.execute(sa.text("SELECT * FROM consumable_v02_bak")).mappings().all()
    if not rows:
        print("[备份] consumable_v02_bak 为空，跳过")
        return
    out = Path("data") / "consumable_v02_bak.xlsx"
    if dry_run:
        print(f"[dry-run] 将导出 {len(rows)} 行 -> {out}")
        return
    out.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = "v02_backup"
    headers = list(rows[0].keys())
    ws.append(headers)
    for row in rows:
        ws.append(["" if row[h] is None else str(row[h]) for h in headers])
    wb.save(out)
    print(f"[备份] 已导出 {len(rows)} 行退役字段 -> {out}")


def archive_legacy_rows(dry_run: bool) -> int:
    """历史仓库数据归档：无有效到期信息的行 -> archived（首页不展示、引擎不扫描）。"""
    sql = (
        "UPDATE consumable SET status='archived' "
        "WHERE status='in_use' AND trigger_type='expiry' AND expiry_date IS NULL"
    )
    with engine.begin() as conn:
        count = conn.execute(sa.text(
            "SELECT COUNT(*) FROM consumable WHERE status='in_use' "
            "AND trigger_type='expiry' AND expiry_date IS NULL"
        )).scalar()
        if dry_run:
            print(f"[dry-run] 将归档 {count} 条无到期日的历史物品")
            return count
        conn.execute(sa.text(sql))
    print(f"[归档] 已归档 {count} 条历史物品（首页不展示，清单页'历史归档'可见）")
    return count


def clean_templates(dry_run: bool) -> int:
    """模板清洗：含退役占位符的规则改写为默认模板，输出清单。"""
    with engine.begin() as conn:
        rules = conn.execute(sa.text(
            "SELECT id, name, trigger_type, message_template FROM reminder_rule"
        )).mappings().all()
        changed = 0
        for rule in rules:
            used = set(PLACEHOLDER_RE.findall(rule["message_template"] or ""))
            retired = used & set(RETIRED_PLACEHOLDERS)
            if not retired:
                continue
            new_template = DEFAULT_TEMPLATES.get(rule["trigger_type"] or "cycle")
            print(f"[模板] rule #{rule['id']}「{rule['name']}」含退役占位符 {sorted(retired)} -> 改写")
            if not dry_run:
                conn.execute(
                    sa.text("UPDATE reminder_rule SET message_template=:t WHERE id=:i"),
                    {"t": new_template, "i": rule["id"]},
                )
            changed += 1
    print(f"[模板] 共 {'预计' if dry_run else '已'}改写 {changed} 条规则模板")
    return changed


def ensure_default_rules(dry_run: bool) -> None:
    """补齐三套默认规则（存在通道且该类型尚无规则时插入）。"""
    with engine.begin() as conn:
        channel_id = conn.execute(sa.text("SELECT MIN(id) FROM channel")).scalar()
        if not channel_id:
            print("[默认规则] 尚无通知通道，跳过（配置通道后可在规则页手动新建）")
            return
        existing = {
            r[0] for r in conn.execute(sa.text("SELECT DISTINCT trigger_type FROM reminder_rule")).fetchall()
        }
        specs = [
            ("周期型默认（7/3/0 追提醒）", "cycle", "followup"),
            ("保质期型默认（30/7/0 过期一次）", "expiry", "once"),
            ("库存型默认（即时补货）", "stock", "none"),
        ]
        for name, ttype, policy in specs:
            if ttype in existing:
                continue
            print(f"[默认规则] 插入「{name}」")
            if dry_run:
                continue
            conn.execute(
                sa.text(
                    "INSERT INTO reminder_rule (name, subject_type, scope_type, trigger_type, advance_days, "
                    "scan_time, overdue_policy, followup_interval_days, followup_max_days, aggregate_threshold, "
                    "channel_id, message_template, aggregate_template, enabled, created_at, updated_at) "
                    "VALUES (:n, 'consumable', 'all', :t, :adv, '09:00', :p, 2, 60, 5, :c, :m, :a, 1, "
                    "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
                {
                    "n": name, "t": ttype, "adv": str(DEFAULT_ADVANCE_DAYS[ttype]),
                    "p": policy, "c": channel_id, "m": DEFAULT_TEMPLATES[ttype],
                    "a": DEFAULT_AGGREGATE_TEMPLATE,
                },
            )


def self_check() -> None:
    """迁移自检（口径与报告一致）：日志行数 / 物品状态分布 / next_due_date 索引。"""
    with engine.connect() as conn:
        log_count = conn.execute(sa.text("SELECT COUNT(*) FROM replacement_log")).scalar()
        status_rows = conn.execute(
            sa.text("SELECT status, COUNT(*) FROM consumable GROUP BY status")
        ).fetchall()
        index_names = sorted(
            row[1] for row in conn.execute(sa.text("PRAGMA index_list('consumable')")).fetchall()
        )
    print(f"[自检①] replacement_log 行数 = {log_count}")
    print(f"[自检②] consumable 状态分布 = {[(r[0], r[1]) for r in status_rows]}")
    print(f"[自检③] consumable 索引 = {index_names}")
    print(
        "[自检④] next_due_date 索引存在 = "
        f"{'idx_consumable_next_due' in index_names}"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="v0.2 -> v0.3 迁移收尾（幂等）")
    parser.add_argument("--dry-run", action="store_true", help="只打印变更不写库")
    args = parser.parse_args()
    print(f"目标库：{engine.url}")
    export_backup_xlsx(args.dry_run)
    archive_legacy_rows(args.dry_run)
    clean_templates(args.dry_run)
    ensure_default_rules(args.dry_run)
    if not args.dry_run:
        self_check()
    print("完成。建议再跑一次当日扫描验证：旧轮次不重发、新类型可提醒。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
