"""v0.3 约束对齐迁移（0003）：把 v0.2 遗留的 NOT NULL 放宽到与 v0.3 模型一致。

背景（QA 第二轮阻塞缺陷根因）：
0002 用 `batch_alter_table` 把 `quantity` 改名为 `current_stock`，
SQLite 重建表时会**继承原列的 NOT NULL**；而 v0.3 里周期型/保质期型物品没有库存，
`current_stock` 必须可空（模型 `nullable=True`）。
迁移库上因此新增/编辑周期型与保质期型物品、Excel 导入全部报
`NOT NULL constraint failed: consumable.current_stock`（4001）。

同类问题：`reminder_rule.repeat_policy` / `expire_silence_days` 在 v0.2 是 NOT NULL，
v0.3 已降级为 deprecated 可空字段（保留一版，见 ARCHITECTURE §5），
一并放宽，避免裸 SQL 插入默认规则时再次撞约束。

不改已执行的 0002（迁移历史不可变），新增本迁移做增量修正。

Revision ID: 0003v03nullable
Revises: 0002v03family
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0003v03nullable"
down_revision: Union[str, None] = "0002v03family"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _column_notnull(table: str, column: str) -> bool | None:
    """读当前列是否 NOT NULL（列不存在返回 None）。"""
    bind = op.get_bind()
    rows = bind.execute(sa.text(f"PRAGMA table_info({table})")).fetchall()
    for row in rows:
        if row[1] == column:
            return bool(row[3])
    return None


def upgrade() -> None:
    # 1) consumable.current_stock：库存型才有值，周期型/保质期型必须允许 NULL
    if _column_notnull("consumable", "current_stock"):
        with op.batch_alter_table("consumable") as batch:
            batch.alter_column(
                "current_stock",
                existing_type=sa.Numeric(12, 2),
                existing_nullable=False,
                nullable=True,
            )
        print("[0003] consumable.current_stock 已放宽为可空（周期型/保质期型无库存）")
    else:
        print("[0003] consumable.current_stock 已是可空，跳过")

    # 2) reminder_rule 两个 deprecated 字段：v0.3 起可空（值仅作历史留档）
    for column, column_type in (
        ("repeat_policy", sa.String(20)),
        ("expire_silence_days", sa.Integer()),
    ):
        if _column_notnull("reminder_rule", column):
            with op.batch_alter_table("reminder_rule") as batch:
                batch.alter_column(
                    column,
                    existing_type=column_type,
                    existing_nullable=False,
                    nullable=True,
                )
            print(f"[0003] reminder_rule.{column} 已放宽为可空（deprecated）")
        else:
            print(f"[0003] reminder_rule.{column} 已是可空，跳过")

    # 3) 自检：约束必须与模型一致，否则后续插入仍会炸
    still_not_null = [
        name for name in ("current_stock",) if _column_notnull("consumable", name)
    ]
    if still_not_null:
        raise RuntimeError(f"0003 自检失败：仍为 NOT NULL 的列 {still_not_null}")
    print("[0003] 自检通过：current_stock 可空")


def downgrade() -> None:
    # 回滚需要先把 NULL 填成 0，否则无法恢复 NOT NULL
    op.execute("UPDATE consumable SET current_stock = 0 WHERE current_stock IS NULL")
    with op.batch_alter_table("consumable") as batch:
        batch.alter_column(
            "current_stock",
            existing_type=sa.Numeric(12, 2),
            existing_nullable=True,
            nullable=False,
        )
    op.execute("UPDATE reminder_rule SET repeat_policy = 'once' WHERE repeat_policy IS NULL")
    op.execute("UPDATE reminder_rule SET expire_silence_days = 0 WHERE expire_silence_days IS NULL")
    with op.batch_alter_table("reminder_rule") as batch:
        batch.alter_column(
            "repeat_policy", existing_type=sa.String(20), existing_nullable=True, nullable=False
        )
        batch.alter_column(
            "expire_silence_days", existing_type=sa.Integer(), existing_nullable=True, nullable=False
        )
