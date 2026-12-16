"""v0.3「家用耗材周期提醒」独立端到端验证脚本（QA 自建，非工程师脚本）。

背景
----
仓库里的 `qa/e2e_verify.py` + `qa/e2e.db` 是 **v0.2 公司仓库语义** 的历史资产
（批次号 / 到期日 / 终身一次去重），v0.3 定位重构后已大面积失效，故保留作历史对照；
本脚本按 **v0.3 轮次语义** 重新实现：轮次去重、一键处理幂等、页面口径、迁移与反向渲染、回归与安全。

用法
----
    .venv/Scripts/python qa/e2e_v03.py            # 复制 data/app.db -> qa/e2e_v03.db 后全量验证
    .venv/Scripts/python qa/e2e_v03.py --keep     # 复用已有 qa/e2e_v03.db（不覆盖，用于复跑排查）

约束
----
- 只写 `qa/` 下的库与报告；**不碰 data/app.db**（其 -shm 被外部进程占用，直接打开会 database is locked）。
- 不改 app/ 源码与 tests/，只读校验。
- 每条断言输出「操作 -> 预期 -> 实际 -> PASS/FAIL」，FAIL 附归属（源码 Bug / 脚本 Bug）。
"""
from __future__ import annotations

import argparse
import calendar
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

QA_DIR = Path(__file__).resolve().parent
BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

DB_PATH = QA_DIR / "e2e_v03.db"
MIG_DB = QA_DIR / "e2e_migrate.db"
MIG_SRC = BASE / "data" / "app.db.bak_20261117_210501"
SRC_DB = BASE / "data" / "app.db"
PORT = 8020
BASE_URL = f"http://127.0.0.1:{PORT}"

ADMIN = ("admin", "admin123")
OPERATOR = ("operator1", "operator123")

try:  # Windows 控制台默认 GBK，中文断言输出需强制 UTF-8
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass


# ---------------------------------------------------------------- 输出/记录
class Report:
    """PASS/FAIL 收集器：按验证点编号输出 操作 -> 预期 -> 实际。"""

    def __init__(self) -> None:
        self.rows: list[dict] = []
        self.current_group = ""

    def group(self, name: str) -> None:
        self.current_group = name
        print(f"\n{'=' * 78}\n{name}\n{'=' * 78}")

    def add(self, pid: str, title: str, expected, actual, ok: bool,
            severity: str = "高", owner: str = "") -> bool:
        self.rows.append({
            "id": pid, "group": self.current_group, "title": title,
            "expected": expected, "actual": actual, "ok": bool(ok),
            "severity": severity if not ok else "", "owner": owner if not ok else "",
        })
        flag = "PASS" if ok else "FAIL"
        print(f"[{flag}] {pid} {title}")
        print(f"       预期: {expected}")
        print(f"       实际: {actual}")
        if not ok and owner:
            print(f"       归属: {owner}（严重度 {severity}）")
        return ok

    def eq(self, pid: str, title: str, expected, actual, severity: str = "高",
           owner: str = "待判定") -> bool:
        return self.add(pid, title, expected, actual, expected == actual, severity, owner)

    @property
    def failed(self) -> list[dict]:
        return [r for r in self.rows if not r["ok"]]

    def summary(self) -> str:
        total = len(self.rows)
        passed = total - len(self.failed)
        lines = [f"验证点合计 {total}，PASS {passed}，FAIL {len(self.failed)}"]
        if self.failed:
            lines.append("失败清单：")
            for r in self.failed:
                lines.append(f"  - {r['id']} {r['title']} | 预期 {r['expected']} / "
                             f"实际 {r['actual']} | {r['owner']} | 严重度 {r['severity']}")
        return "\n".join(lines)


REPORT = Report()


# ---------------------------------------------------------------- 查询工具
def q(sql: str, params: tuple | list = ()) -> list[tuple]:
    """独立只读查询：直接用 sqlite3，绕开 ORM，避免与源码同源。"""
    conn = sqlite3.connect(f"file:{DB_PATH.as_posix()}?mode=ro", uri=True, timeout=15)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def q1(sql: str, params: tuple | list = ()):
    rows = q(sql, params)
    return rows[0][0] if rows else None


def qmig(sql: str, params: tuple | list = ()) -> list[tuple]:
    conn = sqlite3.connect(MIG_DB.as_posix(), timeout=15)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def exp(m: int, d: date) -> str:
    """日期 + N 月（月末截断），与源码 add_months 口径一致的独立实现。"""
    mi = d.month - 1 + m
    y = d.year + mi // 12
    mo = mi % 12 + 1
    return date(y, mo, min(d.day, calendar.monthrange(y, mo)[1])).isoformat()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """302 不自动跟随，便于断言权限拦截。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        return None


class Client:
    """极简 HTTP 客户端（保留 cr_session Cookie）。"""

    def __init__(self) -> None:
        self.opener = urllib.request.build_opener(NoRedirect)
        self.cookie = ""

    def request(self, method: str, path: str, body=None, files=None, headers=None):
        url = BASE_URL + path
        hdrs = dict(headers or {})
        data = None
        if files is not None:
            name, filename, content, ctype = files
            boundary = "----qaBoundary" + str(int(time.time() * 1000))
            data = (
                f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; '
                f'filename="{filename}"\r\nContent-Type: {ctype}\r\n\r\n'
            ).encode() + content + f"\r\n--{boundary}--\r\n".encode()
            hdrs["Content-Type"] = f"multipart/form-data; boundary={boundary}"
        elif body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        if self.cookie:
            hdrs["Cookie"] = self.cookie
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        try:
            with self.opener.open(req, timeout=30) as resp:
                raw = resp.read()
                status = resp.status
                set_cookie = resp.headers.get_all("Set-Cookie") or []
                location = resp.headers.get("Location", "")
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            status = exc.code
            set_cookie = []
            location = exc.headers.get("Location", "") if exc.headers else ""
        for item in set_cookie:
            if item.startswith("cr_session="):
                self.cookie = item.split(";")[0]
        text = raw.decode("utf-8", "replace")
        try:
            payload = json.loads(text)
        except (ValueError, TypeError):
            payload = None
        return {"status": status, "text": text, "json": payload,
                "location": location, "raw": raw}

    def login(self, username: str, password: str) -> dict:
        return self.request("POST", "/api/auth/login",
                            {"username": username, "password": password})


def api_code(res: dict):
    return (res.get("json") or {}).get("code")


def api_data(res: dict):
    return (res.get("json") or {}).get("data")


# ---------------------------------------------------------------- 服务启动
def relax_current_stock() -> str:
    """（仅 QA 副本库）放宽 current_stock NOT NULL —— 等价于 R0-1 缺陷的修复动作。

    迁移把 v0.2 的 quantity（NOT NULL）改名为 current_stock 但保留了 NOT NULL，
    与 v0.3 模型 nullable=True 冲突（周期型/保质期型本就没有库存）。
    为了让其余验证点继续跑，在副本库上用 SQLite 重建表的方式放宽约束。
    """
    ddl = idx_sql = cols = None
    for attempt in range(5):
        conn = sqlite3.connect(DB_PATH.as_posix(), timeout=30)
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.execute("PRAGMA journal_mode=DELETE")
            ddl = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='consumable'"
            ).fetchone()[0]
            idx_sql = [r[0] for r in conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name='consumable'"
                " AND sql IS NOT NULL")]
            cols = [r[1] for r in conn.execute("PRAGMA table_info(consumable)")]
            if "current_stock NUMERIC(12, 2) NOT NULL" not in ddl:
                return "无需放宽（迁移库 current_stock 已可空，0003 已生效）"
            new_ddl = ddl.replace("current_stock NUMERIC(12, 2) NOT NULL",
                                  "current_stock NUMERIC(12, 2)")
            new_ddl = new_ddl.replace('CREATE TABLE "consumable"',
                                      "CREATE TABLE consumable__fix", 1)
            col_list = ",".join(cols)
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(new_ddl)
            conn.execute(f"INSERT INTO consumable__fix ({col_list}) "
                         f"SELECT {col_list} FROM consumable")
            conn.execute("DROP TABLE consumable")
            conn.execute("ALTER TABLE consumable__fix RENAME TO consumable")
            for sql in idx_sql:
                conn.execute(sql)
            conn.commit()
            return "current_stock NOT NULL 已放宽（副本库，等价修复 R0-1）"
        except sqlite3.OperationalError as exc:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            if attempt == 4:
                return f"放宽约束失败：{exc}"
            time.sleep(1.0)
        finally:
            try:
                conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.Error:
                pass
            conn.close()
    return "放宽约束失败"


def start_server() -> subprocess.Popen:
    env = dict(os.environ)
    env["APP_ENV"] = "test"           # 关掉调度器与启动补扫，保证确定性
    env["DATABASE_URL"] = f"sqlite:///{DB_PATH.as_posix()}"
    env["SEND_MIN_INTERVAL_SECONDS"] = "0"
    env["CHANNEL_DAILY_BUDGET"] = "100"
    env["LOG_DIR"] = str(QA_DIR / "logs")
    log = (QA_DIR / "logs" / "server_v03.log").open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [str(BASE / ".venv" / "Scripts" / "python.exe"), "-m", "uvicorn",
         "app.main:app", "--host", "127.0.0.1", "--port", str(PORT), "--log-level", "warning"],
        cwd=str(BASE), env=env, stdout=log, stderr=subprocess.STDOUT,
    )
    client = Client()
    for _ in range(80):
        try:
            if client.request("GET", "/healthz")["status"] == 200:
                return proc
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.4)
    proc.terminate()
    raise RuntimeError("uvicorn 启动超时（见 qa/logs/server_v03.log）")


# ---------------------------------------------------------------- HTML 解析
def rows_by_name(html: str) -> dict[str, tuple[str, str]]:
    """清单页：{物品名: (颜色, 标签文案)}。"""
    out: dict[str, tuple[str, str]] = {}
    for tr in re.findall(r"<tr>(.*?)</tr>", html, re.S):
        m = re.search(r'<td class="font-medium">([^<]*)</td>', tr)
        if not m:
            continue
        tag = re.search(r'<span class="tag tag-([a-z]+)">([^<]*)</span>', tr)
        if tag:
            out[m.group(1).strip()] = (tag.group(1), tag.group(2).strip())
    return out


def parse_home_cards(html: str) -> dict[str, dict]:
    """首页三卡：{卡片标题: {total, names}}。"""
    cards: dict[str, dict] = {}
    for block in html.split('<section class="bg-white')[1:]:
        head = re.search(
            r'<h2 class="font-semibold[^"]*">\s*([^<\n]+?)\s*'
            r'<span class="text-xs text-gray-400 font-normal">共 (\d+) 条</span>', block, re.S)
        if not head:
            continue
        title = head.group(1).strip()
        names = [n.strip() for n in
                 re.findall(r'<p class="font-medium truncate">([^<]+)</p>', block)]
        cards[title] = {"total": int(head.group(2)), "names": names}
    return cards


# ---------------------------------------------------------------- 主流程
def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", action="store_true", help="复用已存在的 qa/e2e_v03.db")
    args = parser.parse_args()

    if not DB_PATH.exists() or not args.keep:
        shutil.copy2(SRC_DB, DB_PATH)
        print(f"[setup] 已复制 {SRC_DB.name} -> {DB_PATH.name}（主库不动，-shm 被占用）")
    for suffix in ("-wal", "-shm"):
        leftover = Path(str(DB_PATH) + suffix)
        if leftover.exists():
            leftover.unlink()

    os.environ["APP_ENV"] = "test"
    os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH.as_posix()}"
    os.environ["SEND_MIN_INTERVAL_SECONDS"] = "0"
    os.environ["CHANNEL_DAILY_BUDGET"] = "100"
    os.environ["LOG_DIR"] = str(QA_DIR / "logs")
    os.environ["LOG_LEVEL"] = "WARNING"

    # app.* 必须在环境变量设置后导入（config 在 import 时实例化）
    import app.channels  # noqa: F401
    import app.engine.triggers  # noqa: F401
    import app.utils.timeutil as timeutil
    from app.channels.executor import CANCEL_REASON, ChannelExecutor
    from app.database import SessionLocal
    from app.engine.aggregator import DispatchEntry
    from app.engine.engine import run_rule
    from app.models.channel import Channel
    from app.models.consumable import Consumable
    from app.models.notification import Notification
    from app.services import item_service
    from app.services.excel_service import TEMPLATE_HEADERS
    from app.services.handle_service import handle_item
    from app.utils.responses import ApiError
    from app.utils.timeutil import now_utc
    from sqlalchemy.exc import IntegrityError as SAIntegrityError

    TODAY = timeutil.today_shanghai()
    week_end = (TODAY + timedelta(days=7)).isoformat()

    proc = start_server()
    admin, operator, anon = Client(), Client(), Client()
    try:
        REPORT.group("前置：登录与规则/通道基线")
        REPORT.eq("PRE-1", "admin 可登录（账号体系保留）", 0, api_code(admin.login(*ADMIN)))
        REPORT.eq("PRE-2", "operator1 可登录（每人一个账号）", 0, api_code(operator.login(*OPERATOR)))

        rule_rows = q("SELECT id, trigger_type, advance_days, overdue_policy,"
                      " followup_interval_days, followup_max_days, channel_id FROM reminder_rule")
        by_type = {r[1]: r for r in rule_rows}
        cycle_rule, expiry_rule, stock_rule = (by_type.get("cycle"), by_type.get("expiry"),
                                              by_type.get("stock"))
        REPORT.add("PRE-3", "三套规则齐备（cycle / expiry / stock）",
                   "三种 trigger_type 各至少 1 条规则",
                   f"cycle={bool(cycle_rule)} expiry={bool(expiry_rule)} stock={bool(stock_rule)}",
                   all([cycle_rule, expiry_rule, stock_rule]), owner="源码（迁移/规则数据）")
        channel_id = q1("SELECT MIN(id) FROM channel WHERE enabled=1")
        REPORT.add("PRE-4", "存在启用的通知通道（扫描可发送）",
                   ">=1 条 enabled 通道", f"channel_id={channel_id}", channel_id is not None,
                   owner="源码/环境")
        if not (cycle_rule and expiry_rule and stock_rule and channel_id):
            print("基线不满足，终止")
            return 2
        CYC_RULE, EXP_RULE, STK_RULE = cycle_rule[0], expiry_rule[0], stock_rule[0]

        # ---------------- 便捷函数
        def create_item(payload: dict) -> dict:
            res = admin.request("POST", "/api/consumables", payload)
            assert api_code(res) == 0, f"创建物品失败：{res['text'][:300]}"
            return api_data(res)

        def cyc_item(name: str, last: date, months: int = 6) -> dict:
            return create_item({"name": name, "category": "净水", "trigger_type": "cycle",
                                "cycle_months": months, "last_replaced_date": last.isoformat(),
                                "unit": "个", "remark": "QA 自动生成"})

        def exp_item(name: str, expiry: date) -> dict:
            return create_item({"name": name, "category": "药品", "trigger_type": "expiry",
                                "expiry_date": expiry.isoformat(), "unit": "瓶"})

        def stk_item(name: str, stock: float, threshold: float) -> dict:
            return create_item({"name": name, "category": "清洁", "trigger_type": "stock",
                                "current_stock": stock, "low_stock_threshold": threshold,
                                "unit": "瓶"})

        def scan(rule_id: int):
            return run_rule(rule_id, "manual", today=TODAY)

        def item_notifs(item_id: int) -> list[tuple]:
            return q("SELECT id, status, period_key, event_kind, followup_seq, overdue_days,"
                     " dedup_key, content FROM notification WHERE subject_id=? ORDER BY id",
                     (item_id,))

        def notif_total() -> int:
            return q1("SELECT COUNT(*) FROM notification") or 0

        def handle_http(client: Client, item_id: int, **body) -> dict:
            return client.request("POST", f"/api/consumables/{item_id}/handle", body)

        def set_due(item_id: int, last: date | None, due: date) -> None:
            """直接把基准改到指定轮次（等价手改到期日/上次更换日 = 新轮次，PRD C-5 允许）。"""
            session = SessionLocal()
            try:
                row = session.get(Consumable, item_id)
                if last is not None:
                    row.last_replaced_date = last
                row.next_due_date = due
                session.commit()
            finally:
                session.close()

        # ================================================================
        last6 = date.fromisoformat(exp(-6, TODAY))
        REPORT.group("R0 迁移库可用性（阻塞级缺陷，先于功能验证）")
        # 迁移把 v0.2 的 quantity(NOT NULL) 改名为 current_stock 但保留 NOT NULL，
        # 而 v0.3 模型 current_stock 是可空（周期型/保质期型本就没有库存）。
        # 结果：在迁移后的真实库上，新增周期型/保质期型物品直接 4001。
        xls_mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        r0_cycle = admin.request("POST", "/api/consumables", {
            "name": "QA-R0-周期型", "category": "净水", "trigger_type": "cycle",
            "cycle_months": 6, "last_replaced_date": last6.isoformat()})
        REPORT.add("R0-1", "迁移库上新增周期型物品（核心用例）",
                   "code=0（周期型没有库存，current_stock 应为 NULL）",
                   f"code={api_code(r0_cycle)} msg={str(((r0_cycle.get('json') or {}).get('message')))[:70]}",
                   api_code(r0_cycle) == 0, owner="源码（0002 迁移/模型不一致）")
        r0_exp = admin.request("POST", "/api/consumables", {
            "name": "QA-R0-保质期型", "category": "药品", "trigger_type": "expiry",
            "expiry_date": (TODAY + timedelta(days=30)).isoformat()})
        REPORT.add("R0-2", "迁移库上新增保质期型物品",
                   "code=0", f"code={api_code(r0_exp)}", api_code(r0_exp) == 0,
                   owner="源码（0002 迁移/模型不一致）")
        from openpyxl import Workbook as _WB

        _wb = _WB()
        _ws = _wb.active
        _ws.append(list(TEMPLATE_HEADERS))
        _ws.append(["QA-R0-导入周期", "净水", "周期型", last6.isoformat(), 6, "",
                    "", "", "", "个", "r0"])
        _buf = io.BytesIO()
        _wb.save(_buf)
        r0_imp = admin.request("POST", "/api/consumables/import",
                               files=("file", "r0.xlsx", _buf.getvalue(), xls_mime))
        REPORT.add("R0-3", "迁移库上 Excel 导入周期型行（导入链路同一根因）",
                   "code=0 且 success=1",
                   f"code={api_code(r0_imp)} "
                   f"success={(api_data(r0_imp) or {}).get('success')}",
                   api_code(r0_imp) == 0 and (api_data(r0_imp) or {}).get("success") == 1,
                   owner="源码（0002 迁移/模型不一致）")
        # 后续功能验证需要能建物品：停服 -> 副本库放宽约束（等价修复动作）-> 起服
        # R0-4 追加：编辑周期型物品同样会把 current_stock 写成 NULL（update_item 分支）
        session = SessionLocal()
        try:
            probe = Consumable(name="QA-R0-编辑目标", category="净水", trigger_type="cycle",
                               cycle_months=6, last_replaced_date=last6,
                               next_due_date=TODAY, current_stock=0, status="in_use")
            session.add(probe)
            session.commit()
            probe_id = probe.id
        finally:
            session.close()
        edit_err = "未报错"
        probe_session = SessionLocal()
        try:
            item_service.update_item(probe_session, probe_id, {
                "name": "QA-R0-编辑目标", "category": "净水", "trigger_type": "cycle",
                "cycle_months": 6, "last_replaced_date": last6, "status": "in_use",
            })
        except SAIntegrityError as exc:
            edit_err = "IntegrityError: " + str(exc.orig)[:40]
        except Exception as exc:  # noqa: BLE001
            edit_err = f"{type(exc).__name__}"
        finally:
            probe_session.close()
        REPORT.eq("R0-4", "迁移库上编辑周期型物品（改类型/改日期后保存）",
                  "未报错", edit_err)

        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
        from app.database import engine as _engine

        _engine.dispose()
        time.sleep(0.5)
        stale_shm = Path(str(DB_PATH) + "-shm")
        if stale_shm.exists():
            try:
                stale_shm.unlink()
            except OSError:
                pass
        print("[setup] " + relax_current_stock())
        proc = start_server()
        _engine.dispose()

        # ================================================================
        REPORT.group("R1 轮次去重语义（本次重构核心）")
        it1 = cyc_item("QA-滤芯-该换", last6)
        REPORT.eq("R1-1a", "创建周期型：next_due_date 自动 = 上次更换日 + 6 个月",
                  exp(6, last6), it1.get("next_due_date"))
        REPORT.eq("R1-1b", "创建周期型：period_key 锚点 = c:<下次到期日>",
                  "c:" + str(it1.get("next_due_date")), it1.get("period_key"))
        if it1.get("next_due_date") != TODAY.isoformat():
            set_due(it1["id"], last6, TODAY)     # 对齐到今天到期，规避月末截断漂移
        s1 = scan(CYC_RULE)
        n1 = item_notifs(it1["id"])
        REPORT.add("R1-1c", "上次更换=今天-6 个月、周期 6 个月 -> 扫描命中今天到期提醒",
                   ">=1 条 notification（event=level, period=c:today）",
                   f"hit={s1.hit} rows={[(r[3], r[2], r[1]) for r in n1]}",
                   any(r[3] == "level" and r[2] == "c:" + TODAY.isoformat() for r in n1),
                   owner="源码（trigger/engine）")
        REPORT.add("R1-1d", "到期当天文案家居化（含「该换了」）",
                   "content 含「该换了」", (n1[0][7][:60] if n1 else ""),
                   bool(n1) and "该换了" in n1[0][7], severity="中",
                   owner="源码（renderer）")

        before = notif_total()
        s2 = scan(CYC_RULE)
        REPORT.eq("R1-2", "同一天重跑扫描：新增通知必须为 0（同轮同级只一次）",
                  before, notif_total())
        REPORT.add("R1-2b", "重跑口径：无新占位（reserved=0，命中被唯一索引跳过）",
                   "reserved=0", f"reserved={s2.reserved} skipped_dup={s2.skipped_dup}",
                   s2.reserved == 0, owner="源码（dedup/engine）")

        # ---------------------------------------------------------------- 追提醒批次
        d2 = TODAY - timedelta(days=2)
        it2 = cyc_item("QA-滤芯-追提醒", date.fromisoformat(exp(-6, d2)))
        set_due(it2["id"], date.fromisoformat(exp(-6, d2)), d2)
        scan(CYC_RULE)
        n = item_notifs(it2["id"])
        REPORT.add("R1-3", "到期后第 2 天 -> 产出第 1 批追提醒（F1 / seq=1 / overdue=2）",
                   "1 条 followup，seq=1，overdue_days=2",
                   [(r[3], r[4], r[5]) for r in n],
                   len(n) == 1 and n[0][3] == "followup" and n[0][4] == 1 and n[0][5] == 2,
                   owner="源码（cycle_trigger）")
        REPORT.add("R1-3b", "追提醒文案含「已超过更换时间 2 天」并提示点已更换重新计时",
                   "content 含该文案", (n[0][7][:70] if n else ""),
                   bool(n) and "已超过更换时间 2 天" in n[0][7], severity="中",
                   owner="源码（renderer）")

        d4 = TODAY - timedelta(days=4)
        set_due(it2["id"], date.fromisoformat(exp(-6, d4)), d4)
        scan(CYC_RULE)
        seqs = [r[4] for r in item_notifs(it2["id"]) if r[3] == "followup"]
        REPORT.eq("R1-4", "到期后第 4 天 -> 追加第 2 批（F2），followup_seq 递增不重复",
                  [1, 2], seqs)
        dup = q("SELECT dedup_key FROM notification GROUP BY dedup_key HAVING COUNT(*)>1")
        REPORT.eq("R1-4b", "全库 dedup_key 无重复（唯一索引兜底）", 0, len(dup))

        d3 = TODAY - timedelta(days=3)
        before = len(item_notifs(it2["id"]))
        set_due(it2["id"], date.fromisoformat(exp(-6, d3)), d3)
        scan(CYC_RULE)
        REPORT.eq("R1-5", "到期后第 3 天（不被间隔 2 整除）-> 当天不产出追提醒",
                  before, len(item_notifs(it2["id"])))

        # ---------------------------------------------------------------- 超上限停发
        d61 = TODAY - timedelta(days=61)
        it3 = cyc_item("QA-滤芯-超上限", date.fromisoformat(exp(-6, d61)))
        set_due(it3["id"], date.fromisoformat(exp(-6, d61)), d61)
        before = len(item_notifs(it3["id"]))
        scan(CYC_RULE)
        REPORT.eq("R1-6a", "超期 61 天（> followup_max_days=60）-> 不再产出 hit、不写通知",
                  before, len(item_notifs(it3["id"])))
        listed = api_data(admin.request(
            "GET", "/api/consumables?view=due&keyword=" + urllib.parse.quote("QA-滤芯-超上限")))
        listed_items = (listed or {}).get("items", [])
        REPORT.add("R1-6b", "超上限后清单仍标红（降级为页面红色标记）",
                   "status_view=due 且标签「已超 61 天」",
                   [(i["name"], i["status_view"], i["status_label"]) for i in listed_items],
                   bool(listed_items) and listed_items[0]["status_label"] == "已超 61 天",
                   severity="中", owner="源码（item_service）")

        # ---------------------------------------------------------------- 已更换进入新轮次
        it4 = cyc_item("QA-滤芯-换新后", last6)
        set_due(it4["id"], last6, TODAY)
        scan(CYC_RULE)
        before = len(item_notifs(it4["id"]))
        hd = api_data(handle_http(operator, it4["id"], action="replaced",
                                  handled_date=TODAY.isoformat(), note="QA 换新", cost=199))
        REPORT.eq("R1-7a", "点已更换 -> next_due_date 推到 6 个月后",
                  exp(6, TODAY), (hd or {}).get("next_due_date"))
        REPORT.eq("R1-7b", "点已更换 -> period_key 切到新锚点（进入新轮次）",
                  "c:" + exp(6, TODAY), (hd or {}).get("new_period_key"))
        scan(CYC_RULE)
        after = len(item_notifs(it4["id"]))
        REPORT.add("R1-7c", "换完立即重跑扫描：不得为旧轮次发任何消息",
                   "通知行数不变（旧 period 不再产生候选命中）",
                   f"before={before} after={after}", after == before,
                   owner="源码（engine/adapter）")
        set_due(it4["id"], None, date.fromisoformat(week_end))
        scan(CYC_RULE)
        new_rows = [r for r in item_notifs(it4["id"])
                    if r[2] == "c:" + week_end and r[3] == "level"]
        REPORT.add("R1-7d", "新轮次：到期日改到 7 天后 -> 级别提醒可再次发出（L7）",
                   "1 条 level 且 period_key=c:<today+7>", f"{len(new_rows)} 条",
                   len(new_rows) == 1, owner="源码（engine）")

        # ---------------------------------------------------------------- 发送前 period_key 复核
        session = SessionLocal()
        try:
            row = Notification(
                subject_type="consumable", subject_id=it4["id"], subject_snapshot={},
                rule_id=CYC_RULE, trigger_level=0, event_kind="level",
                period_key="c:1999-01-01",        # 伪造旧锚点
                dedup_key="qa-recheck-" + now_utc().strftime("%Y%m%d%H%M%S%f")[:20],
                channel_id=channel_id, target="", content="【该换了】旧轮次残留占位",
                status="pending", scheduled_at=now_utc(),
            )
            session.add(row)
            session.commit()
            pending_id = row.id
        finally:
            session.close()
        session = SessionLocal()
        try:
            ch_row = session.get(Channel, channel_id)
            prow = session.get(Notification, pending_id)
            sent, failed, fallback, canceled = ChannelExecutor().execute(
                ch_row, [DispatchEntry(content=prow.content, rows=[prow])])
        finally:
            session.close()
        st = q("SELECT status, last_error FROM notification WHERE id=?", (pending_id,))[0]
        REPORT.add("R1-9", "发送前 period_key 复核：轮次已变的 pending -> canceled 且不发送",
                   "status=canceled / canceled=1 / sent=0 / failed=0",
                   f"status={st[0]} canceled={canceled} sent={sent} failed={failed} "
                   f"reason={(st[1] or '')[:14]}",
                   st[0] == "canceled" and canceled == 1 and sent == 0 and failed == 0,
                   owner="源码（executor._recheck_rows）")
        REPORT.add("R1-9b", "取消原因记为轮次变更（可排障），不计入失败率",
                   CANCEL_REASON[:10] + "…", (st[1] or "")[:20],
                   CANCEL_REASON in (st[1] or ""), severity="低", owner="源码（executor）")

        # ================================================================
        REPORT.group("R2 一键处理正确性与幂等")
        idem = cyc_item("QA-幂等-双击", last6)
        set_due(idem["id"], last6, TODAY)
        body = {"action": "replaced", "handled_date": TODAY.isoformat(), "note": "QA 双击"}
        first = api_data(handle_http(operator, idem["id"], **body))
        second = api_data(handle_http(operator, idem["id"], **body))
        logs = q("SELECT COUNT(*), MIN(operator) FROM replacement_log WHERE subject_id=?",
                 (idem["id"],))[0]
        REPORT.eq("R2-1a", "首次提交 created=true", True, (first or {}).get("created"))
        REPORT.add("R2-1b", "重复提交（双击/重试）created=false 且不报错",
                   "code=0 且 created=false",
                   f"code={api_code(handle_http(operator, idem['id'], **body))} "
                   f"created={(second or {}).get('created')}",
                   (second or {}).get("created") is False)
        REPORT.eq("R2-1c", "重复提交只产生 1 条 replacement_log 且 operator=登录人",
                  (1, "operator1"), (logs[0], logs[1]))
        REPORT.eq("R2-1d", "重复提交 next_due_date 只重算一次（两次返回值一致）",
                  (first or {}).get("next_due_date"), (second or {}).get("next_due_date"))

        mis = exp_item("QA-不匹配-药品", TODAY + timedelta(days=30))
        mres = handle_http(operator, mis["id"], action="replaced",
                           handled_date=TODAY.isoformat())
        REPORT.eq("R2-2a", "给保质期型发 replaced -> 2004 动作与类型不匹配", 2004, api_code(mres))
        REPORT.eq("R2-2b", "被拒后状态不变（仍 in_use 且无日志）", ("in_use", 0),
                  (q1("SELECT status FROM consumable WHERE id=?", (mis["id"],)),
                   q1("SELECT COUNT(*) FROM replacement_log WHERE subject_id=?", (mis["id"],))))

        early = cyc_item("QA-提前更换", last6)
        set_due(early["id"], last6, TODAY + timedelta(days=30))
        eres = api_data(handle_http(operator, early["id"], action="replaced",
                                    handled_date=TODAY.isoformat()))
        REPORT.eq("R2-3", "提前更换允许，并按实际更换日重置 6 个月",
                  (True, exp(6, TODAY), TODAY.isoformat()),
                  ((eres or {}).get("created"), (eres or {}).get("next_due_date"),
                   q1("SELECT last_replaced_date FROM consumable WHERE id=?", (early["id"],))))

        back = cyc_item("QA-补记过去", last6)
        set_due(back["id"], last6, TODAY + timedelta(days=45))
        past = TODAY - timedelta(days=100)
        bres = api_data(handle_http(operator, back["id"], action="replaced",
                                    handled_date=past.isoformat(), note="补记"))
        REPORT.eq("R2-4a", "补记过去日期：按补记日重置计时", exp(6, past),
                  (bres or {}).get("next_due_date"))
        REPORT.eq("R2-4b", "补记不生成历史提醒（无 notification 行）", 0,
                  len(item_notifs(back["id"])))

        hist = api_data(operator.request("GET", f"/api/consumables/{early['id']}/history"))
        REPORT.eq("R2-5a", "历史里显示真实操作人（operator1，非 admin）",
                  "operator1", (hist or [{}])[0].get("operator"))
        try:
            handle_item(SessionLocal(), item_id=early["id"], action="replaced",
                        handled_date=TODAY.isoformat(), operator="   ")
            empty_owner = "未抛错"
        except ApiError as exc:
            empty_owner = exc.code
        except Exception as exc:  # noqa: BLE001
            empty_owner = f"意外异常 {type(exc).__name__}"
        REPORT.eq("R2-5b", "operator 必填：空处理人 -> 1001 参数错误", 1001, empty_owner)

        stk = stk_item("QA-洗衣液", 0.5, 1)
        scan(STK_RULE)
        sn = item_notifs(stk["id"])
        REPORT.add("R2-6a", "库存 0.5 <= 阈值 1 -> 扫描产出即时提醒（L0 / period=s:init）",
                   "1 条 level 且 period=s:init",
                   [(r[3], r[2], r[1]) for r in sn],
                   len(sn) == 1 and sn[0][2] == "s:init", owner="源码（stock_trigger）")
        scan(STK_RULE)
        REPORT.eq("R2-6b", "同一补货轮次重跑 -> 0 条新增（不重复刷屏）", 1,
                  len(item_notifs(stk["id"])))
        rres = api_data(handle_http(operator, stk["id"], action="restocked",
                                    handled_date=TODAY.isoformat()))
        db_stock = q1("SELECT current_stock FROM consumable WHERE id=?", (stk["id"],))
        REPORT.eq("R2-6c", "已补货 -> current_stock 恢复为阈值 2 倍（0.5 -> 2）", 2.0,
                  float(db_stock) if db_stock is not None else None)
        REPORT.add("R2-6c2", "handle 返回体 current_stock 为数值（与 schemas/handle.py 的 float 声明一致）",
                   "数值 2.0", f"返回 {rres.get('current_stock')!r}"
                   f"（{type(rres.get('current_stock')).__name__}）/ 库内 {db_stock}",
                   isinstance(rres.get("current_stock"), (int, float))
                   and float(rres["current_stock"]) == 2.0,
                   severity="低", owner="源码（handle_service 返回类型）")
        before = len(item_notifs(stk["id"]))
        scan(STK_RULE)
        REPORT.eq("R2-6d", "补货后不再命中（解除提醒）", before, len(item_notifs(stk["id"])))
        admin.request("PUT", f"/api/consumables/{stk['id']}",
                      {"name": "QA-洗衣液", "category": "清洁", "trigger_type": "stock",
                       "current_stock": 0.5, "low_stock_threshold": 1, "unit": "瓶"})
        scan(STK_RULE)
        rows_after = item_notifs(stk["id"])
        REPORT.add("R2-6e", "再次跌破阈值 -> 新轮次（s:<today>）可再提醒一次",
                   "通知 +1 且新行 period_key=s:<today>",
                   [(r[2], r[3]) for r in rows_after],
                   len(rows_after) == before + 1
                   and rows_after[-1][2] == "s:" + TODAY.isoformat(),
                   owner="源码（adapter/engine）")

        expd = exp_item("QA-过期牛奶粉", TODAY - timedelta(days=1))
        scan(EXP_RULE)
        en = item_notifs(expd["id"])
        REPORT.add("R2-7a", "保质期型过期 1 天 -> 过期提醒一次（F1）",
                   "1 条 followup 且 seq=1", [(r[3], r[4], r[5]) for r in en],
                   len(en) == 1 and en[0][3] == "followup" and en[0][4] == 1,
                   owner="源码（expiry_trigger）")
        scan(EXP_RULE)
        REPORT.eq("R2-7b", "同一轮次重跑 -> 0 条新增", 1, len(item_notifs(expd["id"])))
        cres = api_data(handle_http(operator, expd["id"], action="consumed",
                                    handled_date=TODAY.isoformat()))
        REPORT.eq("R2-7c", "已用完 -> status=archived", "archived",
                  q1("SELECT status FROM consumable WHERE id=?", (expd["id"],)))
        scan(EXP_RULE)
        REPORT.eq("R2-7d", "归档后不再被扫描（无新增通知）", 1, len(item_notifs(expd["id"])))
        archived_view = api_data(admin.request("GET", "/api/consumables?view=archived&size=200"))
        names = [i["name"] for i in (archived_view or {}).get("items", [])]
        REPORT.add("R2-7e", "归档物品可在「历史归档」视图查到",
                   "归档视图含 QA-过期牛奶粉", f"共 {len(names)} 条",
                   "QA-过期牛奶粉" in names, owner="源码（item_service）")
        REPORT.add("R2-7f", "handle 返回体带 created/log_id（可追溯）",
                   "created=true 且 log_id 非空",
                   f"created={(cres or {}).get('created')} log_id={(cres or {}).get('log_id')}",
                   (cres or {}).get("created") is True and bool((cres or {}).get("log_id")),
                   severity="中", owner="源码（handle_service）")

        # ================================================================
        REPORT.group("R4-b 反向验证：旧模板占位符渲染不炸（端到端）")
        old_tpl = ("【耗材到期提醒】{name}（批次 {batch_no}）有效期至 {expiry_date}，"
                   "剩余 {days_left} 天。数量：{quantity}{unit}，存放：{location}，"
                   "责任人：{owner}。请及时安排使用或处置。")
        rrule = admin.request("POST", "/api/rules", {
            "name": "QA-旧模板规则", "trigger_type": "cycle", "advance_days": [2],
            "overdue_policy": "none", "channel_id": channel_id,
            "message_template": old_tpl, "scan_time": "09:00",
        })
        old_rule_id = (api_data(rrule) or {}).get("id")
        it_old = cyc_item("QA-旧模板物品", last6)
        set_due(it_old["id"], last6, TODAY + timedelta(days=2))
        s_old = scan(old_rule_id)
        rows_old = item_notifs(it_old["id"])
        content = rows_old[0][7] if rows_old else ""
        REPORT.add("R4-b1", "含 {batch_no}/{location}/{owner}/{quantity} 的旧模板可正常扫描发送",
                   "hit>=1 且该条通知 status=success",
                   f"hit={s_old.hit} rows={[(r[1], r[7][:36]) for r in rows_old]}",
                   bool(rows_old) and rows_old[0][1] == "success",
                   owner="源码（renderer）")
        REPORT.add("R4-b2", "退役占位符渲染为空串：不抛异常、不残留大括号",
                   "content 无 { 也无 }", content,
                   "{" not in content and "}" not in content,
                   owner="源码（renderer._SafeDict）")
        REPORT.add("R4-b3", "仍在用的占位符正常填充（name）", "content 含物品名",
                   content, "QA-旧模板物品" in content, severity="中",
                   owner="源码（renderer）")

        # ================================================================
        REPORT.group("R3 页面与用户可感知口径（真实 uvicorn + HTTP）")
        n_soon = TODAY + timedelta(days=3)
        n_norm = TODAY + timedelta(days=20)
        cyc_item("QA-标签-快到期", date.fromisoformat(exp(-6, n_soon)))
        it_norm = cyc_item("QA-标签-正常", date.fromisoformat(exp(-6, n_norm)))
        stk_item("QA-标签-库存", 0.5, 1)

        cards = parse_home_cards(admin.request("GET", "/")["text"])

        def sql_bucket(view: str) -> list[str]:
            if view == "due":
                rows = q("SELECT name FROM consumable WHERE is_deleted=0 AND status='in_use'"
                         " AND ((trigger_type='cycle' AND next_due_date IS NOT NULL"
                         " AND next_due_date<=?) OR (trigger_type='expiry'"
                         " AND expiry_date IS NOT NULL AND expiry_date<=?))",
                         (TODAY.isoformat(), TODAY.isoformat()))
            elif view == "soon":
                rows = q("SELECT name FROM consumable WHERE is_deleted=0 AND status='in_use'"
                         " AND ((trigger_type='cycle' AND next_due_date>? AND next_due_date<=?)"
                         " OR (trigger_type='expiry' AND expiry_date>? AND expiry_date<=?))",
                         (TODAY.isoformat(), week_end, TODAY.isoformat(), week_end))
            else:
                rows = q("SELECT name FROM consumable WHERE is_deleted=0 AND status='in_use'"
                         " AND trigger_type='stock' AND current_stock IS NOT NULL"
                         " AND low_stock_threshold IS NOT NULL"
                         " AND current_stock<=low_stock_threshold")
            return [r[0] for r in rows]

        REPORT.eq("R3-1a", "首页三卡标题齐备（该换了 / 快到期 / 该补货）",
                  ["该换了", "快到期", "该补货"], list(cards.keys()))
        for view, title in (("due", "该换了"), ("soon", "快到期"), ("stock", "该补货")):
            expect_names = sql_bucket(view)
            card = cards.get(title, {"total": -1, "names": []})
            ok = (card["total"] == len(expect_names)
                  and set(card["names"]) <= set(expect_names)
                  and len(card["names"]) == min(5, len(expect_names)))
            REPORT.add(f"R3-1b/{view}", f"「{title}」卡：计数与逐条明细与库内数据一致（Top5）",
                       f"total={len(expect_names)}，展示 {min(5, len(expect_names))} 条且均属该桶",
                       f"total={card['total']}，展示 {len(card['names'])} 条 {card['names'][:3]}",
                       ok, owner="源码（home_summary）")

        label_expect = {
            "QA-标签-快到期": ("amber", f"还剩 {3} 天"),
            "QA-标签-正常": ("green", f"还剩 {20} 天"),
            "QA-滤芯-该换": ("red", "今天该换"),
            "QA-滤芯-超上限": ("red", "已超 61 天"),
            "QA-标签-库存": ("orange", "库存 0.5"),
        }
        for name, want in label_expect.items():
            page = admin.request("GET", "/items?keyword=" + urllib.parse.quote(name) + "&view=all")
            got = rows_by_name(page["text"]).get(name)
            REPORT.add(f"R3-2/{name}", "清单页状态标签文案 + 四色标签正确",
                       want, got, got == want,
                       owner="源码（item_service/timeutil/items.html）")

        html_new = admin.request("GET", "/items/new")["text"]
        sections = set(re.findall(r'data-section="([a-z]+)"', html_new))
        REPORT.eq("R3-3a", "新增页含三类型字段分组（cycle/expiry/stock）",
                  {"cycle", "expiry", "stock"}, sections)
        hidden_ok = ("classList.toggle('hidden'" in html_new
                     and "sec.dataset.section !== type" in html_new)
        disabled_inputs = re.findall(r"<(?:input|select|textarea)[^>]*\bdisabled\b", html_new)
        REPORT.add("R3-3b", "字段分组按类型 JS 显隐（hidden 类），而非把控件置灰 disabled",
                   "存在 classList.toggle('hidden') 且表单控件无 disabled 属性",
                   f"toggle_hidden={hidden_ok} disabled_form_controls={len(disabled_inputs)}",
                   hidden_ok and not disabled_inputs,
                   owner="源码（item_form.html）")
        for label, item, ttype in (("周期型", it1, "cycle"), ("保质期型", mis, "expiry"),
                                   ("库存型", stk, "stock")):
            edit = admin.request("GET", f"/items/{item['id']}/edit")["text"]
            checked = re.findall(r'name="trigger_type" value="([a-z]+)"[^>]*checked', edit)
            REPORT.eq(f"R3-3c/{label}", f"编辑页默认选中该物品的提醒类型（{label}）",
                      [ttype], checked)

        edit_cycle = admin.request("GET", f"/items/{it1['id']}/edit")["text"]
        confirm_ok = ("confirm(" in edit_cycle
                      and "改期会按新日期重新计时" in edit_cycle
                      and "body.next_due_date" in edit_cycle
                      and "body.last_replaced_date" in edit_cycle
                      and "type !== original.type" in edit_cycle)
        REPORT.add("R3-4a", "改类型/改下次到期日/改上次更换日 -> 保存前 confirm 拦截",
                   "存在 confirm() 且三个触发条件齐备", f"ok={confirm_ok}",
                   confirm_ok, owner="源码（item_form.html）")
        REPORT.add("R3-4b", "确认后 toast 提示已重新计时", "含「已按新日期重新计时」",
                   "已按新日期重新计时" in edit_cycle,
                   "已按新日期重新计时" in edit_cycle, severity="中",
                   owner="源码（item_form.html）")

        home_after = parse_home_cards(admin.request("GET", "/")["text"])
        home_names = {n for c in home_after.values() for n in c["names"]}
        items_default = rows_by_name(admin.request("GET", "/items")["text"])
        arch_text = admin.request("GET", "/items?view=archived&size=200")["text"]
        REPORT.add("R3-5a", "归档物品不出现在首页三卡",
                   "首页不含 QA-过期牛奶粉", f"是否出现={('QA-过期牛奶粉' in home_names)}",
                   "QA-过期牛奶粉" not in home_names, owner="源码（item_service）")
        REPORT.add("R3-5b", "归档物品不在清单默认视图，但「历史归档」入口可见",
                   "默认视图无 / 归档视图有",
                   f"默认={('QA-过期牛奶粉' in items_default)} 归档={('QA-过期牛奶粉' in arch_text)}",
                   ("QA-过期牛奶粉" not in items_default
                    and "QA-过期牛奶粉" in arch_text), owner="源码（items.html）")

        mem_admin = admin.request("GET", "/members")
        REPORT.add("R3-6a", "admin 可打开家庭成员管理页（新增/重置密码/停用入口齐备）",
                   "200 且含「新增成员」「重置密码」「停用」",
                   f"status={mem_admin['status']}",
                   mem_admin["status"] == 200 and "新增成员" in mem_admin["text"]
                   and "重置密码" in mem_admin["text"] and "停用" in mem_admin["text"],
                   owner="源码（pages.py/members.html）")
        mem_op = operator.request("GET", "/members")
        REPORT.eq("R3-6b", "operator 访问 /members 被拒（302 回首页）",
                  (302, "/"), (mem_op["status"], mem_op["location"]))
        REPORT.eq("R3-6c", "operator 新增账号 -> 3002 无权限", 3002,
                  api_code(operator.request("POST", "/api/users",
                                           {"username": "qa_x", "password": "qa123456",
                                            "role": "operator"})))
        new_member = api_data(admin.request("POST", "/api/users",
                                           {"username": "qa_member", "password": "qa123456",
                                            "role": "operator"}))
        new_id = (new_member or {}).get("id")
        member = Client()
        REPORT.eq("R3-6d", "新成员账号可登录（每人一个账号）", 0,
                  api_code(member.login("qa_member", "qa123456")))
        member.request("POST", f"/api/consumables/{it_norm['id']}/handle",
                       {"action": "replaced", "handled_date": TODAY.isoformat()})
        m_hist = api_data(member.request("GET", f"/api/consumables/{it_norm['id']}/history"))
        REPORT.eq("R3-6e", "用新账号点已更换 -> 历史里显示该成员名",
                  "qa_member", (m_hist or [{}])[0].get("operator"))
        admin.request("POST", f"/api/users/{new_id}/enabled", {"enabled": False})
        REPORT.eq("R3-6f", "停用后该账号立即无法登录（3002 账号已停用）", 3002,
                  api_code(Client().login("qa_member", "qa123456")))
        admin.request("POST", f"/api/users/{new_id}/password", {"password": "qa654321"})
        admin.request("POST", f"/api/users/{new_id}/enabled", {"enabled": True})
        REPORT.eq("R3-6g", "重置密码后新密码可登录、旧密码失效", (0, 3001),
                  (api_code(Client().login("qa_member", "qa654321")),
                   api_code(Client().login("qa_member", "qa123456"))))
        kept = q1("SELECT COUNT(*) FROM replacement_log WHERE subject_id=?", (it_norm["id"],))
        REPORT.add("R3-6h", "停用/重置密码不删历史处理记录（留痕）", ">=1", kept,
                   int(kept or 0) >= 1, severity="中", owner="源码（auth_service）")

        REPORT.eq("R3-7a", "未登录访问 /api/consumables -> 3001", 3001,
                  api_code(anon.request("GET", "/api/consumables")))
        REPORT.eq("R3-7b", "operator 改规则 -> 3002", 3002,
                  api_code(operator.request("POST", "/api/rules",
                                            {"name": "qa", "trigger_type": "cycle",
                                             "channel_id": channel_id})))
        cnt_before = q1("SELECT COUNT(*) FROM consumable")
        inj = admin.request("GET", "/api/consumables?keyword="
                                  + urllib.parse.quote("' OR 1=1--"))
        REPORT.add("R3-7c", "SQL 注入 keyword 抽查：不报错、不越权返回全表、表未被破坏",
                   "code=0 且 total=0 且行数不变",
                   f"code={api_code(inj)} total={(api_data(inj) or {}).get('total')} "
                   f"rows={q1('SELECT COUNT(*) FROM consumable')}",
                   api_code(inj) == 0 and (api_data(inj) or {}).get("total") == 0
                   and q1("SELECT COUNT(*) FROM consumable") == cnt_before,
                   severity="中", owner="源码（item_service 参数化查询）")
        cfg = q1("SELECT config FROM channel WHERE id=?", (channel_id,))
        REPORT.add("R3-7d", "channel.config 仍是密文（Fernet token，非明文 JSON）",
                   "以 gAAAA 开头", str(cfg)[:16], str(cfg).startswith("gAAAA"),
                   owner="源码（security）")

        # ================================================================
        REPORT.group("R5 回归：Excel 导入导出闭环")
        from openpyxl import Workbook, load_workbook

        def make_xlsx(rows: list[list]) -> bytes:
            wb = Workbook()
            ws = wb.active
            ws.append(list(TEMPLATE_HEADERS))
            for r in rows:
                ws.append(r)
            buf = io.BytesIO()
            wb.save(buf)
            return buf.getvalue()

        xls = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        cnt0 = q1("SELECT COUNT(*) FROM consumable")
        good = [
            ["QA-导入-滤芯", "净水", "周期型", (TODAY - timedelta(days=30)).isoformat(), 6, "",
             "", "", "", "个", "x"],
            ["QA-导入-药品", "药品", "保质期型", "", "", "",
             (TODAY + timedelta(days=60)).isoformat(), "", "", "盒", "y"],
            ["QA-导入-纸巾", "清洁", "库存型", "", "", "", "", 2, 1, "包", "z"],
        ]
        d_ok = api_data(admin.request("POST", "/api/consumables/import",
                                      files=("file", "ok.xlsx", make_xlsx(good), xls)))
        REPORT.eq("R5-1a", "三种类型混合导入 -> 全部成功", (3, 0),
                  ((d_ok or {}).get("success"), len((d_ok or {}).get("failures") or [])))
        REPORT.eq("R5-1b", "导入后库内行数 +3", cnt0 + 3, q1("SELECT COUNT(*) FROM consumable"))

        bad = good[:2] + [["QA-导入-非法", "其他", "周期型", "", "", "", "", "", "", "个", "缺周期"]]
        cnt1 = q1("SELECT COUNT(*) FROM consumable")
        d_bad = api_data(admin.request("POST", "/api/consumables/import",
                                       files=("file", "bad.xlsx", make_xlsx(bad), xls)))
        fails = (d_bad or {}).get("failures") or []
        REPORT.add("R5-2a", "含非法行 -> 整批回滚（success=0 + 行级原因 + 行数不变）",
                   f"success=0 且有失败行 且行数={cnt1}",
                   f"success={(d_bad or {}).get('success')} "
                   f"failures={[(f.get('row'), str(f.get('reason'))[:18]) for f in fails]} "
                   f"行数={q1('SELECT COUNT(*) FROM consumable')}",
                   (d_bad or {}).get("success") == 0 and bool(fails)
                   and q1("SELECT COUNT(*) FROM consumable") == cnt1,
                   owner="源码（excel_service）")
        EXP = admin.request("GET", "/api/consumables/export?view=all")
        REPORT.eq("R5-3a", "导出接口返回 xlsx（PK 文件头）", True, EXP["raw"][:2] == b"PK")
        try:
            exported_rows = load_workbook(io.BytesIO(EXP["raw"])).active.max_row - 1
        except Exception:  # noqa: BLE001
            exported_rows = -1
        d_re = api_data(admin.request("POST", "/api/consumables/import",
                                      files=("file", "re.xlsx", EXP["raw"], xls)))
        re_fails = (d_re or {}).get("failures") or []
        REPORT.add("R5-3b", "导出再导入闭环：整批成功、无行级失败（表头兼容）",
                   f"success={exported_rows} failures=0",
                   f"success={(d_re or {}).get('success')} "
                   f"failures={[(f.get('row'), str(f.get('reason'))[:24]) for f in re_fails][:3]}",
                   (d_re or {}).get("success") == exported_rows and not re_fails,
                   owner="源码（excel_service 表头兼容）")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()

    run_migration_checks(TODAY)

    text = render_report(REPORT, TODAY)
    (QA_DIR / "e2e_v03_report.txt").write_text(text, encoding="utf-8")
    print("\n" + "=" * 78)
    print(REPORT.summary())
    print("=" * 78)
    return 0 if not REPORT.failed else 1


# ---------------------------------------------------------------- 迁移验证
def run_migration_checks(today: date) -> None:
    REPORT.group("R4 迁移正确性（副本库跑 alembic upgrade head，不动主库）")
    if MIG_DB.exists():
        MIG_DB.unlink()
    for suffix in ("-wal", "-shm"):
        leftover = Path(str(MIG_DB) + suffix)
        if leftover.exists():
            leftover.unlink()
    shutil.copy2(MIG_SRC, MIG_DB)
    env = dict(os.environ)
    env["DATABASE_URL"] = f"sqlite:///{MIG_DB.as_posix()}"
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(
        [str(BASE / ".venv" / "Scripts" / "python.exe"), "-m", "alembic", "upgrade", "head"],
        cwd=str(BASE), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    (QA_DIR / "migrate_v03.log").write_text(out, encoding="utf-8")
    tail = out.strip().splitlines()[-1][:90] if out.strip() else ""
    REPORT.add("R4-0", "v0.2 备份库可升级到 head（alembic upgrade head 返回 0）",
               "returncode=0", f"returncode={proc.returncode} 尾部：{tail}",
               proc.returncode == 0, owner="源码（0002 迁移脚本）")
    if proc.returncode != 0:
        return
    head_ver = qmig("SELECT version_num FROM alembic_version")[0][0]
    REPORT.eq("R4-0b", "迁移链 head 落在 0003（nullable 对齐迁移必须在链尾生效）",
              "0003v03nullable", head_ver)

    cols = [r[1] for r in qmig("PRAGMA table_info(consumable)")]
    retired = {"batch_no", "supplier", "location", "sku_code", "spec", "owner", "has_expiry"}
    REPORT.eq("R4-1", "consumable 退役列已删除（batch_no/supplier/location/sku_code/spec/owner/has_expiry）",
              set(), retired & set(cols))
    new_cols = {"trigger_type", "cycle_months", "cycle_days", "last_replaced_date",
                "next_due_date", "low_stock_threshold", "last_handled_at", "current_stock"}
    REPORT.add("R4-2", "consumable 新增列齐备（8 列）", "8 列全在",
               sorted(new_cols & set(cols)), new_cols <= set(cols),
               owner="源码（0002 迁移）")
    total, archived = qmig("SELECT COUNT(*), SUM(status='archived') FROM consumable")[0]
    null_flags = {r[1]: r[3] for r in qmig("PRAGMA table_info(consumable)")}
    REPORT.eq("R4-2b", "迁移后 current_stock 必须可空（周期型/保质期型没有库存）",
              0, null_flags.get("current_stock"))
    rule_flags = {r[1]: r[3] for r in qmig("PRAGMA table_info(reminder_rule)")}
    REPORT.eq("R4-2c", "退役列 repeat_policy / expire_silence_days 已放宽为可空（v0.3 不再写）",
              (0, 0), (rule_flags.get("repeat_policy"), rule_flags.get("expire_silence_days")))
    REPORT.eq("R4-3a", "历史行全部归档（status=archived）", (total, total), (total, archived))
    REPORT.eq("R4-3b", "历史行 trigger_type 统一回填 expiry", [("expiry",)],
              qmig("SELECT DISTINCT trigger_type FROM consumable"))

    bak_cols = [r[1] for r in qmig("PRAGMA table_info(consumable_v02_bak)")]
    REPORT.add("R4-4", "consumable_v02_bak 保留退役列备份",
               "含 batch_no/location/owner/quantity",
               sorted({"batch_no", "location", "owner", "quantity"} & set(bak_cols)),
               {"batch_no", "location", "owner", "quantity"} <= set(bak_cols),
               owner="源码（0002 迁移）")
    log_n = qmig("SELECT COUNT(*) FROM replacement_log")[0][0]
    REPORT.add("R4-5a", "replacement_log 表已建且初始为空", "存在且 0 行",
               f"存在，行数={log_n}", log_n == 0, owner="源码（0002 迁移）")
    uniq = [r[1] for r in qmig("PRAGMA index_list('replacement_log')") if r[2] == 1]
    REPORT.add("R4-5b", "replacement_log 具备幂等唯一索引（subject,action,date）",
               ">=1 个 unique 索引", uniq or "无", bool(uniq), owner="源码（0002 迁移）")
    ncols = [r[1] for r in qmig("PRAGMA table_info(notification)")]
    REPORT.add("R4-6", "notification 新增 4 列（period_key/event_kind/followup_seq/overdue_days）",
               "4 列全在",
               [c for c in ("period_key", "event_kind", "followup_seq", "overdue_days")
                if c in ncols],
               {"period_key", "event_kind", "followup_seq", "overdue_days"} <= set(ncols),
               owner="源码（0002 迁移）")

    rrows = qmig("SELECT trigger_type, advance_days, overdue_policy, followup_interval_days,"
                 " followup_max_days, message_template FROM reminder_rule ORDER BY trigger_type")
    by = {r[0]: r for r in rrows}
    cyc, stk, exp_ = by.get("cycle"), by.get("stock"), by.get("expiry")
    REPORT.eq("R4-7a", "默认 cycle 规则参数：advance=[7,3,0] + 追提醒 2 天 / 上限 60 天",
              ("[7, 3, 0]", "followup", 2, 60),
              (cyc[1], cyc[2], cyc[3], cyc[4]) if cyc else None)
    REPORT.eq("R4-7b", "默认 stock 规则参数：advance=[0] + 不追提醒",
              ("[0]", "none"), (stk[1], stk[2]) if stk else None)
    REPORT.add("R4-7c", "expiry 规则存在且策略 once（过期只提醒一次）",
               "存在且 overdue_policy=once",
               f"advance={exp_[1] if exp_ else None} policy={exp_[2] if exp_ else None}",
               bool(exp_) and exp_[2] == "once", owner="源码（0002 迁移）")
    REPORT.add("R4-7d", "提示：expiry advance 沿用 v0.2 既有配置 [30,7,1,0]（迁移不覆盖用户自定义）",
               "保留 [30, 7, 1, 0]", exp_[1] if exp_ else None, True, severity="提示")

    RETIRED = ("batch_no", "location", "owner", "quantity", "sku_code", "spec",
               "supplier", "has_expiry")
    dirty = []
    for r in rrows:
        found = set(re.findall(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}", r[5] or ""))
        if found & set(RETIRED):
            dirty.append((r[0], sorted(found & set(RETIRED))))
    REPORT.add("R4-8", "模板清洗：迁移后规则模板不含退役占位符",
               "0 条含 {batch_no}/{quantity}/{location}/{owner}", dirty or "已全部改写",
               not dirty, owner="源码（0002 迁移）")

    # 反向验证 2：把迁移后的真实模板串拿去渲染，确认新渲染器不炸
    from types import SimpleNamespace

    from app.engine.renderer import render_single
    from app.engine.subject import ReminderSubject

    subject = ReminderSubject(
        subject_type="consumable", subject_id=9999, title="QA-迁移模板渲染",
        trigger_type="expiry", due_date=today + timedelta(days=3), status="in_use",
        metric={"category": "药品", "unit": "瓶", "next_due_date": "",
                "expiry_date": (today + timedelta(days=3)).isoformat(), "current_stock": 1.0,
                "low_stock_threshold": 0.5, "status_text": "在用"},
        extras={},
    )
    rendered, crashed = [], []
    for r in rrows:
        rule = SimpleNamespace(name="迁移规则", trigger_type=r[0], message_template=r[5])
        try:
            text = render_single(r[5], subject, rule, today, overdue_days=2, followup_seq=1)
            rendered.append((r[0], "{" not in text and "}" not in text))
        except Exception as exc:  # noqa: BLE001
            crashed.append((r[0], type(exc).__name__))
    REPORT.add("R4-9", "迁移后的真实模板串逐个渲染：不抛异常、无残留占位符",
               "全部可渲染且无 {} 残留",
               f"crashed={crashed} braces_left={[x for x in rendered if not x[1]]}",
               not crashed and all(ok for _, ok in rendered),
               owner="源码（renderer）")


def render_report(report: Report, today: date) -> str:
    lines = [
        "# v0.3 端到端验证报告（qa/e2e_v03.py）",
        "",
        f"- 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"- 业务今天：{today.isoformat()}",
        "- 功能库：qa/e2e_v03.db（data/app.db 副本）｜迁移库：qa/e2e_migrate.db"
        "（data/app.db.bak_20261117_210501 副本）",
        "",
        "| 编号 | 验证点 | 预期 | 实际 | 结果 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for r in report.rows:
        exp_txt = str(r["expected"]).replace("|", "\\|")[:90]
        act_txt = str(r["actual"]).replace("|", "\\|")[:90]
        flag = "PASS" if r["ok"] else f"FAIL({r['severity']})"
        lines.append(f"| {r['id']} | {r['title']} | {exp_txt} | {act_txt} | {flag} |")
    lines.append("")
    lines.append("```")
    lines.append(report.summary())
    lines.append("```")
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
