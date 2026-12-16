"""QA：为页面级审计建独立库 qa/qa_live.db 并 seed（不碰 data/app.db）。

seed：周期型今天到期 / 保质期型 3 天后 / 库存充足 / 归档 1 条 / 周期剩8天 / 保质剩8天。
运行一次即可；随后：uvicorn app.main:app --port 8030 再跑 qa_round1_live.py。
"""
from __future__ import annotations

import os
import sys
from datetime import timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = REPO_ROOT / "qa" / "qa_live.db"
DB_PATH.parent.mkdir(parents=True, exist_ok=True)
if DB_PATH.exists():
    DB_PATH.unlink()

os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH.as_posix()}"
os.environ["APP_ENV"] = "test"
os.environ["APP_SECRET_KEY"] = "qa-live-secret"
os.environ["CONFIG_ENCRYPT_KEY"] = "qa-live-fernet"
os.environ["SEND_MIN_INTERVAL_SECONDS"] = "0"
os.environ["CHANNEL_DAILY_BUDGET"] = "100"

sys.path.insert(0, str(REPO_ROOT))

import app.channels  # noqa: E402,F401
import app.engine.triggers  # noqa: E402,F401
from app.database import SessionLocal, init_db  # noqa: E402
from app.models.consumable import Consumable  # noqa: E402
from app.services.auth_service import create_user  # noqa: E402
from app.utils.timeutil import add_months, today_shanghai  # noqa: E402

TODAY = today_shanghai()
init_db()
s = SessionLocal()
s.add_all([
    Consumable(name="净水器滤芯", category="净水", trigger_type="cycle", unit="个",
               cycle_months=6, last_replaced_date=add_months(TODAY, -6),
               next_due_date=TODAY, status="in_use", created_by="qa"),
    Consumable(name="周期剩8天", category="净水", trigger_type="cycle", unit="个",
               cycle_months=6, last_replaced_date=add_months(TODAY + timedelta(days=8), -6),
               next_due_date=TODAY + timedelta(days=8), status="in_use", created_by="qa"),
    Consumable(name="食用油", category="厨房", trigger_type="expiry", unit="瓶",
               expiry_date=TODAY + timedelta(days=3), status="in_use", created_by="qa"),
    Consumable(name="保质剩8天", category="厨房", trigger_type="expiry", unit="瓶",
               expiry_date=TODAY + timedelta(days=8), status="in_use", created_by="qa"),
    Consumable(name="洗衣液", category="清洁", trigger_type="stock", unit="瓶",
               current_stock=5, low_stock_threshold=1, status="in_use", created_by="qa"),
    Consumable(name="老数据滤芯", category="其他", trigger_type="expiry", unit="瓶",
               expiry_date=TODAY, status="archived", created_by="qa"),
])
create_user(s, "admin", "admin123", "admin")
s.commit()
s.close()
print("seeded:", DB_PATH)
