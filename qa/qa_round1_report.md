# QA 独立验证报告 — 三卡口径改造（v0.3）

日期：2026-11-18 · 验证人：Edward（QA）· 结论：**路由判定 = NoOne（全部通过）**

## 环境与方法
- 全部使用独立库（pytest 临时库 / qa/qa_audit.db / qa/qa_live.db），未改动 data/app.db 与 app/、tests/。
- 页面验证真实起 uvicorn（127.0.0.1:8031，显式 env DATABASE_URL=qa/qa_live.db）。
- 旧口径由 QA 独立推导（与 compute_item_status 同款逻辑：cycle 看 next_due_date / expiry 看
  expiry_date；dl<=0 该换 / 1..7 快到期 / 低库存补货），不复用工程师结论。

## 验证点结果（6/6 PASS）
1. 并集等价（P1）：12+3 条数据集（周期型 超9/超5/今天/剩3/剩7/剩8，保质期型同梯度，库存型 低2/充足1，
   归档1）。new due∪soon∪stock == 旧口径全集（逐 ID，双向往返差集均为空）；旧 due 卡 ⊆ 新并集、
   旧 soon 卡 ⊆ 新并集；**周期剩8天 / 保质剩8天 新旧两边都不出现**；all tab = 全部非归档、归档不进任何卡。
   ✅ PASS
2. 互斥（P2）：due∩soon / due∩stock / soon∩stock 均为空；四个 view 集合大小 == SQL total，无重复行。✅ PASS
3. 排序（P3）：due=[超9,超5,今天,剩3,剩7]（超期降序→剩余升序）、soon=[超6,超2,今天,剩3,剩7]；
   stock 按 current_stock 升序（口径不变）。✅ PASS
4. 页面（P4，真实 uvicorn）：首页副标题「周期型物品/保质期型物品」、stock 空态「库存充足 👍」、
   「查看全部」tab 链接正确；pending tab=due/soon/stock/all 页面条目集合 == /api/pending/list 全部一致
   （all 含剩8天物品，属清单全量设计）；pending 空态文案正确。✅ PASS
5. 回归（P5）：pytest **92 passed**（含改期/幂等/归档等老语义用例）；smoke_v03.py **6/6**；
   verify_pages_v03.py **44/44**（改期二次确认、双击幂等、归档不进首页三项抽查均 PASS）。✅ PASS
6. 聚合消息（P6）：engine/renderer.py 聚合模板渲染 8 条混合 subjects →
   该换了 3 / 快到期 2 / 该补货 1 = compute_item_status 扫描命中统计，与首页三卡口径无耦合，
   renderer 未被本次改动误伤。✅ PASS

## QA 脚本自修记录（第一轮内，未动 app/tests）
- qa_round1_service.py 探针断言两处（旧口径快照时机、混合行前提错误）；
- qa_round1_live.py API 路径 /api/pending/list、端口。
- 事故披露：首轮起服时 uvicorn 未继承 DATABASE_URL 曾短暂连到 data/app.db，
  仅只读 GET + 1 条登录 session 写入，未改任何业务数据；随后以显式 env + 隔离库重跑。

## 遗留观察（非阻断）
- stock 卡排序为 current_stock 升序，与「缺口升序」在阈值不同时有分歧（如 5/10 排在 8/10 前）。
  因口径要求「库存型不变」，判定为维持原状；若产品要严格缺口序需另立需求。
- 附带探针确认：遗留混合行（cycle 带 stale expiry_date）新旧口径行为一致，并集等价对脏数据也成立。

## 上线建议
无阻断项，可上线。建议保留 qa/qa_round1_service.py、qa_round1_live.py、qa_round1_renderer.py
作为口径回归脚本（需先跑 qa_seed_live.py 再起服）。
