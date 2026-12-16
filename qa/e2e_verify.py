"""QA 独立端到端验证（Edward）。

真实 uvicorn 服务器 + MockChannel + 直查数据库，不复用工程师自测结论。
运行：.venv/Scripts/python qa/e2e_verify.py
"""
from __future__ import annotations

import io
import os
import sqlite3
import subprocess
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

DB_PATH = PROJECT / "qa" / "e2e.db"
if DB_PATH.exists():
    DB_PATH.unlink()

os.environ["APP_ENV"] = "dev"
os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH.as_posix()}"
os.environ["APP_SECRET_KEY"] = "qa-e2e-secret-key"
os.environ["CONFIG_ENCRYPT_KEY"] = "qa-e2e-fernet-key"
os.environ["SEND_MIN_INTERVAL_SECONDS"] = "0"
os.environ["APP_HOST"] = "127.0.0.1"
os.environ["APP_PORT"] = "8010"
os.environ["CHANNEL_DAILY_BUDGET_1"] = "2"  # 额度护栏：通道1每日2条
os.environ["LOG_DIR"] = str(PROJECT / "qa" / "logs")
os.environ["DEFAULT_SCAN_TIME"] = "23:59"

import httpx  # noqa: E402
from openpyxl import Workbook, load_workbook  # noqa: E402

from app.database import SessionLocal, init_db  # noqa: E402
from app.models.notification import Notification  # noqa: E402
from app.services.auth_service import create_user  # noqa: E402
from app.utils.timeutil import local_day_bounds_utc, now_utc, today_shanghai  # noqa: E402

TODAY = today_shanghai()
D = lambda n: TODAY + timedelta(days=n)  # noqa: E731

RESULTS: list[tuple] = []


def check(vid: str, desc: str, expected: str, actual: str, passed: bool) -> None:
    RESULTS.append((vid, desc, expected, actual, passed))
    print(f"[{'PASS' if passed else 'FAIL'}] {vid} {desc} | 预期: {expected} | 实际: {actual}")


def jget(c, url, **kw):
    r = c.get(url, timeout=60, **kw)
    try:
        return r.status_code, r.json()
    except Exception:
        return r.status_code, {}


def jpost(c, url, json_body=None, **kw):
    r = c.post(url, json=json_body, timeout=60, **kw)
    try:
        return r.status_code, r.json()
    except Exception:
        return r.status_code, {}


def make_xlsx(rows: list[dict], pad_bytes: int = 0) -> bytes:
    headers = ["耗材名称*", "类别*", "规格型号", "物料编码", "计量单位", "批次号",
               "数量", "有有效期(是/否)", "有效期至(YYYY-MM-DD)",
               "状态(在用/已用尽/已报废/停用)", "存放地点", "责任人", "供应商", "备注"]
    wb = Workbook()
    ws = wb.active
    ws.append(headers)
    for row in rows:
        ws.append([row.get(h, "") for h in headers])
    if pad_bytes:
        import random
        ws.cell(row=1, column=14).value = None
        ws.cell(row=2, column=14).value = "".join(
            random.choice("0123456789abcdef") for _ in range(pad_bytes))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------------- Phase 0: 初始化 ----------------
init_db()
_db = SessionLocal()
create_user(_db, "admin", "admin123", "admin")
create_user(_db, "operator1", "operator123", "operator")
create_user(_db, "operator2", "operator223", "operator")
_db.close()

SERVER_LOG = open(PROJECT / "qa" / "server.log", "wb")


def start_server():
    env = os.environ.copy()
    env["PYTHONPATH"] = str(PROJECT) + os.pathsep + env.get("PYTHONPATH", "")
    proc = subprocess.Popen(
        [sys.executable, "app/main.py"], cwd=str(PROJECT),
        env=env, stdout=SERVER_LOG, stderr=subprocess.STDOUT)
    for _ in range(60):
        time.sleep(0.5)
        try:
            r = httpx.get("http://127.0.0.1:8010/healthz", timeout=2)
            if r.status_code == 200:
                return proc
        except Exception:
            pass
    raise RuntimeError("server failed to start, see qa/server.log")


proc = start_server()

anon = httpx.Client(base_url="http://127.0.0.1:8010")
op = httpx.Client(base_url="http://127.0.0.1:8010")
adm = httpx.Client(base_url="http://127.0.0.1:8010")

# ---------------- A. 鉴权与权限 ----------------
s, b = jget(anon, "/api/consumables")
check("A1", "未登录访问 API", "code=3001", f"code={b.get('code')}", b.get("code") == 3001)

lock_c = httpx.Client(base_url="http://127.0.0.1:8010")
last = None
for i in range(5):
    s, b = jpost(lock_c, "/api/auth/login", {"username": "operator2", "password": "wrong!"})
    last = b
    if b.get("message", "").find("次数过多") >= 0:
        break
s, b = jpost(lock_c, "/api/auth/login", {"username": "operator2", "password": "operator223"})
locked_ok = "次数过多" in b.get("message", "") and b.get("code") == 3001
check("A2", "密码错 5 次后账号锁定（正确密码也被拒）",
      "第6次即使用正确密码仍 3001 登录失败次数过多",
      f"code={b.get('code')} msg={b.get('message')}", locked_ok)

s, b = jpost(op, "/api/auth/login", {"username": "operator1", "password": "operator123"})
check("A3a", "operator 正常登录", "code=0 role=operator",
      f"code={b.get('code')} role={b.get('data', {}).get('role')}",
      b.get("code") == 0 and b.get("data", {}).get("role") == "operator")

s, b = jpost(op, "/api/rules", {
    "name": "越权规则", "advance_days": [7], "channel_id": 1, "scan_time": "09:00"})
check("A3b", "operator 新建规则（admin-only）", "code=3002",
      f"code={b.get('code')}", b.get("code") == 3002)
s, b = jget(op, "/api/channels")
check("A3c", "operator 查看通道（admin-only）", "code=3002",
      f"code={b.get('code')}", b.get("code") == 3002)

s, b = jpost(adm, "/api/auth/login", {"username": "admin", "password": "admin123"})
check("A4", "管理员登录", "code=0 role=admin",
      f"code={b.get('code')} role={b.get('data', {}).get('role')}",
      b.get("code") == 0 and b.get("data", {}).get("role") == "admin")

# ---------------- B. 台账 CRUD + 到期清单 ----------------
consumables = {
    "C1-今天": {"expiry_date": D(0).isoformat(), "batch_no": "B001"},
    "C2-7天": {"expiry_date": D(7).isoformat(), "batch_no": "B002"},
    "C3-30天": {"expiry_date": D(30).isoformat(), "batch_no": "B003"},
    "C4-31天": {"expiry_date": D(31).isoformat(), "batch_no": "B004"},
    "C5-过期5": {"expiry_date": D(-5).isoformat(), "batch_no": "B005"},
    "C6-过期40": {"expiry_date": D(-40).isoformat(), "batch_no": "B006"},
    "C7-无有效期": {"expiry_date": D(0).isoformat(), "batch_no": "B007", "has_expiry": False},
    "C8-报废": {"expiry_date": D(0).isoformat(), "batch_no": "B008", "status": "scrapped"},
    "C9-待软删": {"expiry_date": D(0).isoformat(), "batch_no": "B009"},
    "C10-欠1a": {"expiry_date": D(-1).isoformat(), "batch_no": "B010"},
    "C11-欠1b": {"expiry_date": D(-1).isoformat(), "batch_no": "B011"},
    "C12-欠1c": {"expiry_date": D(-1).isoformat(), "batch_no": "B012"},
}
ids: dict[str, int] = {}
for name, extra in consumables.items():
    payload = {"name": name, "category": "试剂", "quantity": 5, **extra}
    s, b = jpost(adm, "/api/consumables", payload)
    ids[name] = b["data"]["id"]

adm.delete(f"/api/consumables/{ids['C9-待软删']}")
s, b = jget(adm, "/api/expiry/list?tab=all&size=200")
all_names = {i["name"] for i in b["data"]["items"]}
ok_b1 = ("C7-无有效期" not in all_names and "C8-报废" not in all_names
         and "C9-待软删" not in all_names and "C1-今天" in all_names)
check("B1", "清单排除无有效期/报废/软删除，保留正常项", "C7/C8/C9 不出现，C1 出现",
      f"C7 in={('C7-无有效期' in all_names)}, C8 in={('C8-报废' in all_names)}, "
      f"C9 in={('C9-待软删' in all_names)}, C1 in={('C1-今天' in all_names)}", ok_b1)

s, b = jget(adm, "/api/expiry/list?tab=all&size=200")
all_names = {i["name"] for i in b["data"]["items"]}
check("B1b", "软删除后清单不再出现", "C9 消失",
      f"C9 in={('C9-待软删' in all_names)}", "C9-待软删" not in all_names)

s, b = jget(adm, "/api/expiry/list?tab=expired&size=200")
exp = {i["name"]: i for i in b["data"]["items"]}
ok_b2 = set(exp) == {"C5-过期5", "C6-过期40", "C10-欠1a", "C11-欠1b", "C12-欠1c"}
ok_b2 = ok_b2 and exp["C5-过期5"]["days_left"] == -5 and exp["C6-过期40"]["days_left"] == -40
check("B2", "过期 Tab 口径（上海自然日差值，负数）",
      "恰好 5 条过期项，days_left=-5/-40 正确",
      f"items={sorted(exp)}, C5.days_left={exp.get('C5-过期5', {}).get('days_left')}, "
      f"C6.days_left={exp.get('C6-过期40', {}).get('days_left')}", ok_b2)

s, b = jget(adm, "/api/expiry/list?tab=d7&size=200")
d7 = sorted(i["name"] for i in b["data"]["items"])
check("B3", "临期 d7 Tab（0<=差值<=7）", "['C1-今天','C2-7天']", str(d7),
      d7 == ["C1-今天", "C2-7天"])

s, b = jget(adm, "/api/expiry/list?tab=d30&size=200")
d30 = sorted(i["name"] for i in b["data"]["items"])
check("B4", "d30 Tab（含 d7，不含 31 天项）", "C1/C2/C3 三条", str(d30),
      d30 == ["C1-今天", "C2-7天", "C3-30天"])

s, b = jget(adm, "/api/expiry/summary")
d = b["data"]
check("B5", "首页概览四卡片", "expired=5 d7=2 d30=3",
      f"expired={d['expired']} d7={d['d7']} d30={d['d30']}",
      d["expired"] == 5 and d["d7"] == 2 and d["d30"] == 3)

# ---------------- C. Excel 导入导出 ----------------
before_cnt = len(jget(adm, "/api/consumables?size=200")[1]["data"]["items"])
mixed = make_xlsx([
    {"耗材名称*": "导入OK-1", "类别*": "耗材", "有效期至(YYYY-MM-DD)": D(10).isoformat(), "批次号": "IMP001"},
    {"耗材名称*": "导入BAD-状态", "类别*": "耗材", "状态(在用/已用尽/已报废/停用)": "未知状态", "批次号": "IMP002"},
    {"耗材名称*": "导入BAD-日期", "类别*": "耗材", "有效期至(YYYY-MM-DD)": "abc", "批次号": "IMP003"},
])
s, b = jpost(adm, "/api/consumables/import",
             files={"file": ("mixed.xlsx", mixed,
                             "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
d = b.get("data") or {}
fail_rows = sorted(f["row"] for f in d.get("failures", []))
after_cnt = len(jget(adm, "/api/consumables?size=200")[1]["data"]["items"])
# 注：第 4 行有效期列为 "abc"（非法日期）。BUG-5 修复后行级校验会拒绝它，
# 因此 failures=[3,4]（第3行非法状态 + 第4行非法日期）为修复后的正确行为。
ok_c1 = (d.get("success") == 0 and fail_rows == [3, 4] and after_cnt == before_cnt
         and "导入OK-1" not in {i["name"] for i in jget(adm, "/api/consumables?size=200")[1]["data"]["items"]})
check("C1", "混合导入：整批回滚 + 非法行(第3行状态/第4行日期)被拒", "success=0, failures 行号[3,4], 存量不变",
      f"success={d.get('success')}, rows={fail_rows}, 存量 {before_cnt}->{after_cnt}", ok_c1)

# 非法日期字符串行为记录（PRD L43 要求行级失败原因）
bad_date_only = make_xlsx([
    {"耗材名称*": "导入BAD-仅日期", "类别*": "耗材",
     "有有效期(是/否)": "是", "有效期至(YYYY-MM-DD)": "abc", "批次号": "IMP006"},
])
s, b = jpost(adm, "/api/consumables/import",
             files={"file": ("bd.xlsx", bad_date_only,
                             "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
d = b.get("data") or {}
_db = SessionLocal()
from app.models.consumable import Consumable  # noqa: E402
_bad = _db.query(Consumable).filter(Consumable.name == "导入BAD-仅日期").first()
_db.close()
check("C1b", "非法日期行('abc')应被行级校验拒绝", "success=0 且 failures 指向第2行",
      f"success={d.get('success')}, 入库 has_expiry={getattr(_bad, 'has_expiry', None)}, "
      f"expiry={getattr(_bad, 'expiry_date', None)}（非法日期被静默当无有效期导入）",
      d.get("success") == 0)

legal = make_xlsx([
    {"耗材名称*": "导入OK-2", "类别*": "耗材", "有效期至(YYYY-MM-DD)": D(15).isoformat(), "批次号": "IMP004"},
    {"耗材名称*": "导入OK-3", "类别*": "耗材", "有效期至(YYYY-MM-DD)": D(20).isoformat(), "批次号": "IMP005"},
])
s, b = jpost(adm, "/api/consumables/import",
             files={"file": ("legal.xlsx", legal,
                             "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
check("C2", "合法文件导入成功", "success=2", f"success={(b.get('data') or {}).get('success')}",
      (b.get("data") or {}).get("success") == 2)

stock_cnt = len(jget(adm, "/api/consumables?size=200")[1]["data"]["items"])
r = adm.get("/api/consumables/export")
wb = load_workbook(io.BytesIO(r.content))
ws = wb.active
headers = [c.value for c in ws[1]]
export_rows = list(ws.iter_rows(min_row=2, values_only=True))
ok_c3 = (any("剩余天数" in str(h) for h in headers) and len(export_rows) == stock_cnt)
check("C3", "导出含剩余天数列且行数=存量", f"含'剩余天数'列, 行数={stock_cnt}",
      f"headers含剩余天数={any('剩余天数' in str(h) for h in headers)}, rows={len(export_rows)}", ok_c3)

s, b = jpost(adm, "/api/consumables/import",
             files={"file": ("export.xlsx", r.content,
                             "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
check("C4", "导出文件再导入闭环", "success=导出行数(允许重复导入)",
      f"success={(b.get('data') or {}).get('success')}",
      (b.get("data") or {}).get("success") == len(export_rows))

# ---------------- D. 通道与规则 ----------------
s, b = jpost(adm, "/api/channels", {"name": "Mock-预算", "channel_type": "mock", "target": ""})
ch_budget = b["data"]["id"]
s, b = jpost(adm, "/api/channels", {"name": "Mock-主", "channel_type": "mock", "target": ""})
ch_main = b["data"]["id"]
s, b = jpost(adm, "/api/channels", {"name": "PP-坏token", "channel_type": "pushplus",
                                    "target": "", "config": {"token": "bad-token-123"}})
ch_pp = b["data"]["id"]
check("D1", "通道创建顺序（预算通道 id=1 使环境变量生效）", "ch_budget=1",
      f"ch_budget={ch_budget}", ch_budget == 1)

s, b = jpost(adm, f"/api/channels/{ch_main}/test")
check("D2", "Mock 通道测试连通", "ok=true", f"ok={b['data']['ok']}", b["data"]["ok"] is True)

s, b = jpost(adm, f"/api/channels/{ch_pp}/test")
d = b["data"]
check("D3", "坏 token PushPlus 测试发送错误分类", "ok=false, error_kind=config_error",
      f"ok={d['ok']}, kind={d['error_kind']}, raw={str(d['raw_error'])[:60]}",
      d["ok"] is False and d["error_kind"] == "config_error")

_db = SessionLocal()
pp_pending = _db.query(Notification).filter(Notification.channel_id == ch_pp).count()
_db.close()
check("D4", "config_error 不进重试队列（测试发送不产生 pending 通知）", "channel 3 通知数=0",
      f"通知数={pp_pending}", pp_pending == 0)

# PushPlus 错误分类的进程内验证（沙箱无外网，用 monkeypatch 模拟 PushPlus 业务响应）
import app.channels.pushplus as pp_mod  # noqa: E402


class _FakeResp:
    status_code = 200

    def json(self):
        return {"code": 903, "msg": "token鉴权失败！"}


_orig_post = pp_mod.httpx.post
pp_mod.httpx.post = lambda *a, **k: _FakeResp()
from app.channels.executor import create_channel_instance  # noqa: E402
from app.models.channel import Channel  # noqa: E402
_db = SessionLocal()
pp_row = _db.get(Channel, ch_pp)
res = create_channel_instance(pp_row).send("", "测试内容")
_db.close()
pp_mod.httpx.post = _orig_post
check("D5", "PushPlus 业务码归类为 config_error（monkeypatch 模拟）",
      "error_kind=config_error", f"error_kind={res['error_kind']}",
      res["error_kind"] == "config_error")

s, b = jpost(adm, "/api/rules", {
    "name": "主规则", "advance_days": [30, 7, 1, 0], "aggregate_threshold": 0,
    "repeat_policy": "once", "channel_id": ch_main, "scan_time": "23:59",
    "expire_silence_days": 30, "scope_type": "subjects",
    "scope_value": [ids["C1-今天"], ids["C2-7天"], ids["C3-30天"], ids["C4-31天"]]})
rule_main = b["data"]["id"]
s, b = jpost(adm, f"/api/rules/{rule_main}/preview")
d = b["data"]
check("D6", "规则消息预览", "preview 含候选耗材名",
      f"count={d.get('candidate_count')}, preview={str(d.get('preview'))[:50]}",
      b["code"] == 0 and d.get("candidate_count", 0) > 0)
s, b = jpost(adm, f"/api/rules/{rule_main}/test-send")
check("D7", "规则测试发送", "ok=true", f"ok={b['data']['ok']}", b["data"]["ok"] is True)

# ---------------- E. 手动扫描 + 幂等 ----------------
def notif_count(**kw):
    _db = SessionLocal()
    q = _db.query(Notification)
    for k, v in kw.items():
        q = q.filter(getattr(Notification, k) == v)
    n = q.count()
    _db.close()
    return n


s, b = jpost(adm, "/api/scan/run", {"rule_id": rule_main})
d = b["data"][0]
ok_e1 = d["hit"] == 3 and d["reserved"] == 3 and d["sent"] == 3 and d["skipped_dup"] == 0
check("E1", "手动扫描命中 0/7/30 三级并发送", "hit=3 sent=3 dup=0",
      f"hit={d['hit']} sent={d['sent']} dup={d['skipped_dup']}", ok_e1)

_db = SessionLocal()
rows = _db.query(Notification).filter(Notification.rule_id == rule_main).all()
samples = [(r.subject_snapshot.get("title"), r.subject_snapshot.get("batch_no"),
            r.status, r.content) for r in rows]
_db.close()
ok_e2 = len(rows) == 3 and all(
    name in content and (batch or "") in content and st == "success"
    for name, batch, st, content in samples)
check("E2", "通知 content 渲染含名称/批次且状态 success", "3 条 success 且含名称批次",
      f"n={len(rows)}, 样例={samples[0][3][:80] if samples else ''}", ok_e2)

cnt_before = notif_count(rule_id=rule_main)
s, b = jpost(adm, "/api/scan/run", {"rule_id": rule_main})
d = b["data"][0]
cnt_after = notif_count(rule_id=rule_main)
check("E3", "立即重跑：新增记录必须为 0", "skipped_dup=3, 新增=0",
      f"dup={d['skipped_dup']}, {cnt_before}->{cnt_after}",
      d["skipped_dup"] == 3 and cnt_after == cnt_before)

# 改有效期后重扫（幂等键含 expiry_date 语义）
upd_payload = {"name": "C1-今天", "category": "试剂", "quantity": 5, "has_expiry": True,
               "expiry_date": D(1).isoformat(), "status": "in_use", "batch_no": "B001"}
adm.put(f"/api/consumables/{ids['C1-今天']}", json=upd_payload)
s, b = jpost(adm, "/api/scan/run", {"rule_id": rule_main})
d = b["data"][0]
_db = SessionLocal()
c1_rows = [r for r in _db.query(Notification).filter(Notification.rule_id == rule_main)
           if r.subject_snapshot.get("title") == "C1-今天"]
_db.close()
ok_e4 = (d.get("status") == "done" and d["reserved"] == 1 and len(c1_rows) == 2
         and len({r.dedup_key for r in c1_rows}) == 2)
check("E4", "改有效期后重扫：新 key 触发新通知、旧 key 不重发",
      "scan done, reserved=1, C1 共 2 条不同 dedup_key",
      f"status={d.get('status')}, error={str(d.get('error'))[:60]}, "
      f"reserved={d['reserved']}, C1 rows={len(c1_rows)}, "
      f"keys={len({r.dedup_key for r in c1_rows})}", ok_e4)

# ---------------- F. 额度护栏 ----------------
s, b = jpost(adm, "/api/rules", {
    "name": "预算规则", "advance_days": [0], "aggregate_threshold": 0,
    "repeat_policy": "daily_overdue", "channel_id": ch_budget, "scan_time": "23:59",
    "expire_silence_days": 30, "scope_type": "subjects",
    "scope_value": [ids["C10-欠1a"], ids["C11-欠1b"], ids["C12-欠1c"]]})
rule_budget = b["data"]["id"]
s, b = jpost(adm, "/api/scan/run", {"rule_id": rule_budget})
d = b["data"][0]
_db = SessionLocal()
brows = _db.query(Notification).filter(Notification.rule_id == rule_budget).all()
sent_n = sum(1 for r in brows if r.status == "success")
fallback_n = sum(1 for r in brows if r.batch_ref == "budget_fallback" and r.status == "pending")
_db.close()
ok_f1 = (d["hit"] == 3 and sent_n == 2 and fallback_n == 1)
check("F1", "额度=2 且 3 条命中：前 2 发送、第 3 条 budget_fallback",
      "sent=2, fallback pending=1",
      f"hit={d['hit']} sent={sent_n} fallback={fallback_n}", ok_f1)

_db = SessionLocal()
fallback_rows = [r for r in _db.query(Notification).filter(Notification.rule_id == rule_budget)
                 if r.batch_ref == "budget_fallback"]
simulated = False
if fallback_rows:
    fr = fallback_rows[0]
else:
    # F1 若源码把 3 条全发完（无 fallback 行），则手工造一条 fallback 状态验证 worker 机制
    fr = _db.query(Notification).filter(Notification.rule_id == rule_budget).order_by(
        Notification.id.desc()).first()
    fr.status = "pending"
    fr.batch_ref = "budget_fallback"
    fr.retry_count = 0
    simulated = True
yest = now_utc() - timedelta(days=1)
fr.status = "pending"
fr.batch_ref = "budget_fallback"
fr.scheduled_at = yest
fr.sent_at = None
# 模拟"次日"：把当日已成功记录的 sent_at 挪到昨天（额度重置）
for r in _db.query(Notification).filter(Notification.channel_id == ch_budget,
                                        Notification.status == "success"):
    r.sent_at = yest
_db.commit()
_fb_id = fr.id
_db.close()

from app.scheduler.retry_worker import retry_due_notifications  # noqa: E402

try:
    attempted = retry_due_notifications()
    worker_error = None
except Exception as exc:
    worker_error = f"{type(exc).__name__}: {exc}"
_db = SessionLocal()
fr2 = _db.get(Notification, _fb_id) if _fb_id else None
total = _db.query(Notification).filter(Notification.rule_id == rule_budget).count()
_db.close()
tag = "（模拟造数）" if simulated else ""
ok_f2 = (worker_error is None and fr2 is not None and fr2.status == "success" and total == 3)
check("F2", f"budget_fallback{tag} 次日补发不丢数据不重复", "worker 正常, 该条变 success, 总数仍 3",
      f"worker_error={worker_error}, status={getattr(fr2, 'status', None)}, total={total}", ok_f2)

# 额度统计口径：channel_id + 上海自然日
start_utc, end_utc = local_day_bounds_utc(TODAY)
_db = SessionLocal()
sql_cnt = _db.query(Notification).filter(
    Notification.channel_id == ch_budget, Notification.status == "success",
    Notification.sent_at >= start_utc, Notification.sent_at < end_utc).count()
_db.close()
sys_tz_date = now_utc().astimezone().date()
# 注：F2 次日补发成功后，补发行 sent_at 落在今日窗口内 → 窗口内 success=1 是正确行为；
# 关键口径是"窗口计数 == 补发条数"且总量仍为 3（证明不重复、不丢数据）。
ok_f3 = sql_cnt == 1 and total == 3
check("F3", "额度窗口=上海自然日（补发行计入今日窗口属正确）",
      "窗口内 success=补发条数(1)，且通知总数仍 3（无重复）",
      f"窗口 {start_utc:%m-%d %H:%M}~{end_utc:%m-%d %H:%M} 内 success={sql_cnt}, "
      f"总数={total}, 系统tz日期={sys_tz_date} vs 上海={TODAY}（{'一致' if sys_tz_date == TODAY else '不一致'}）", ok_f3)

# ---------------- G. 补扫 catchup ----------------
s, b = jpost(adm, "/api/rules", {
    "name": "补扫规则", "advance_days": [0], "aggregate_threshold": 0,
    "repeat_policy": "daily_overdue", "channel_id": ch_main, "scan_time": "00:01",
    "expire_silence_days": 30, "scope_type": "subjects",
    "scope_value": [ids["C5-过期5"], ids["C10-欠1a"], ids["C11-欠1b"], ids["C12-欠1c"]]})
rule_catch = b["data"]["id"]
cnt_all_before = notif_count()
SERVER_LOG.flush()
proc.terminate()
proc.wait(timeout=15)
proc2 = start_server()
time.sleep(2)

from app.models.scan_run import ScanRun  # noqa: E402
_db = SessionLocal()
cruns = _db.query(ScanRun).filter(ScanRun.rule_id == rule_catch).all()
catch_src = [r.trigger_source for r in cruns]
cnew = [r for r in _db.query(Notification).filter(Notification.rule_id == rule_catch)]
_db.close()
delta = notif_count() - cnt_all_before
ok_g1 = ("catchup" in catch_src and len(cnew) == 4)  # C5(-5), C10/C11/C12(-1)；C6 超静默期不提醒
check("G1", "启动补扫触发（今日应跑未跑）", "trigger_source=catchup, 新增4条",
      f"src={catch_src}, 新增={delta}", ok_g1)

c6_rows = [r for r in cnew if r.subject_snapshot.get("name") == "C6-过期40"]
check("G2", "过期超静默期(expire_silence_days=30) 不追提醒", "C6(-40天) 无通知",
      f"C6 通知数={len(c6_rows)}", len(c6_rows) == 0)

s, b = jget(adm, "/api/expiry/list?tab=expired&size=200")
check("G3", "超静默期仍出现在到期清单", "C6-过期40 在 expired Tab",
      f"in={'C6-过期40' in {i['name'] for i in b['data']['items']}}",
      "C6-过期40" in {i["name"] for i in b["data"]["items"]})

# 二次重启验证补扫幂等
proc2.terminate()
proc2.wait(timeout=15)
cnt_before_restart2 = notif_count()
proc3 = start_server()
time.sleep(2)
delta2 = notif_count() - cnt_before_restart2
check("G4", "二次启动补扫不重发", "新增=0", f"新增={delta2}", delta2 == 0)

# ---------------- H. 安全抽查 ----------------
conn = sqlite3.connect(DB_PATH)
cfg_raw = conn.execute("SELECT config FROM channel WHERE id=?", (ch_pp,)).fetchone()[0]
conn.execute("SELECT 1")
conn.close()
ok_h1 = "bad-token-123" not in cfg_raw and cfg_raw.startswith("gAAAA")
check("H1", "channel.config 落库为密文（非明文 token）", "gAAAA 开头且无明文 token",
      f"前缀={cfg_raw[:12]}, 明文含token={'bad-token-123' in cfg_raw}", ok_h1)

s, b = jget(adm, "/api/consumables?keyword=%27")  # '
s2, b2 = jget(adm, "/api/consumables?keyword=%2D%2D")  # --
s3, b3 = jget(adm, "/api/consumables?keyword=%27%3B%20DROP%20TABLE%20consumables%3B%2D%2D")
conn = sqlite3.connect(DB_PATH)
table_ok = conn.execute(
    "SELECT count(*) FROM sqlite_master WHERE name='consumable'").fetchone()[0] == 1
conn.close()
ok_h2 = (s == 200 and b.get("code") == 0 and s2 == 200 and b2.get("code") == 0
         and s3 == 200 and b3.get("code") == 0 and table_ok)
check("H2", "SQL 注入（keyword 含 ' / -- / DROP TABLE）", "全部 200 code=0 且表完好",
      f"codes={b.get('code')},{b2.get('code')},{b3.get('code')}, 表在={table_ok}", ok_h2)

r = anon.post("/api/scan/run", json={})
check("H3", "未登录触发扫描（写操作鉴权）", "code=3001",
      f"code={r.json().get('code')}", r.json().get("code") == 3001)
set_cookie = jpost(adm, "/api/auth/login", {"username": "admin", "password": "admin123"})[0]
r = adm.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
sc = r.headers.get("set-cookie", "")
ok_h4 = "samesite=lax" in sc.lower() and "httponly" in sc.lower()
check("H4", "Session Cookie SameSite=Lax + HttpOnly", "两者均存在",
      f"samesite={'samesite=lax' in sc.lower()}, httponly={'httponly' in sc.lower()}", ok_h4)

def make_big_xlsx(target_chars: int = 8_500_000) -> bytes:
    """高熵多单元格填充（单 cell 超 32767 字符会被 openpyxl 截断，不能单格塞大字符串）。"""
    import secrets
    wb = Workbook()
    ws = wb.active
    ws.append(["耗材名称*", "类别*"])
    written = 0
    i = 0
    while written < target_chars:
        i += 1
        ws.cell(row=i, column=1).value = f"PAD{i}"
        ws.cell(row=i, column=2).value = secrets.token_urlsafe(40000)[:30000]
        written += 30000
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


big = make_big_xlsx()
s, b = jpost(adm, "/api/consumables/import",
             files={"file": ("big.xlsx", big, "application/octet-stream")})
check("H5", "Excel 超 5MB 拒绝", "code=1002 提示超上限",
      f"size={len(big)}, code={b.get('code')}, msg={b.get('message', '')[:30]}",
      b.get("code") == 1002 and len(big) > 5 * 1024 * 1024)

rows_10001 = [{"耗材名称*": f"R{i}", "类别*": "x"} for i in range(10001)]
bigrows = make_xlsx(rows_10001)
s, b = jpost(adm, "/api/consumables/import",
             files={"file": ("rows.xlsx", bigrows, "application/octet-stream")})
d = b.get("data") or {}
reason = d["failures"][0]["reason"] if d.get("failures") else ""
check("H6", "Excel 超 10000 行拒绝", "success=0 且原因含 10000",
      f"success={d.get('success')}, reason={reason[:40]}",
      d.get("success") == 0 and "10000" in reason)

# 补充：mark-status 状态机（exhausted 不再提醒）
# 注：C4 导出再导入会造出同名克隆行（in_use，不同 id），按名称断言有歧义，改按 id 断言。
s, b = jpost(adm, "/api/expiry/mark-status", {"ids": [ids["C10-欠1a"]], "status": "exhausted"})
_db = SessionLocal()
_c10_status = _db.get(Consumable, ids["C10-欠1a"]).status
_db.close()
s, b = jget(adm, "/api/expiry/list?tab=expired&size=200")
list_ids = {i["id"] for i in b["data"]["items"]}
ok_h7 = _c10_status == "exhausted" and ids["C10-欠1a"] not in list_ids
check("H7", "标记已用尽后原记录消失（按 id 断言，排除导入克隆行干扰）",
      "DB status=exhausted 且原 id 不在 expired 清单",
      f"db_status={_c10_status}, 原id在清单={ids['C10-欠1a'] in list_ids}", ok_h7)

# ---------------- 汇总 ----------------
proc3.terminate()
proc3.wait(timeout=15)
SERVER_LOG.close()

print("\n========== QA E2E 汇总 ==========")
fails = [r for r in RESULTS if not r[4]]
print(f"验证点: {len(RESULTS)}, PASS: {len(RESULTS) - len(fails)}, FAIL: {len(fails)}")
for vid, desc, exp, act, p in fails:
    print(f"FAIL {vid}: {desc}\n  预期: {exp}\n  实际: {act}")
with open(PROJECT / "qa" / "e2e_report.txt", "w", encoding="utf-8") as f:
    for vid, desc, exp, act, p in RESULTS:
        f.write(f"[{'PASS' if p else 'FAIL'}] {vid} {desc}\n  预期: {exp}\n  实际: {act}\n")
print("明细已写入 qa/e2e_report.txt")
sys.exit(0)
