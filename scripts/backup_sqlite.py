"""SQLite 每日在线备份：VACUUM INTO + 保留 30 天。

建议随系统每日 02:00 由调度/NSSM/任务计划调用：
    python scripts/backup_sqlite.py [--keep 30] [--out data/backup]
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import settings  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="SQLite 在线备份")
    parser.add_argument("--keep", type=int, default=30, help="保留天数（默认 30）")
    parser.add_argument("--out", default=None, help="备份目录（默认 data/backup）")
    args = parser.parse_args()

    url = settings.database_url_resolved
    if not url.startswith("sqlite:///"):
        print("非 SQLite 数据库，MySQL 请使用 mysqldump 每日备份")
        return 1
    db_path = Path(url[len("sqlite:///"):])
    if not db_path.exists():
        print(f"数据库不存在：{db_path}")
        return 1

    out_dir = Path(args.out) if args.out else db_path.parent / "backup"
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("VACUUM INTO ?", (str(target),))
    finally:
        conn.close()
    print(f"OK：备份完成 -> {target}")

    # 清理过期备份
    cutoff = datetime.now() - timedelta(days=args.keep)
    removed = 0
    for f in out_dir.glob("backup_*.db"):
        try:
            stamp = datetime.strptime(f.stem, "backup_%Y%m%d_%H%M%S")
        except ValueError:
            continue
        if stamp < cutoff:
            f.unlink()
            removed += 1
    if removed:
        print(f"OK：清理过期备份 {removed} 个")
    return 0


if __name__ == "__main__":
    sys.exit(main())
