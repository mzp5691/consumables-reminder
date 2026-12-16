"""SQLite -> MySQL 数据搬迁（ARCHITECTURE §4.4 步骤 4）。

前置：
1. MySQL 已建库：utf8mb4 / innodb
2. 目标库已重放迁移：DATABASE_URL 指向 MySQL 后 `alembic upgrade head`
3. 运行本脚本：
    python scripts/migrate_sqlite_to_mysql.py --target mysql+pymysql://user:pwd@host:3306/consumables?charset=utf8mb4

流程：逐表 SELECT（源）-> 批量 INSERT（目标）-> COUNT 对账。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import settings  # noqa: E402
from app.models import (  # noqa: E402
    AuditLog, Base, Channel, Consumable, Notification, ReminderRule, ScanRun, User,
)

# 搬迁顺序：先业务主表再通知/水位（无 DB 外键约束，仅按可读性排序）
TABLES = [
    Consumable,
    Channel,
    ReminderRule,
    Notification,
    ScanRun,
    User,
    AuditLog,
]

BATCH_SIZE = 500


def main() -> int:
    parser = argparse.ArgumentParser(description="SQLite -> MySQL 数据搬迁")
    parser.add_argument("--target", required=True, help="目标 MySQL URL（mysql+pymysql://...）")
    parser.add_argument("--drop", action="store_true", help="搬迁前清空目标表（谨慎）")
    args = parser.parse_args()

    source_url = settings.database_url_resolved
    if not source_url.startswith("sqlite"):
        print("源必须是 SQLite（当前 DATABASE_URL 非 sqlite）")
        return 1

    src_engine = create_engine(source_url)
    dst_engine = create_engine(args.target, pool_pre_ping=True)

    # 目标库建表校验（若空库则直接创建，等价于 alembic upgrade head 的兜底）
    Base.metadata.create_all(dst_engine)

    src_session = sessionmaker(bind=src_engine)()
    dst_session = sessionmaker(bind=dst_engine)()

    total_moved = 0
    try:
        for model in TABLES:
            name = model.__tablename__
            src_count = src_session.scalar(select(func.count()).select_from(model)) or 0
            dst_count = dst_session.scalar(select(func.count()).select_from(model)) or 0
            if dst_count > 0:
                if args.drop:
                    dst_session.query(model).delete(synchronize_session=False)
                    dst_session.commit()
                    print(f"[{name}] 目标表已清空（--drop）")
                else:
                    print(f"[{name}] 目标已有 {dst_count} 行，跳过（使用 --drop 可覆盖）")
                    continue
            moved = 0
            for offset in range(0, src_count, BATCH_SIZE):
                rows = src_session.query(model).offset(offset).limit(BATCH_SIZE).all()
                objs = []
                for row in rows:
                    obj = model()
                    for col in model.__table__.columns:
                        setattr(obj, col.name, getattr(row, col.name))
                    objs.append(obj)
                dst_session.bulk_save_objects(objs)
                dst_session.commit()
                moved += len(objs)
            dst_count = dst_session.scalar(select(func.count()).select_from(model)) or 0
            status = "OK" if dst_count == src_count else "MISMATCH"
            print(f"[{name}] 源 {src_count} 行 -> 目标 {dst_count} 行  {status}")
            total_moved += moved
        print(f"\n完成：共搬迁 {total_moved} 行。")
        print("验证建议：手动重跑一次当日扫描，预期新增通知 = 0（dedup_key 幂等）。")
        return 0
    except Exception as exc:
        dst_session.rollback()
        print(f"搬迁失败：{exc}")
        return 1
    finally:
        src_session.close()
        dst_session.close()


if __name__ == "__main__":
    sys.exit(main())
