# 我家的用品管家（consumables-reminder）

把"什么时候该换 / 该买"从人脑和便利贴里搬到系统里：净水器滤芯快到 6 个月、食用油快过保质期、
洗衣液只剩半瓶——系统提前推送到微信（PushPlus 主 / WxPusher 备，Mock 通道供演示），
**点一下「已更换」自动重新计时进入下一轮**，循环往复。

技术栈：Python 3.11+ / FastAPI + SQLAlchemy 2.0（SQLite WAL，可迁 MySQL）/ APScheduler + 三层补扫 /
Jinja2 + Tailwind + htmx / openpyxl / NSSM Windows 服务。

## 三类提醒

| 类型 | 适用 | 提醒逻辑 | 一键处理 |
|---|---|---|---|
| 周期型 cycle | 滤芯、牙刷头、滤网 | 上次更换日 + 周期 = 下次到期日；提前 7/3/0 天提醒；**逾期每 2 天追一次**（上限 60 天） | 已更换 → 重新计时 |
| 保质期型 expiry | 食品、药品、化妆品 | 到期前 30/7/0 天提醒；过期后只提醒一次 | 已用完 / 已丢弃 → 归档 |
| 库存型 stock | 洗衣液、纸巾、米 | 数量 ≤ 阈值即提醒（同轮次只发一次） | 已补货 → 数量恢复 |

状态标签（颜色固定）：`还剩 N 天`（黄）/ `今天该换`（红）/ `已超 N 天`（红）/ `库存 N`（橙）。

首页三卡（**按提醒类型划分**，卡内保留完整紧迫度梯度）：
**该换了** = 周期型 7 天内到期（含还剩N天/今天该换/已超期）· **快到期** = 保质期型 7 天内到期
（含还剩N天/今天/已过期"已超 N 天"）· **该补货** = 库存型数量 ≤ 阈值。卡内排序：已超期/已过期
在前（按超期天数降序），其余按剩余天数升序；该补货按缺口升序。

## 快速启动

```bash
cd /d D:\WorkSpaces\workbuddy\consumables-reminder

python -m venv .venv
.venv\Scripts\pip install -r requirements.txt

copy .env.example .env            REM 改 APP_SECRET_KEY / CONFIG_ENCRYPT_KEY
.venv\Scripts\python -m alembic upgrade head
.venv\Scripts\python scripts\create_admin.py --username admin --password admin123 --role admin

.venv\Scripts\python app\main.py  REM 生产入口（含调度线程，无 reload）
```

浏览器打开 `http://localhost:8000` → 登录（admin / admin123，**上线前务必改密**）。

## 五步跑通全链路（Mock 通道，无需真实 token）

1. 通道页 → 新建 Mock 通道。
2. 物品清单 → 添加物品 → 选"周期型" → 上次更换日期 + 6 个月 → 保存（系统自动算下次到期日）。
3. 提醒规则 → 用内置"周期型默认（7/3/0 追提醒）"或新建一条绑定 Mock 通道。
4. 管理员手动触发扫描：`POST /api/scan/run`（或重启服务由启动补扫 catchup 兜底）。
5. 首页三卡出现该物品 → 点「已更换」填今天 → **下次到期立即推进 6 个月**，旧轮次不再提醒。

命令行等价演练（独立库，不碰 data/app.db）：

```bash
.venv\Scripts\python scripts\smoke_v03.py           # 扫描→提醒→一键更换→重新计时→旧轮次不再提醒
.venv\Scripts\python scripts\verify_pages_v03.py    # 10 组页面/接口自检（44 项）
.venv\Scripts\python scripts\check_schema_drift.py  # 库结构与模型 metadata 逐列比对（0 漂移才算干净）
.venv\Scripts\python scripts\accept_0003_migrated.py # 真实库副本上验收：迁移幂等→三类可建→扫描→已更换→新轮次
```

## 角色与账号

| 角色 | 权限 |
|---|---|
| admin（管理员） | 全部：物品增删改、规则/通道、扫描触发、失败重发、**家庭成员账号管理** |
| operator（家庭成员） | 物品增删改、一键处理、导入导出、规则与通道只读 |

每人一个账号（`/members` 页由管理员新增 / 重置密码 / 停用）：所有"已更换 / 已补货"都记在
`replacement_log.operator` 上，可以追溯到是谁换的。停用代替删除，历史留痕保留。

## 每日额度护栏

`CHANNEL_DAILY_BUDGET`（默认 100）为单通道每日发送预算，可用 `CHANNEL_DAILY_BUDGET_<通道ID>` 覆盖。
执行器发送前统计该通道当日（上海自然日）success 条数：

- 达预算 **80%** → 强制聚合（合并成 1 条汇总）；
- 达 **100%** → 不再发送，剩余通知标记 `batch_ref=budget_fallback` 保持待发，次日补发或手动重发；
- **发送前轮次复核**：用户刚点过"已更换"时，旧轮次 pending 一律置 `status=canceled`（不发、不计失败率），
  避免"刚换完就收到该换了"。

## Excel 导入导出

- 模板下载：清单页"下载模板"（sheet `物品导入` + `填表说明`，含三类型示例行）。
- 按类型分列：周期型填「上次更换日期 + 周期月数/天数」；保质期型填「到期日」；库存型填「当前数量 + 提醒阈值 + 单位」。
- 任一行校验失败 → **整批回滚**（不写入任何数据），返回行级失败原因；日期兼容
  `2026-3-1 / 2026/3/1 / 2026年3月1日 / Excel 日期单元格`；上限 5MB / 10000 行。
- 导出：追加「状态标签 / 剩余天数 / 已超天数 / 归档状态」列。
- 退役字段（批次号、供应商、存放地点、SKU、规格、责任人）已从表结构、表单、筛选、模板占位符中移除。

## v0.2 → v0.3 迁移

```bash
copy data\app.db data\app.db.bak_%DATE%     REM 先备份
.venv\Scripts\python -m alembic upgrade head
.venv\Scripts\python scripts\migrate_v02_to_v03.py   REM 备份退役列到 xlsx + 模板清洗 + 补默认规则 + 自检
```

迁移脚本链：`0002`（建新列/删退役列/建 replacement_log/回填归档/补默认规则）+ `0003`（把 v0.2 遗留的
`consumable.current_stock`、`reminder_rule.repeat_policy/expire_silence_days` 的 NOT NULL 放宽为可空，
与 v0.3 模型对齐——否则迁移库上新增周期型/保质期型物品会撞 `NOT NULL constraint failed`）。

迁移口径：退役列先落 `consumable_v02_bak` 再 `batch_alter_table` 删除；历史行（原公司仓库数据）
一律 `status='archived'` + `trigger_type='expiry'`，只读归档、不参与提醒、首页不展示（清单页"历史归档"可查）；
默认规则按类型补齐三套。迁移末尾自动打印三条自检（`replacement_log` 行数 / 物品状态分布 / 索引清单）。

## 部署为 Windows 服务（NSSM）

```bat
REM 以管理员运行（nssm.exe 放到项目根或 PATH）
nssm_install.bat
```

开机自启 + 崩溃自动重启 + 日志落 `logs\nssm_*.log`。备选：任务计划程序开机启动
`.venv\Scripts\pythonw app\main.py`。

## 部署到 Linux 服务器（systemd）

以下以 Ubuntu/Debian、Python 3.11、部署目录 `/opt/consumables-reminder` 为例。

### 1. 准备用户与目录

```bash
sudo apt update
sudo apt install -y python3.11 python3.11-venv python3-pip git curl nano

sudo useradd -r -m -d /opt/consumables-reminder -s /usr/sbin/nologin consumables
sudo git clone <仓库地址> /opt/consumables-reminder
cd /opt/consumables-reminder
sudo mkdir -p data logs
sudo chown -R consumables:consumables /opt/consumables-reminder
```

> 生产环境建议用专用用户运行；`data/`（SQLite 库）和 `logs/`（应用日志）必须可写。

### 2. 安装依赖并初始化

```bash
sudo -u consumables python3.11 -m venv .venv
sudo -u consumables .venv/bin/pip install -r requirements.txt

sudo -u consumables cp .env.example .env
sudo -u consumables nano .env
# 必改：APP_SECRET_KEY / CONFIG_ENCRYPT_KEY；按需改 APP_PORT、DATABASE_URL、通道 token

sudo -u consumables .venv/bin/python -m alembic upgrade head
sudo -u consumables .venv/bin/python scripts/create_admin.py --username admin --password admin123 --role admin
```

`.env` 由 `app/config.py` 从项目根目录读取，无需在 systemd 里另配环境变量。默认库为
`sqlite:///data/app.db`（相对项目根解析）；若改 MySQL，先建库并改 `DATABASE_URL`。

### 3. 前台验证

```bash
cd /opt/consumables-reminder
sudo -u consumables .venv/bin/python app/main.py
curl http://127.0.0.1:8000/healthz
```

看到 `{"code":0,...,"message":"ok"}` 即可停止（`Ctrl+C`）。

### 4. 注册 systemd 服务

创建 `/etc/systemd/system/consumables-reminder.service`：

```ini
[Unit]
Description=Consumables Reminder
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=consumables
Group=consumables
WorkingDirectory=/opt/consumables-reminder
ExecStart=/opt/consumables-reminder/.venv/bin/python app/main.py
Restart=always
RestartSec=5
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
```

启用并查看状态：

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now consumables-reminder
sudo systemctl status consumables-reminder
curl http://127.0.0.1:8000/healthz
```

应用自身按天滚动写 `logs/app.log`；stdout 日志可用
`journalctl -u consumables-reminder -f` 查看。开机自启 + 崩溃自动重启已由 `Restart=always` 提供。

### 5. 防火墙与访问

```bash
sudo ufw allow 8000/tcp     # 仅局域网使用时按实际网卡/来源限制
```

浏览器打开 `http://服务器IP:8000` → 登录（admin / admin123，**上线后立即改密**）。
公网暴露建议前置 Nginx + HTTPS，不要把 8000 直接对外开放。

### 6. 升级与备份

```bash
sudo systemctl stop consumables-reminder
cd /opt/consumables-reminder

sudo -u consumables cp data/app.db data/app.db.bak_$(date +%F)
sudo -u consumables git pull
sudo -u consumables .venv/bin/pip install -r requirements.txt
sudo -u consumables .venv/bin/python -m alembic upgrade head

sudo systemctl start consumables-reminder
sudo -u consumables .venv/bin/python scripts/backup_sqlite.py
```

机器时间保持同步（NTP）；业务日期仍以 `.env` 的 `APP_TIMEZONE`（默认 `Asia/Shanghai`）为准，
不受服务器系统时区影响。

## 部署到 Docker

仓库已提供 `Dockerfile`、`.dockerignore`、`docker-entrypoint.sh` 和 `docker-compose.yml`。
以下假设服务器已安装 Docker 与 Docker Compose v2，并在 `docker-compose.yml` 所在目录执行。

> 项目包含 APScheduler 后台线程且默认用 SQLite，按**单容器单副本**运行，不要扩多个副本。

### 1. 准备目录与环境变量

```bash
mkdir -p data logs
```

在 `docker-compose.yml` 同目录创建 `.env`，仅用于 Compose 变量替换（被 `.dockerignore` 排除，不会进入镜像）：

```bash
cat > .env <<'EOF'
APP_SECRET_KEY=改成你自己的32字节密钥
CONFIG_ENCRYPT_KEY=改成你自己的Fernet密钥
PUSHPLUS_TOKEN=
WXPUSHER_APP_TOKEN=
EOF
```

容器内的配置通过 `docker-compose.yml` 的 `environment` 注入；`data/`（数据库）和 `logs/`（日志）
通过 bind mount 持久化到宿主机。

### 2. 构建并启动

```bash
docker compose build
docker compose up -d
```

容器入口脚本会自动执行 `alembic upgrade head`，启动后应用自身还会通过 `init_db()` 建缺失的表。
首次启动后手动创建管理员（当前代码不会自动创建）：

```bash
docker compose exec app python scripts/create_admin.py --username admin --password admin123 --role admin
curl http://127.0.0.1:8000/healthz
```

看到 `{"code":0,...,"message":"ok"}` 即正常。浏览器打开 `http://服务器IP:8000`，登录后立即改密。

### 3. 日常运维

```bash
docker compose logs -f app
docker compose restart app
docker compose exec app python -m alembic upgrade head
docker compose exec app python scripts/backup_sqlite.py
docker compose down          # 停止并删除容器，但保留 ./data 与 ./logs
```

**不要**执行 `docker compose down -v`，避免误删数据卷；升级或重启时保留 `./data`、`./logs` 和 `.env`。
备份文件写在容器内 `/app/data/backup/`，对应宿主机 `./data/backup/`，保留 30 天。

### 4. 升级程序且不丢数据

```bash
docker compose exec app python scripts/backup_sqlite.py

git pull
docker compose build
docker compose up -d

docker compose exec app python -m alembic upgrade head
curl http://127.0.0.1:8000/healthz
```

如果新增功能改了表结构，务必在开发时新增 Alembic revision 并提交到 Git；只靠启动时的
`Base.metadata.create_all()` 不会给已有表加字段。公网访问建议前置 Nginx + HTTPS，
不要把 8000 端口直接对公网开放。

## 备份

```bash
.venv\Scripts\python scripts\backup_sqlite.py        # VACUUM INTO 在线备份，保留 30 天
```

## 迁移 MySQL（后续上云）

1. MySQL 建库（utf8mb4 / innodb），`.env` 改 `DATABASE_URL=mysql+pymysql://...`
2. `alembic upgrade head` 空库重放（同一份迁移：SQLite 走 batch，MySQL 走普通 ALTER）
3. `python scripts\migrate_sqlite_to_mysql.py --target mysql+pymysql://... [--drop]`
4. 对账 + 重跑当日扫描验证去重（预期新增通知 = 0）

## 排障

### 1. 点了「已更换」，为什么又收到"该换了"？

按顺序排查：

1. **是不是改期了？** 编辑页改「提醒类型 / 下次到期日 / 上次更换日」会弹确认框——改期 = 新轮次，
   之后可能再次收到提醒（这是设计行为，不是重复推送）。
2. **是不是没点到？** 清单/首页每条都有一键按钮；点完 `replacement_log` 会多一条，历史页可见。
   双击/网络重试只会产生一条（唯一索引 `(subject_id, action, handled_date)` 幂等）。
3. **提醒记录页看 `period_key`**：`c:2027-05-17` 这种就是轮次锚点。旧轮次 `c:2026-11-24` 的记录还在是正常的（历史留痕），
   但它不会再发新提醒。
4. 若出现 `status=已取消`：说明发送前复核发现轮次已变（你正好在这条 pending 排队时点了更换），系统主动不发。

### 2. 消息没收到？

1. **提醒记录页**查状态：
   - `失败`：`[network]` 查内网出公网；`[config_error]` token/群组失效（通道页"测试连通"）；`[invalid_content]` 内容超长或触发审核；`[rate_limited]` 平台限流，等自动重试（1m/5m/15m）。
   - `待发(额度顺延)` → 当日通道额度已用完，次日补发或手动重发。
   - `已取消` → 轮次已变，属正常。
   - **记录不存在** → 没命中：规则是否启用、范围/类别是否匹配、提前天数是否包含今天；追提醒只在
     `已超天数 ÷ 间隔` 整除当天产出（漏扫顺延，不补发），超过上限（默认 60 天）不再推。
2. **公众号侧**：接收人是否仍关注、是否仍在群组/主题内。
3. 通道页"测试连通"先验 token 与目标编码。

### 3. 扫描没跑？

1. 规则页看"下次扫描时间"；`GET /api/scan/runs` 查当日水位（无记录 → 服务是否存活；`failed` → 看 error_detail）。
2. 补扫：重启服务（启动 catchup）或管理员 `POST /api/scan/run`。
3. 三层保障：`scan_run` 按天幂等水位 + 启动补扫 + 每 5 分钟自检，最坏延迟约 10 分钟，不会漏天。

### 4. 时区错了？

1. `.env` 的 `APP_TIMEZONE`（默认 Asia/Shanghai）；代码显式 zoneinfo，Windows 系统时区不影响业务逻辑。
2. `next_due_date / expiry_date / handled_date / scan_date` 为上海自然日；`created_at / sent_at` 为 UTC（差 8 小时正常）。
3. 状态标签与剩余天数永远现算（`compute_item_status()`），不落冗余列，不会变脏。

### 5. 更换后没重置？

1. 确认物品是**周期型**：只有周期型会出现"下次到期日"；保质期型点「已用完/已丢弃」是归档，不回填日期。
2. 处理日期可改：填**过去的日期**（补记上周换的）会按那天重算，不是按今天。
3. 处理日志与轮次是一体的：`replacement_log` 里有记录 → `next_due_date` 一定已推进；
   若两者不一致，说明有人手工改过日期（改期二次确认会提示"可能再次收到提醒"）。

## 关键约定（给维护者）

- 时间统一走 `app/utils/timeutil.py`（`now_utc()/today_shanghai()/compute_item_status()`），全代码禁裸 `datetime.now()`。
- 去重公式（v1.2 §2）：`period_key` = `c:<下次到期日>` / `e:<到期日>` / `s:<上次补货日|init>`；
  `event_part` = `L{级别}` 或 `F{追提醒序号}`；`dedup_key = sha1(subject_type|subject_id|period_key|event_part|rule_id)`。
  **同轮同级只发一次；换轮次后所有级别重新可发。**
- 幂等两阶段：先 INSERT notification(status=pending)（唯一索引冲突=已处理跳过），再发送；send 失败只改状态不回滚。
- 表名 `consumable` 与 `subject_type='consumable'` **不可改名**（改名会让历史去重键与规则全部失效）。
- 可插拔扩展点：`app/channels/` 加 Channel + `@register_channel`；`app/engine/triggers/` 加 Trigger + `@register_trigger`；
  `app/engine/adapters/` 加 SubjectAdapter + `@register_subject`。
- 通知记录默认保留 365 天（`NOTIFICATION_RETENTION_DAYS`），每日 03:30 自动清理。

## 测试

```bash
.venv\Scripts\python -m pytest tests\ -v
```

覆盖：三类型 Trigger 求值与边界、轮次去重（同轮重跑 0 新增 / 换轮次可再发 / 追提醒批次递增 / 超 60 天停发）、
一键处理幂等（双击只一条日志且不重复计时）、提前更换与补记历史日期、库存补货解除提醒、保质期型归档后不再扫描、
**发送前 period_key 复核（旧 pending 置 canceled 而非误发）**、Excel 按类型校验与整批回滚、
**v0.2→v0.3 迁移演练（老数据全 archived + 退役列删除 + 新表新索引）**。测试用假时钟注入 + Mock 通道，无需 token 与网络。
