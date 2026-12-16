"""迁移演练（v0.2 -> v0.3）：在 v0.2 副本库上跑 alembic upgrade head 并核对口径。

覆盖验收：老数据 status=archived 且 trigger_type=expiry、replacement_log 建表、
next_due_date 索引存在、退役列已删、notification 新列齐全。
不触碰 data/app.db，只在临时目录的副本上执行。
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
V02_SNAPSHOT = REPO_ROOT / "data" / "backup" / "backup_20261117_102927.db"


def _copy_v02_db(tmp_path: Path) -> Path:
    if not V02_SNAPSHOT.exists():
        pytest.skip(f"缺少 v0.2 备份库快照：{V02_SNAPSHOT}")
    target = tmp_path / "v02_copy.db"
    shutil.copy2(V02_SNAPSHOT, target)
    return target


def _run_alembic(db_path: Path) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["DATABASE_URL"] = f"sqlite:///{db_path.as_posix()}"
    env["APP_ENV"] = "test"
    env.setdefault("APP_SECRET_KEY", "test-secret-key-for-pytest")
    env.setdefault("CONFIG_ENCRYPT_KEY", "test-fernet-key-for-pytest")
    return subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )


@pytest.fixture(scope="module")
def migrated_db(tmp_path_factory) -> Path:
    tmp_path = tmp_path_factory.mktemp("migrate")
    db_path = _copy_v02_db(tmp_path)
    result = _run_alembic(db_path)
    assert result.returncode == 0, f"alembic upgrade 失败：\n{result.stdout}\n{result.stderr}"
    return db_path


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def test_legacy_rows_archived_and_expiry(migrated_db: Path):
    """老数据：全部 status=archived，trigger_type=expiry，且条数与 v0.2 一致。"""
    with sqlite3.connect(migrated_db) as src:
        before = src.execute("SELECT COUNT(*) FROM consumable_v02_bak").fetchone()[0]
    with sqlite3.connect(migrated_db) as conn:
        total = conn.execute("SELECT COUNT(*) FROM consumable").fetchone()[0]
        archived = conn.execute(
            "SELECT COUNT(*) FROM consumable WHERE status='archived'"
        ).fetchone()[0]
        expiry = conn.execute(
            "SELECT COUNT(*) FROM consumable WHERE trigger_type='expiry'"
        ).fetchone()[0]
    assert total == before == archived  # 行数对账 + 全部归档
    assert expiry == total


def test_retired_columns_dropped(migrated_db: Path):
    """batch_no/supplier/location/sku_code/spec/owner/has_expiry 必须删干净。"""
    with sqlite3.connect(migrated_db) as conn:
        cols = _columns(conn, "consumable")
        bak_cols = _columns(conn, "consumable_v02_bak")
    for retired in ("batch_no", "supplier", "location", "sku_code", "spec", "owner", "has_expiry"):
        assert retired not in cols, f"退役列未删除：{retired}"
        assert retired in bak_cols, f"备份表未保留退役列：{retired}"
    assert {"trigger_type", "cycle_months", "cycle_days", "last_replaced_date",
            "next_due_date", "current_stock", "low_stock_threshold",
            "last_handled_at"} <= cols


def test_replacement_log_created(migrated_db: Path):
    """新表 + 按钮级幂等唯一索引。"""
    with sqlite3.connect(migrated_db) as conn:
        cols = _columns(conn, "replacement_log")
        indexes = conn.execute("PRAGMA index_list('replacement_log')").fetchall()
        row_count = conn.execute("SELECT COUNT(*) FROM replacement_log").fetchone()[0]
    assert {"subject_id", "action", "handled_date", "note", "cost", "quantity",
            "operator", "created_at"} <= cols
    unique_flags = {row[1]: row[2] for row in indexes}  # name -> unique
    assert any(flag == 1 for flag in unique_flags.values()), "缺少唯一索引（按钮幂等）"
    assert row_count == 0


def test_notification_new_columns(migrated_db: Path):
    """notification 新列：period_key / event_kind / followup_seq / overdue_days。"""
    with sqlite3.connect(migrated_db) as conn:
        cols = _columns(conn, "notification")
    assert {"period_key", "event_kind", "followup_seq", "overdue_days"} <= cols
    assert "round_anchor" not in cols  # 早期命名不得残留


def test_next_due_index_present(migrated_db: Path):
    """扫描/清单主索引必须存在。"""
    with sqlite3.connect(migrated_db) as conn:
        names = {row[1] for row in conn.execute("PRAGMA index_list('consumable')").fetchall()}
    assert "idx_consumable_next_due" in names
    assert "idx_consumable_trigger_type" in names


def test_default_rules_present(migrated_db: Path):
    """三套默认规则（有通道时）：cycle=followup / expiry=once / stock=none。"""
    with sqlite3.connect(migrated_db) as conn:
        channel_count = conn.execute("SELECT COUNT(*) FROM channel").fetchone()[0]
        rows = conn.execute(
            "SELECT trigger_type, overdue_policy, advance_days, followup_interval_days, "
            "followup_max_days FROM reminder_rule"
        ).fetchall()
    if channel_count == 0:
        pytest.skip("v0.2 快照无通道，迁移不插入默认规则（设计如此）")
    by_type = {r[0]: r for r in rows}
    assert by_type["cycle"][1] == "followup" and by_type["cycle"][3] == 2
    assert by_type["cycle"][4] == 60
    assert by_type["expiry"][1] == "once"
    assert by_type["stock"][1] == "none"


# ---------------- 约束对齐（QA 第二轮阻塞缺陷回归） ----------------

def _migrated_session(db_path: Path):
    """打开"已迁移库"的独立会话（不复用测试库 engine）。"""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    engine = create_engine(f"sqlite:///{db_path.as_posix()}")
    return Session(engine)


def test_alembic_head_is_0003(migrated_db: Path):
    """迁移链已含 0003（约束对齐），head 必须是最新版本。"""
    with sqlite3.connect(migrated_db) as conn:
        version = conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
    assert version == "0003v03nullable"


def test_current_stock_nullable_after_migration(migrated_db: Path):
    """v0.2 的 quantity 是 NOT NULL，改名成 current_stock 后必须放宽为可空。

    历史缺陷：0002 的 batch 改名继承了 NOT NULL，导致迁移库上
    新增周期型/保质期型物品报 `NOT NULL constraint failed: consumable.current_stock`。
    """
    with sqlite3.connect(migrated_db) as conn:
        info = {row[1]: row[3] for row in conn.execute("PRAGMA table_info(consumable)")}
    assert info["current_stock"] == 0, "current_stock 仍为 NOT NULL（会导致 4001）"


def test_create_cycle_and_expiry_item_on_migrated_db(migrated_db: Path):
    """迁移库上真建物品：周期型/保质期型 current_stock 为 NULL 必须能插入（阻塞缺陷回归）。"""
    from datetime import date, timedelta

    from app.services import item_service

    session = _migrated_session(migrated_db)
    try:
        cycle = item_service.create_item(
            session,
            {
                "name": "净水器滤芯",
                "category": "净水",
                "trigger_type": "cycle",
                "cycle_months": 6,
                "last_replaced_date": date(2026, 5, 17),
                "unit": "个",
            },
            "tester",
        )
        assert cycle.id is not None
        assert cycle.current_stock is None
        assert cycle.next_due_date == date(2026, 11, 17)

        expiry = item_service.create_item(
            session,
            {
                "name": "食用油",
                "category": "厨房",
                "trigger_type": "expiry",
                "expiry_date": date(2027, 6, 1),
                "unit": "瓶",
            },
            "tester",
        )
        assert expiry.current_stock is None

        stock = item_service.create_item(
            session,
            {
                "name": "洗衣液",
                "category": "清洁",
                "trigger_type": "stock",
                "current_stock": 0.5,
                "low_stock_threshold": 1,
                "unit": "瓶",
            },
            "tester",
        )
        assert float(stock.current_stock) == 0.5

        # 编辑：cycle -> stock 再回 cycle，不得因 current_stock 置空而炸
        item_service.update_item(
            session,
            stock.id,
            {
                "name": "洗衣液",
                "category": "清洁",
                "trigger_type": "cycle",
                "cycle_days": 30,
                "last_replaced_date": date(2026, 5, 17),
                "unit": "瓶",
            },
        )
        session.expire_all()
        assert item_service.get_item(session, stock.id).current_stock is None

        # 编辑周期型到期日（改期）也不炸
        updated, _note = item_service.update_item(
            session,
            cycle.id,
            {
                "name": "净水器滤芯",
                "category": "净水",
                "trigger_type": "cycle",
                "cycle_months": 6,
                "last_replaced_date": date(2026, 6, 1),
                "next_due_date": None,
                "unit": "个",
            },
        )
        assert updated.next_due_date == date(2026, 12, 1)
    finally:
        session.close()


def test_deprecated_rule_columns_nullable(migrated_db: Path):
    """repeat_policy / expire_silence_days 已 deprecated，迁移库上也必须可空。"""
    with sqlite3.connect(migrated_db) as conn:
        info = {row[1]: row[3] for row in conn.execute("PRAGMA table_info(reminder_rule)")}
    assert info["repeat_policy"] == 0
    assert info["expire_silence_days"] == 0


def test_excel_import_three_types_on_migrated_db(migrated_db: Path):
    """迁移库上 Excel 导入三类型必须整批成功（cycle/expiry 行不得撞 NOT NULL）。"""
    import io

    from openpyxl import Workbook

    from app.services import excel_service

    wb = Workbook()
    ws = wb.active
    ws.title = "物品导入"
    ws.append(["物品名称*", "分类", "提醒类型*", "上次更换日期", "周期月数", "周期天数",
               "到期日", "当前数量", "提醒阈值", "单位", "备注"])
    ws.append(["滤芯B", "净水", "周期型", "2026-01-01", 6, "", "", "", "", "个", ""])
    ws.append(["大米", "厨房", "保质期型", "", "", "", "2027-06-01", "", "", "袋", ""])
    ws.append(["纸巾", "清洁", "库存型", "", "", "", "", 2, 5, "包", ""])
    buf = io.BytesIO()
    wb.save(buf)

    session = _migrated_session(migrated_db)
    try:
        result = excel_service.import_upload(buf.getvalue(), "tester", session=session)
        assert result.success == 3, result.failures
        assert result.failures == []
        from app.models.consumable import Consumable

        rows = {row.name: row for row in session.query(Consumable).all()}
        assert rows["滤芯B"].current_stock is None and rows["滤芯B"].next_due_date is not None
        assert rows["大米"].current_stock is None
        assert float(rows["纸巾"].current_stock) == 2.0
    finally:
        session.close()


def test_schema_drift_zero_on_migrated_db(migrated_db: Path):
    """迁移库与模型 metadata 逐列对比必须零漂移（脚本 scripts/check_schema_drift.py 同口径）。"""
    from app.models import Base

    problems: list[str] = []
    with sqlite3.connect(migrated_db) as conn:
        for table in sorted(Base.metadata.tables):
            if table in ("alembic_version", "consumable_v02_bak"):
                continue
            rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
            assert rows, f"迁移库缺表 {table}"
            db_cols = {row[1]: row for row in rows}
            meta = Base.metadata.tables[table]
            for name, col in meta.columns.items():
                if name not in db_cols:
                    problems.append(f"{table}.{name} 缺列")
                    continue
                if (not bool(db_cols[name][3])) != bool(col.nullable):
                    problems.append(f"{table}.{name} nullable 漂移")
            for name in db_cols:
                if name not in meta.columns:
                    problems.append(f"{table}.{name} 多余列")
    assert problems == [], f"schema 漂移：{problems}"
