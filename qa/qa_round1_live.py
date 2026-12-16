"""QA Round1 页面级审计（配合真实 uvicorn + qa/qa_live.db）。

先运行 qa_seed_live.py 建 seed，再起 uvicorn --port 8030，最后跑本脚本：
  P4 首页三卡副标题/空态文案/查看全部链接；pending 四 tab 与 /api/home/pending/list 一致。
  P6 聚合消息 due_count/soon_count/stock_count 语义未被误改。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import urllib.request

import json

BASE = "http://127.0.0.1:8031"
RESULTS: list[tuple[str, bool, str]] = []


def check(label: str, cond: bool, detail: str = "") -> None:
    RESULTS.append((label, bool(cond), detail))
    print(f"  {'PASS' if cond else 'FAIL'}  {label}" + (f"  [{detail}]" if detail else ""))


def get(path: str, cookie: str | None = None):
    req = urllib.request.Request(BASE + path)
    if cookie:
        req.add_header("Cookie", cookie)
    with urllib.request.urlopen(req) as resp:
        return resp.status, resp.read().decode("utf-8"), resp.headers


def post_json(path: str, payload: dict):
    req = urllib.request.Request(BASE + path, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req) as resp:
        body = json.loads(resp.read().decode())
        set_cookie = resp.headers.get("Set-Cookie", "")
        token = set_cookie.split(";")[0] if set_cookie else None
        return body, token


def main() -> int:
    body, token = post_json("/api/auth/login", {"username": "admin", "password": "admin123"})
    check("登录成功", body.get("code") == 0, str(body))

    # ---- P4 首页 HTML ----
    status, home_html, _ = get("/", token)
    check("GET / 200", status == 200)
    check("首页含副标题「周期型物品」", "周期型物品" in home_html)
    check("首页含副标题「保质期型物品」", "保质期型物品" in home_html)
    check("首页三卡「查看全部」链接 tab 正确",
          'href="/pending?tab=due"' in home_html and 'href="/pending?tab=soon"' in home_html
          and 'href="/pending?tab=stock"' in home_html)
    # seed：库存充足 → stock 卡空态
    check("stock 卡空态文案", "库存充足 👍" in home_html)
    check("due 卡非空（周期型物品条目可见）", "净水器滤芯" in home_html)
    check("soon 卡非空（保质期型条目可见）", "食用油" in home_html)

    # ---- P4 API summary vs HTML ----
    status, summary_raw, _ = get("/api/home/summary", token)
    summary = json.loads(summary_raw)["data"]
    cards = {c["view"]: c for c in summary["cards"]}
    check("summary 副标题字段", cards["due"]["subtitle"] == "周期型物品"
          and cards["soon"]["subtitle"] == "保质期型物品" and cards["stock"]["subtitle"] == "",
          f"{cards['due']['subtitle']}/{cards['soon']['subtitle']}/{cards['stock']['subtitle']}")
    check("首页 HTML 与 summary 三卡计数一致",
          all(f"共 {c['total']} 条" in home_html for c in cards.values()),
          str({k: c["total"] for k, c in cards.items()}))

    # ---- P4 pending 四 tab：页面条目集合 == API ----
    for tab in ("due", "soon", "stock", "all"):
        status, page_html, _ = get(f"/pending?tab={tab}", token)
        check(f"GET /pending?tab={tab} 200", status == 200)
        st, api_raw, _ = get(f"/api/pending/list?tab={tab}&size=100", token)
        api_names = [i["name"] for i in json.loads(api_raw)["data"]["items"]]
        html_names = re.findall(r'class="font-medium">([^<]+)</td>', page_html)
        check(f"tab={tab} 页面条目集合 == API", sorted(html_names) == sorted(api_names),
              f"html={sorted(html_names)} api={sorted(api_names)}")
        check(f"tab={tab} 四个 tab 均渲染", "该补货" in page_html and "全部" in page_html)

    # ---- P4 空态：due tab 空态文案（seed 后 due 有物品 → 用不存在的 tab 校验兜底映射）----
    # due/soon 有数据；另验 pending 空态在 stock tab：seed stock 充足 → 空态行
    status, stock_html, _ = get("/pending?tab=stock", token)
    check("pending stock 空态文案", "这个分组下没有待处理项" in stock_html)

    # ---- P6 聚合消息口径（engine/renderer，用 API 不可达 → 直接进程内验证见 qa_round1_renderer）----
    print("  NOTE  P6 聚合消息渲染在 qa_round1_renderer.py 进程内验证")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"\n=== QA页面级审计 {passed}/{total} PASS ===")
    if passed != total:
        for label, ok, detail in RESULTS:
            if not ok:
                print(f"  FAILED: {label} [{detail}]")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
