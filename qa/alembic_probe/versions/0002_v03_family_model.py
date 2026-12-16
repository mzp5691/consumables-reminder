"""v0.3 家庭物品模型迁移（0002）。

对 v0.2 存量库安全执行：退役列先物理备份（consumable_v02_bak）再 drop；
历史行 trigger_type='expiry'；无有效期行归档；规则表新字段回填；
模板清洗；插入三套默认规则（存在通道时）。

Revision ID: 0002v03family
Revises: b6f26d5c77c1
"""
from __future__ import annotations

import re
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0002v03family"
down_revision: Union[str, None] = "b6f26d5c77c1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

RETIRED_COLUMNS = ("batch_no", "supplier", "location", "sku_code", "spec", "owner", "has_expiry")
RETIRED_INDEXES = ("idx_consumable_sku", "idx_consumable_has_expiry")
RETIRED_PLACEHOLDERS = ("batch_no", "location", "owner", "quantity", "sku_code", "spec", "supplier", "has_expiry")

DEFAULT_TEMPLATES = {
    "cycle": "【该换了】{name} 还有 {days_left} 天到更换周期（{next_due_date}），可以准备更换了。",
    "expiry": "【快到期】{name} 有效期至 {expiry_date}，还剩 {days_left} 天，请尽快使用。",
    "stock": "【该补货】{name} 只剩 {current_stock}{unit}（阈值 {low_stock_threshold}{unit}），该买了。",
}
DEFAULT_AGGREGATE = (
    "【家里这些该处理了】{today}「{rule_name}」共 {total_count} 条："
    "该换了 {due_count} / 快到期 {soon_count} / 该补货 {stock_count}。"
    "明细见清单页，最紧急：{first_lines}"
)


def upgrade() -> None:
    bind = op.get_bind()

    # 1) 退役列物理备份（xlsx 导出由 scripts/migrate_v02_to_v03.py 负责）
    op.execute(
        "CREATE TABLE IF NOT EXISTS consumable_v02_bak AS SELECT * FROM consumable"
    )

    # 2) consumable 新增 7 列（current_stock 走改名）
    with op.batch_alter_table("consumable") as batch:
        batch.add_column(sa.Column("trigger_type", sa.String(10), nullable=False, server_default="expiry"))
        batch.add_column(sa.Column("cycle_months", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("cycle_days", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("last_replaced_date", sa.Date(), nullable=True))
        batch.add_column(sa.Column("next_due_date", sa.Date(), nullable=True))
        batch.add_column(sa.Column("low_stock_threshold", sa.Numeric(12, 2), nullable=True))
        batch.add_column(sa.Column("last_handled_at", sa.DateTime(), nullable=True))

    # 3) quantity -> current_stock（改名保数据）
    with op.batch_alter_table("consumable") as batch:
        batch.alter_column("quantity", new_column_name="current_stock")

    # 4) 数据回填（必须在 drop has_expiry 之前）
    #    v0.2 是"公司仓库耗材"数据，迁移后一律 archived（历史归档只读，不参与提醒），
    #    由用户按家庭场景重新录入 / 从归档里恢复。
    op.execute("UPDATE consumable SET trigger_type = 'expiry' WHERE trigger_type IS NULL")
    op.execute("UPDATE consumable SET status = 'archived'")
    total_rows = bind.execute(sa.text("SELECT COUNT(*) FROM consumable")).scalar()
    archived_rows = bind.execute(
        sa.text("SELECT COUNT(*) FROM consumable WHERE status = :s"), {"s": "archived"}
    ).scalar()
    print(f"[0002] 历史数据归档：总 {total_rows} 条，archived {archived_rows} 条（不参与提醒）")

    # 5) 规则表新字段 + 回填
    with op.batch_alter_table("reminder_rule") as batch:
        batch.add_column(sa.Column("overdue_policy", sa.String(10), nullable=False, server_default="followup"))
        batch.add_column(sa.Column("followup_interval_days", sa.Integer(), nullable=False, server_default="2"))
        batch.add_column(sa.Column("followup_max_days", sa.Integer(), nullable=False, server_default="60"))
    op.execute(
        "UPDATE reminder_rule SET overdue_policy = CASE "
        "WHEN repeat_policy = 'daily_overdue' THEN 'followup' ELSE 'once' END"
    )
    op.execute(
        "UPDATE reminder_rule SET followup_max_days = COALESCE(expire_silence_days, 60) "
        "WHERE followup_max_days = 60"
    )

    # 6) 模板清洗：含退役占位符的规则改写为 v0.3 默认模板
    rules = bind.execute(sa.text("SELECT id, trigger_type, message_template FROM reminder_rule")).fetchall()
    for rule_id, trigger_type, template in rules:
        used = set(re.findall(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}", template or ""))
        if used & set(RETIRED_PLACEHOLDERS):
            new_template = DEFAULT_TEMPLATES.get(trigger_type or "cycle", DEFAULT_TEMPLATES["cycle"])
            bind.execute(
                sa.text("UPDATE reminder_rule SET message_template = :t WHERE id = :id"),
                {"t": new_template, "id": rule_id},
            )
            print(f"[0002] 模板清洗：rule id={rule_id} 含退役占位符 -> 已改写")

    # 7) 退役列索引与列
    with op.batch_alter_table("consumable") as batch:
        for index_name in RETIRED_INDEXES:
            try:
                batch.drop_index(index_name)
            except Exception:  # 索引不存在时忽略（幂等）
                pass
        for column_name in RETIRED_COLUMNS:
            try:
                batch.drop_column(column_name)
            except Exception:
                pass

    # 8) 新索引（扫描主索引 next_due_date 等）
    with op.batch_alter_table("consumable") as batch:
        batch.create_index("idx_consumable_trigger_type", ["trigger_type"])
        batch.create_index("idx_consumable_next_due", ["next_due_date"])

    # 9) notification 四列（period_key=轮次锚点 c:/e:/s: + event_kind/followup_seq/overdue_days）
    with op.batch_alter_table("notification") as batch:
        batch.add_column(sa.Column("event_kind", sa.String(10), nullable=False, server_default="level"))
        batch.add_column(sa.Column("period_key", sa.String(40), nullable=False, server_default=""))
        batch.add_column(sa.Column("followup_seq", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("overdue_days", sa.Integer(), nullable=True))
    op.create_index("idx_notification_period", "notification", ["period_key"])

    # 10) replacement_log 新表 + 幂等唯一索引（operator 必填：每人一个账号）
    op.create_table(
        "replacement_log",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("subject_id", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(20), nullable=False),
        sa.Column("handled_date", sa.Date(), nullable=False),
        sa.Column("note", sa.String(500), nullable=True),
        sa.Column("cost", sa.Numeric(12, 2), nullable=True),
        sa.Column("quantity", sa.Numeric(12, 2), nullable=True),
        sa.Column("operator", sa.String(50), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("subject_id", "action", "handled_date", name="uq_replacement_log_action"),
    )
    op.create_index("idx_replacement_log_subject", "replacement_log", ["subject_id", "handled_date"])

    # 11) 三套默认规则（按类型补齐：已存在同类型规则则不重复插入；channel_id 非空）
    channel_id = bind.execute(sa.text("SELECT MIN(id) FROM channel")).scalar()
    if channel_id:
        defaults = [
            ("周期型默认（7/3/0 追提醒）", "cycle", "[7, 3, 0]", "followup", 2, 60, DEFAULT_TEMPLATES["cycle"]),
            ("保质期型默认（30/7/0 过期一次）", "expiry", "[30, 7, 0]", "once", 2, 60, DEFAULT_TEMPLATES["expiry"]),
            ("库存型默认（即时补货）", "stock", "[0]", "none", 2, 60, DEFAULT_TEMPLATES["stock"]),
        ]
        existing_types = {
            row[0]
            for row in bind.execute(sa.text("SELECT DISTINCT trigger_type FROM reminder_rule")).fetchall()
        }
        inserted = []
        for name, ttype, advance, policy, interval, max_days, template in defaults:
            if ttype in existing_types:
                continue
            bind.execute(
                sa.text(
                    "INSERT INTO reminder_rule (name, subject_type, scope_type, trigger_type, "
                    "advance_days, scan_time, overdue_policy, followup_interval_days, followup_max_days, "
                    "aggregate_threshold, channel_id, message_template, aggregate_template, enabled, "
                    "repeat_policy, expire_silence_days, created_at, updated_at) "
                    "VALUES (:name, 'consumable', 'all', :ttype, :advance, "
                    "'09:00', :policy, :interval, :max_days, 5, :channel_id, :template, :agg, 1, "
                    "'once', 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
                {
                    "name": name, "ttype": ttype, "advance": advance, "policy": policy,
                    "interval": interval, "max_days": max_days, "channel_id": channel_id,
                    "template": template, "agg": DEFAULT_AGGREGATE,
                },
            )
            inserted.append(ttype)
        if inserted:
            print(f"[0002] 已补齐默认规则：{inserted}")
        else:
            print("[0002] 三类型规则均已存在，无需插入默认规则")
    else:
        print("[0002] 跳过默认规则：尚无通知通道（配置通道后可手动创建）")

    # 12) 迁移自检（口径供报告核对）
    log_count = bind.execute(sa.text("SELECT COUNT(*) FROM replacement_log")).scalar()
    status_rows = bind.execute(
        sa.text("SELECT status, COUNT(*) FROM consumable GROUP BY status")
    ).fetchall()
    index_rows = bind.execute(sa.text("PRAGMA index_list('consumable')")).fetchall()
    index_names = sorted(row[1] for row in index_rows)
    print(f"[0002] 自检① replacement_log 行数 = {log_count}")
    print(f"[0002] 自检② consumable 按状态分组 = {[(r[0], r[1]) for r in status_rows]}")
    print(f"[0002] 自检③ consumable 索引 = {index_names}")
    if "idx_consumable_next_due" not in index_names:
        raise RuntimeError("迁移自检失败：缺少 idx_consumable_next_due 索引")


def downgrade() -> None:
    bind = op.get_bind()
    op.drop_index("idx_notification_period", table_name="notification")
    with op.batch_alter_table("notification") as batch:
        batch.drop_column("overdue_days")
        batch.drop_column("followup_seq")
        batch.drop_column("period_key")
        batch.drop_column("event_kind")
    op.drop_index("idx_replacement_log_subject", table_name="replacement_log")
    op.drop_table("replacement_log")
    with op.batch_alter_table("reminder_rule") as batch:
        batch.drop_column("followup_max_days")
        batch.drop_column("followup_interval_days")
        batch.drop_column("overdue_policy")
    with op.batch_alter_table("consumable") as batch:
        batch.add_column(sa.Column("batch_no", sa.String(100), nullable=True))
        batch.add_column(sa.Column("supplier", sa.String(200), nullable=True))
        batch.add_column(sa.Column("location", sa.String(200), nullable=True))
        batch.add_column(sa.Column("sku_code", sa.String(100), nullable=True))
        batch.add_column(sa.Column("spec", sa.String(200), nullable=True))
        batch.add_column(sa.Column("owner", sa.String(50), nullable=True))
        batch.add_column(sa.Column("has_expiry", sa.Boolean(), nullable=False, server_default="1"))
    with op.batch_alter_table("consumable") as batch:
        batch.alter_column("current_stock", new_column_name="quantity")
        batch.drop_index("idx_consumable_next_due")
        batch.drop_index("idx_consumable_trigger_type")
        batch.drop_column("last_handled_at")
        batch.drop_column("low_stock_threshold")
        batch.drop_column("next_due_date")
        batch.drop_column("last_replaced_date")
        batch.drop_column("cycle_days")
        batch.drop_column("cycle_months")
        batch.drop_column("trigger_type")
    bind.execute(sa.text("DROP TABLE IF EXISTS consumable_v02_bak"))
