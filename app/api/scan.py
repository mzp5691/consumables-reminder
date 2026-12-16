"""扫描 API：手动触发 + 水位报表（admin）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.database import get_db
from app.engine.engine import run_rule
from app.models.reminder_rule import ReminderRule
from app.models.scan_run import ScanRun
from app.models.user import User
from app.utils.responses import ok
from app.utils.timeutil import format_datetime

router = APIRouter(prefix="/api/scan", tags=["scan"])


@router.post("/run")
def run_scan(payload: dict, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    """手动触发扫描：rule_id 为空则跑全部 enabled 规则（幂等，重跑 0 重复）。"""
    rule_id = payload.get("rule_id")
    summaries = []
    if rule_id:
        summaries.append(run_rule(int(rule_id), "manual"))
    else:
        rule_ids = [
            r.id for r in db.query(ReminderRule).filter(ReminderRule.enabled.is_(True)).all()
        ]
        for rid in rule_ids:
            summaries.append(run_rule(rid, "manual"))
    return ok([s.__dict__ for s in summaries], "扫描完成")


@router.get("/runs")
def list_runs(admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    rows = db.query(ScanRun).order_by(ScanRun.id.desc()).limit(200).all()
    rule_names = {r.id: r.name for r in db.query(ReminderRule).all()}
    return ok([
        {
            "id": r.id,
            "rule_id": r.rule_id,
            "rule_name": rule_names.get(r.rule_id, str(r.rule_id)),
            "scan_date": r.scan_date.strftime("%Y-%m-%d"),
            "trigger_level": r.trigger_level,
            "trigger_source": r.trigger_source,
            "candidates": r.candidates,
            "hit": r.hit,
            "sent": r.sent,
            "failed": r.failed,
            "status": r.status,
            "error_detail": r.error_detail,
            "started_at": format_datetime(r.started_at),
            "finished_at": format_datetime(r.finished_at) if r.finished_at else None,
        }
        for r in rows
    ])
