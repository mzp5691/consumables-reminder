"""创建初始管理员/操作员账号。

用法：
    python scripts/create_admin.py --username admin --password <密码> --role admin
    python scripts/create_admin.py --username cangguan --password <密码> --role operator
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.database import SessionLocal, init_db  # noqa: E402
from app.models.user import ROLE_ADMIN, ROLE_OPERATOR  # noqa: E402
from app.services.auth_service import create_user  # noqa: E402
from app.utils.logging_conf import setup_logging  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="创建用户账号")
    parser.add_argument("--username", required=True, help="用户名")
    parser.add_argument("--password", required=True, help="密码（至少 6 位）")
    parser.add_argument("--role", default=ROLE_ADMIN, choices=[ROLE_ADMIN, ROLE_OPERATOR])
    args = parser.parse_args()

    if len(args.password) < 6:
        print("错误：密码至少 6 位")
        return 1

    setup_logging()
    init_db()
    db = SessionLocal()
    try:
        user = create_user(db, args.username, args.password, args.role)
        print(f"OK：已创建 {args.role} 账号 {user.username}（id={user.id}）")
        return 0
    except Exception as exc:
        print(f"错误：{exc}")
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
