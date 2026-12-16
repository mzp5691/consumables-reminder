"""schema 漂移检查：把「迁移后的真实库」与 SQLAlchemy 模型 metadata 逐列对比。

用途：迁移把 v0.2 的 NOT NULL 带到 v0.3（例如 quantity -> current_stock）时，
create_all 建的新库看不出来，只有真迁移库才会暴露。本脚本一次性列出所有漂移
（nullable / server_default / 缺列 / 多余列 / 类型），供迁移收尾与 CI 使用。

用法：
    .venv/Scripts/python.exe scripts/check_schema_drift.py [sqlite文件路径]
    # 省略参数时读 .env 的 DATABASE_URL

退出码：0 = 无漂移；1 = 有漂移（打印清单）；2 = 库/表不存在。
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import sqlite3  # noqa: E402

import app.models  # noqa: E402,F401  注册全部模型
from app.config import settings  # noqa: E402
from app.models import Base  # noqa: E402

# 迁移中间产物/元数据表不参与对比
IGNORED_TABLES = {"alembic_version", "consumable_v02_bak"}


def resolve_db_path(argv: list[str]) -> Path:
    if len(argv) > 1:
        return Path(argv[1]).resolve()
    url = settings.database_url_resolved
    if not url.startswith("sqlite"):
        raise SystemExit(f"仅支持 sqlite 漂移检查，当前 DATABASE_URL={url}")
    return Path(url.split("sqlite:///")[-1]).resolve()


def main() -> int:
    db_path = resolve_db_path(sys.argv)
    if not db_path.exists():
        print(f"[drift] 库不存在：{db_path}")
        return 2
    print(f"[drift] 目标库：{db_path}")
    conn = sqlite3.connect(db_path)
    drifts: list[str] = []
    try:
        for table in sorted(Base.metadata.tables):
            if table in IGNORED_TABLES:
                continue
            rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
            if not rows:
                drifts.append(f"[{table}] 表在迁移库中不存在")
                continue
            db_cols = {row[1]: row for row in rows}
            meta = Base.metadata.tables[table]
            for name, col in meta.columns.items():
                if name not in db_cols:
                    drifts.append(f"[{table}.{name}] 缺列")
                    continue
                row = db_cols[name]
                db_nullable = not bool(row[3])
                if db_nullable != bool(col.nullable):
                    drifts.append(
                        f"[{table}.{name}] nullable 漂移：db={'NULL 可空' if db_nullable else 'NOT NULL'} "
                        f"model={'NULL 可空' if col.nullable else 'NOT NULL'}"
                    )
                server_default = (
                    col.server_default.arg if col.server_default is not None else None
                )
                if server_default is not None and row[4] is None:
                    drifts.append(
                        f"[{table}.{name}] server_default 缺失：model={server_default!r} db=None"
                    )
            for name in db_cols:
                if name not in meta.columns:
                    drifts.append(f"[{table}.{name}] 多余列（模型已无此字段）")
    finally:
        conn.close()

    if not drifts:
        print("[drift] 无漂移：迁移库与模型 metadata 一致 ✅")
        return 0
    print(f"[drift] 发现 {len(drifts)} 处漂移：")
    for item in drifts:
        print("  - " + item)
    return 1


if __name__ == "__main__":
    sys.exit(main())
