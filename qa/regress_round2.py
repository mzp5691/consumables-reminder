"""第二轮定向回归（QA）：只验 team-lead 指定的 5 条 + 2 条补充。

与 qa/e2e_v03.py 的区别：
- 全部在 **QA 自己新建的迁移库** 上做（data/app.db.bak_20261117_210501 → alembic upgrade head），
  不采信工程师给的任何结果，也不复用 qa/e2e_v03.db。
- 覆盖：迁移库上三类物品 CRUD（POST cycle / POST expiry / POST stock / PUT 改期 / PUT stock→cycle）、
  Excel 三类型导入、迁移幂等重跑、0003 自检可达性（打补丁模拟"alter 未生效"看它是否真 raise）、
  expiry 规则 [30,7,1,0] 下 L1 与 L0 各发一条不冲突不重复。

用法：.venv/Scripts/python qa/regress_round2.py
产物：qa/regress_mig.db（迁移库）、qa/regress_probe.db（自检探针库）、qa/regress_round2.txt
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import date, timedelta
from pathlib import Path

QA_DIR = Path(__file__).resolve().parent
BASE = QA_DIR.parent
PYEXE = str(BASE / ".venv" / "Scripts" / "python.exe")
MIG_SRC = BASE / "data" / "app.db.bak_20261117_210501"
MIG_DB = QA_DIR / "regress_mig.db"
PROBE_DB = QA_DIR / "regress_probe.db"
PORT = 8021
URL = f"http://127.0.0.1:{PORT}"

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

ROWS: list[tuple[str, str, bool, str]] = []


def check(pid: str, title: str, ok: bool, detail: str = "") -> bool:
    ROWS.append((pid, title, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {pid} {title}" + (f" | {detail}" if detail else ""))
    return ok


def db(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path.as_posix(), timeout=30)


def dump(path: Path, sql: str, params: tuple = ()) -> list[tuple]:
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=20)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def notnull(path: Path, table: str) -> dict[str, int]:
    return {r[1]: r[3] for r in dump(path, f"PRAGMA table_info({table})")}


def alembic_upgrade(db_path: Path, ini: str | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["DATABASE_URL"] = f"sqlite:///{db_path.as_posix()}"
    env["PYTHONIOENCODING"] = "utf-8"
    cmd = [PYEXE, "-m", "alembic"]
    if ini:
        cmd += ["-c", ini]
    cmd += ["upgrade", "head"]
    return subprocess.run(cmd, cwd=str(BASE), env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


class Client:
    def __init__(self) -> None:
        self.opener = urllib.request.build_opener(_NoRedirect())
        self.cookie = ""

    def req(self, method: str, path: str, body=None, files=None):
        hdrs = {}
        data = None
        if files is not None:
            name, filename, content, ctype = files
            b = "----qaRegress" + str(int(time.time() * 1000))
            data = (f'--{b}\r\nContent-Disposition: form-data; name="{name}"; '
                    f'filename="{filename}"\r\nContent-Type: {ctype}\r\n\r\n').encode() \
                + content + f"\r\n--{b}--\r\n".encode()
            hdrs["Content-Type"] = f"multipart/form-data; boundary={b}"
        elif body is not None:
            data = json.dumps(body).encode()
            hdrs["Content-Type"] = "application/json"
        if self.cookie:
            hdrs["Cookie"] = self.cookie
        request = urllib.request.Request(URL + path, data=data, headers=hdrs, method=method)
        try:
            with self.opener.open(request, timeout=30) as resp:
                raw, status = resp.read(), resp.status
                cookies = resp.headers.get_all("Set-Cookie") or []
        except urllib.error.HTTPError as exc:
            raw, status = exc.read(), exc.code
            cookies = []
        for item in cookies:
            if item.startswith("cr_session="):
                self.cookie = item.split(";")[0]
        text = raw.decode("utf-8", "replace")
        try:
            payload = json.loads(text)
        except (ValueError, TypeError):
            payload = None
        return {"status": status, "json": payload, "raw": raw}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        return None


def main() -> int:
    today = date.today()
    for suffix in ("-wal", "-shm"):
        p = Path(str(MIG_DB) + suffix)
        if p.exists():
            p.unlink()
    if MIG_DB.exists():
        MIG_DB.unlink()
    shutil.copy2(MIG_SRC, MIG_DB)

    # 迁移前基线（用于验证"规则数据没搞丢"）
    pre_rules = dump(MIG_DB, "SELECT id, name, channel_id, advance_days, repeat_policy,"
                             " expire_silence_days FROM reminder_rule ORDER BY id")
    pre_items = dump(MIG_DB, "SELECT COUNT(*) FROM consumable")[0][0]

    print("\n=== 一、迁移：QA 自建迁移库跑 alembic upgrade head ===")
    res = alembic_upgrade(MIG_DB)
    out = (res.stdout or "") + (res.stderr or "")
    (QA_DIR / "regress_alembic.log").write_text(out, encoding="utf-8")
    check("G1", "全新 v0.2 快照 → upgrade head 返回 0",
          res.returncode == 0, f"rc={res.returncode} 尾部={out.strip().splitlines()[-1][:70] if out.strip() else ''}")
    ver = dump(MIG_DB, "SELECT version_num FROM alembic_version")[0][0]
    check("G2", "alembic_version 落在 0003v03nullable", ver == "0003v03nullable", f"version={ver}")
    nn_cons = notnull(MIG_DB, "consumable")
    check("G3", "current_stock notnull=0（R4-2b）", nn_cons.get("current_stock") == 0,
          f"notnull={nn_cons.get('current_stock')}")
    nn_rule = notnull(MIG_DB, "reminder_rule")
    check("G4", "repeat_policy / expire_silence_days notnull=0",
          nn_rule.get("repeat_policy") == 0 and nn_rule.get("expire_silence_days") == 0,
          f"{nn_rule.get('repeat_policy')}/{nn_rule.get('expire_silence_days')}")
    post_rules = dump(MIG_DB, "SELECT id, name, channel_id, advance_days, repeat_policy,"
                              " expire_silence_days FROM reminder_rule ORDER BY id")
    pre_ids = {r[0]: r for r in pre_rules}
    kept = all(pre_ids.get(r[0]) == r for r in post_rules if r[0] in pre_ids)
    check("G5", "既有规则行未被改动（id/name/channel/advance/deprecated 值原样保留）", kept,
          f"迁移前 {len(pre_rules)} 条 → 迁移后 {len(post_rules)} 条；原行 compare={kept}")
    tpl = dump(MIG_DB, "SELECT trigger_type, message_template FROM reminder_rule")
    dirty = [(t, re.findall(r"\{(batch_no|quantity|location|owner)\}", s or "")) for t, s in tpl
             if re.search(r"\{(batch_no|quantity|location|owner)", s or "")]
    check("G6", "旧模板已清洗（无 {batch_no}/{quantity}/{location}/{owner}）", not dirty, str(dirty or "清洁"))
    items = dump(MIG_DB, "SELECT COUNT(*), SUM(status='archived'), SUM(trigger_type='expiry')"
                         " FROM consumable")[0]
    check("G7", "历史物品行数不变且全部 archived/expiry", items == (pre_items, pre_items, pre_items),
          f"(count,archived,expiry)={items} 期望=({pre_items},{pre_items},{pre_items})")

    print("\n=== 二、迁移库上三类物品 CRUD + Excel 导入（目标：全部 code=0）===")
    env = dict(os.environ)
    env.update({"APP_ENV": "test", "DATABASE_URL": f"sqlite:///{MIG_DB.as_posix()}",
                "SEND_MIN_INTERVAL_SECONDS": "0", "LOG_DIR": str(QA_DIR / "logs")})
    srv = subprocess.Popen(
        [PYEXE, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(PORT),
         "--log-level", "warning"], cwd=str(BASE), env=env,
        stdout=(QA_DIR / "logs" / "regress_server.log").open("w", encoding="utf-8"),
        stderr=subprocess.STDOUT)
    api = Client()
    try:
        for _ in range(80):
            try:
                if api.req("GET", "/healthz")["status"] == 200:
                    break
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.4)
        login = api.req("POST", "/api/auth/login", {"username": "admin", "password": "admin123"})
        check("G8", "迁移库上 admin 可登录", (login["json"] or {}).get("code") == 0,
              f"code={(login['json'] or {}).get('code')}")

        import calendar

        mi = today.month - 1 - 6
        ly, lm = today.year + mi // 12, mi % 12 + 1
        last6 = date(ly, lm, min(today.day, calendar.monthrange(ly, lm)[1])).isoformat()

        def code(r):
            return (r["json"] or {}).get("code")

        c1 = api.req("POST", "/api/consumables", {
            "name": "RG-cycle", "category": "净水", "trigger_type": "cycle",
            "cycle_months": 6, "last_replaced_date": last6, "unit": "个"})
        cyc_id = ((c1["json"] or {}).get("data") or {}).get("id")
        check("G9", "POST 周期型物品 → code=0（R0-1）", code(c1) == 0, f"code={code(c1)} id={cyc_id}")

        c2 = api.req("POST", "/api/consumables", {
            "name": "RG-expiry", "category": "药品", "trigger_type": "expiry",
            "expiry_date": (today + timedelta(days=20)).isoformat()})
        exp_id = ((c2["json"] or {}).get("data") or {}).get("id")
        check("G10", "POST 保质期型物品 → code=0（R0-2）", code(c2) == 0, f"code={code(c2)} id={exp_id}")

        c3 = api.req("POST", "/api/consumables", {
            "name": "RG-stock", "category": "清洁", "trigger_type": "stock",
            "current_stock": 0.5, "low_stock_threshold": 1, "unit": "瓶"})
        stk_id = ((c3["json"] or {}).get("data") or {}).get("id")
        check("G11", "POST 库存型物品 → code=0", code(c3) == 0, f"code={code(c3)} id={stk_id}")

        new_due = (today + timedelta(days=14)).isoformat()
        u1 = api.req("PUT", f"/api/consumables/{cyc_id}", {
            "name": "RG-cycle", "category": "净水", "trigger_type": "cycle",
            "cycle_months": 6, "last_replaced_date": last6, "next_due_date": new_due, "unit": "个"})
        due_db = dump(MIG_DB, "SELECT next_due_date FROM consumable WHERE id=?", (cyc_id,))[0][0]
        check("G12", "PUT 周期型改期 → code=0 且 next_due_date 生效（R0-4）",
              code(u1) == 0 and due_db == new_due, f"code={code(u1)} next_due={due_db}")

        u2 = api.req("PUT", f"/api/consumables/{stk_id}", {
            "name": "RG-stock", "category": "清洁", "trigger_type": "cycle",
            "cycle_months": 3, "last_replaced_date": last6, "unit": "瓶"})
        stock_after = dump(MIG_DB, "SELECT current_stock, trigger_type FROM consumable WHERE id=?",
                           (stk_id,))[0]
        check("G13", "PUT stock→cycle 改类型 → code=0 且 current_stock 置空",
              code(u2) == 0 and stock_after[1] == "cycle" and stock_after[0] is None,
              f"code={code(u2)} (stock,type)={stock_after}")

        from openpyxl import Workbook

        wb = Workbook()
        ws = wb.active
        ws.append(["物品名称*", "分类", "提醒类型*", "上次更换日期", "周期月数", "周期天数",
                   "到期日", "当前数量", "提醒阈值", "单位", "备注"])
        ws.append(["RG-导入-cycle", "净水", "周期型", last6, 6, "", "", "", "", "个", "x"])
        ws.append(["RG-导入-expiry", "药品", "保质期型", "", "", "", (today + timedelta(days=90)).isoformat(),
                   "", "", "盒", "y"])
        ws.append(["RG-导入-stock", "清洁", "库存型", "", "", "", "", 2, 1, "包", "z"])
        import io as _io
        buf = _io.BytesIO()
        wb.save(buf)
        imp = api.req("POST", "/api/consumables/import",
                      files=("file", "rg.xlsx", buf.getvalue(),
                             "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"))
        imp_data = (imp["json"] or {}).get("data") or {}
        check("G14", "Excel 三类型混合导入 → success=3 / 无失败（R0-3）",
              code(imp) == 0 and imp_data.get("success") == 3 and not imp_data.get("failures"),
              f"code={code(imp)} success={imp_data.get('success')} fails={len(imp_data.get('failures') or [])}")

        # ---------------- 补充 B：迁移幂等重跑
        print("\n=== 三、补充 B：已到 0003 的库上再跑一次 upgrade head ===")
        rules_before = dump(MIG_DB, "SELECT COUNT(*) FROM reminder_rule")[0][0]
        res2 = alembic_upgrade(MIG_DB)
        out2 = (res2.stdout or "") + (res2.stderr or "")
        rules_after = dump(MIG_DB, "SELECT COUNT(*) FROM reminder_rule")[0][0]
        ver2 = dump(MIG_DB, "SELECT version_num FROM alembic_version")[0][0]
        check("G15", "重跑 upgrade head 无操作不报错（rc=0，版本/规则数不变）",
              res2.returncode == 0 and ver2 == "0003v03nullable" and rules_before == rules_after,
              f"rc={res2.returncode} version={ver2} rules {rules_before}→{rules_after} "
              f"尾部={(out2.strip().splitlines() or [''])[-1][:50]}")

        # ---------------- 产品待确认：expiry [30,7,1,0] 下 L1 与 L0
        print("\n=== 四、expiry advance=[30,7,1,0]：L1 与 L0 是否各发一条、不冲突不重复 ===")
        rule_exp = dump(MIG_DB, "SELECT id, advance_days FROM reminder_rule WHERE trigger_type='expiry'"
                                " ORDER BY id LIMIT 1")[0]
        a = api.req("POST", "/api/consumables", {
            "name": "RG-L1-提前1天", "category": "药品", "trigger_type": "expiry",
            "expiry_date": (today + timedelta(days=1)).isoformat()})
        b = api.req("POST", "/api/consumables", {
            "name": "RG-L0-到期当天", "category": "药品", "trigger_type": "expiry",
            "expiry_date": today.isoformat()})
        id_a = ((a["json"] or {}).get("data") or {}).get("id")
        id_b = ((b["json"] or {}).get("data") or {}).get("id")
        api.req("POST", "/api/scan/run", {"rule_id": rule_exp[0]})
        rows = dump(MIG_DB, "SELECT subject_id, trigger_level, event_kind, period_key, dedup_key,"
                            " content, status FROM notification WHERE subject_id IN (?,?)"
                            " ORDER BY subject_id, id", (id_a, id_b))
        a_rows = [r for r in rows if r[0] == id_a]
        b_rows = [r for r in rows if r[0] == id_b]
        check("G16", "到期前 1 天物品只发 1 条且为 L1",
              len(a_rows) == 1 and a_rows[0][1] == 1 and a_rows[0][2] == "level",
              f"{[(r[1], r[2]) for r in a_rows]}")
        check("G17", "到期当天物品只发 1 条且为 L0",
              len(b_rows) == 1 and b_rows[0][1] == 0 and b_rows[0][2] == "level",
              f"{[(r[1], r[2]) for r in b_rows]}")
        check("G18", "L1 / L0 是两条独立通知（period_key 与 dedup_key 均不同，互不吞并）",
              len({a_rows[0][3], b_rows[0][3]}) == 2 and a_rows[0][4] != b_rows[0][4],
              f"period={a_rows[0][3]} vs {b_rows[0][3]}")
        before = len(rows)
        api.req("POST", "/api/scan/run", {"rule_id": rule_exp[0]})
        after = dump(MIG_DB, "SELECT COUNT(*) FROM notification WHERE subject_id IN (?,?)",
                     (id_a, id_b))[0][0]
        check("G19", "同日重跑扫描：L1/L0 均不重复推送", after == before, f"{before}→{after}")
        check("G20", "两条文案可区分（含各自剩余天数）",
              "还剩 1 天" in (a_rows[0][5] or "") and "还剩 0 天" in (b_rows[0][5] or ""),
              f"A={(a_rows[0][5] or '')[:32]}… / B={(b_rows[0][5] or '')[:32]}…")
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=10)
        except subprocess.TimeoutExpired:
            srv.kill()

    # ---------------- 补充 A：0003 自检是否真会 raise（打补丁模拟 alter 未生效）
    print("\n=== 五、补充 A：0003 自检可达性（故意跳过当前列放宽，看是否 raise）===")
    probe_dir = QA_DIR / "alembic_probe"
    if probe_dir.exists():
        shutil.rmtree(probe_dir)
    shutil.copytree(BASE / "alembic", probe_dir,
                    ignore=shutil.ignore_patterns("__pycache__"))
    mig_file = probe_dir / "versions" / "0003_v03_nullable_align.py"
    src = mig_file.read_text(encoding="utf-8")
    target = ('        with op.batch_alter_table("consumable") as batch:\n'
              '            batch.alter_column(\n'
              '                "current_stock",\n'
              '                existing_type=sa.Numeric(12, 2),\n'
              '                existing_nullable=False,\n'
              '                nullable=True,\n'
              '            )\n')
    if target not in src:
        check("G21", "0003 自检可达性（探针打补丁）", False, "模板未匹配，无法构造探针")
    else:
        mig_file.write_text(src.replace(target, "        pass  # QA 探针：故意不放宽\n"),
                            encoding="utf-8")
        ini = QA_DIR / "alembic_probe.ini"
        ini.write_text("[alembic]\nscript_location = qa/alembic_probe\nprepend_sys_path = .\n",
                       encoding="utf-8")
        for suffix in ("-wal", "-shm"):
            p = Path(str(PROBE_DB) + suffix)
            if p.exists():
                p.unlink()
        if PROBE_DB.exists():
            PROBE_DB.unlink()
        shutil.copy2(MIG_SRC, PROBE_DB)
        res3 = alembic_upgrade(PROBE_DB, ini=str(QA_DIR / "alembic_probe.ini"))
        out3 = (res3.stdout or "") + (res3.stderr or "")
        (QA_DIR / "regress_probe.log").write_text(out3, encoding="utf-8")
        raised = "0003 自检失败" in out3
        probe_ver = dump(PROBE_DB, "SELECT version_num FROM alembic_version")[0][0]
        check("G21", "自检是真代码：alter 未生效时 raise 使迁移失败（非死代码）",
              res3.returncode != 0 and raised,
              f"rc={res3.returncode} 命中自检报错={raised}")
        tables = [r[0] for r in dump(PROBE_DB, "SELECT name FROM sqlite_master WHERE type='table'")]
        check("G22", "自检失败后整体回滚：不会停在 0003，也无残留中间表",
              probe_ver in ("b6f26d5c77c1", "0002v03family")
              and "consumable__fix" not in tables,
              f"version={probe_ver} 残留中间表={'consumable__fix' in tables}")

    failed = [r for r in ROWS if not r[2]]
    summary = [f"定向回归 {len(ROWS)} 项：PASS {len(ROWS) - len(failed)}，FAIL {len(failed)}"]
    for pid, title, _, detail in failed:
        summary.append(f"  FAIL {pid} {title} | {detail}")
    (QA_DIR / "regress_round2.txt").write_text(
        "\n".join(f"{'PASS' if ok else 'FAIL'}\t{pid}\t{title}\t{detail}"
                  for pid, title, ok, detail in ROWS) + "\n\n" + "\n".join(summary) + "\n",
        encoding="utf-8")
    print("\n" + "\n".join(summary))
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
