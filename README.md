# 谱扬 · 公益旧光盘标签反印和只读备份校勘

潮桥社区影像室由一位档案主管和三名归档志愿者维护。以往在 `潮桥旧盘卡片.csv` 写盘号、标签照片和授权，把读回摘要留在另一份登记里。反印标签、同色不同盘与错配授权会使备份出库记录失真。谱扬比对合成光学指纹、实物盘环、归档许可与独立声明的摘要，向档案接收方签发绑定读回内容的清单。演示仅存合成特征、摘要和凭证号。

## 启动

```bash
cp .env.example .env
docker compose up -d --build --wait
docker compose exec -T backend python -m scripts.seed_demo
docker compose port gateway 80
```

Nginx、FastAPI、Python worker、PostgreSQL、Redis 五服务。宿主端口见 `.env.example`。API 定义在 `/openapi.json`。本地安装后端依赖，配置 `PROJECT_ID`、`DATABASE_URL`、`REDIS_URL`、`JWT_SECRET`，再启动 `uvicorn main:app` 与 `python -m core.queue_worker`。业务在 `backend/domain/`，约束在 `backend/migrations/`。MIT License。

主管 `admin / admin-wangxu-demo` 登记授权、独立签清单。志愿者 `operator / operator-wangxu-demo` 录光学标签、反面实物及只读回执。观察员 `viewer / viewer-wangxu-demo` 查询。访问领域接口前从 `/auth/login` 获取 JWT。seed 提供三张合成光盘及三种许可。

## 当班

1. 08:45 查 `DISC-TIDE` 的许可、标签原型及声明摘要。
2. 09:00 登反印图样的感知哈希和六个测量地标。
3. 09:15 运行只比对标记的近邻校勘，区分正/反与同色异盘。
4. 09:30 核验盘面背面 `RING-TIDE` 实物号。
5. 10:00 录离线只读回执及确切摘要。没有反面、标签不匹配、不可归档许可、或摘要错时拒绝。
6. 10:30 由独立主管签发绑定实物和摘要的清单。
7. 10:45 观察者复核签单指纹。

64 位汉明距离占 65%，六地标平均差占 35%，比较每盘原型和镜像，接受距离不超 0.20 且最佳与次佳至少相差 0.055。镜像行反转并逆序到位，枚举 `face`/`mirrored` 对应 `label_metric.py` 和模型迁移。授权枚举在 `catalog.py`。SHA-256 精确匹配独立于光学近似，仅当读回和许可证据齐全才签。

## 基金月度片目额度结清（归档签单入口）

基金按月核片目额度。旧盘常有多份同片实物与修复版，旧口径按签出份数报，月底用量总比片目单多出一截。`040_quota_settlement.sql` 起在既有归档签单（`archive_manifests`）之上增加月度结清层，业务代码在 `backend/domain/settlement.py`、路由在 `backend/domain/settlement_routes.py`，口径常量在 `backend/domain/quota_policy.py`。

**固定口径（一次性定死，沿用到结账）**：修复版一律按**基金摘要**归属到 `film_catalog_titles` 的基金片目（`fund_summary_sha`）；捐赠方作品 `donor_works` 只记录捐赠来源、捐赠方标题与作品摘要，并作为签单行的来源凭据快照保留，不另立片目额度。该口径是模块常量 `RESTORATION_POLICY = "fund_summary"`，不提供按单切换；修复版行若通过 `donor_works.catalog_code` 链接到基金片目，签单填写的片目归属必须与之相同，否则 409。

**占用规则**：每份签出实物仍绑定它自己的归档清单，清单 1:1 给出盘环 `physical_ring`、标签光学链（`label_inspections`/`label_predictions`/反面见证）和只读回执（`immutable_readbacks.device_receipt` 与精确 `observed_sha`）；录入与核对时都会重验这条证据链。额度占用键为 `(period_month, catalog_code, observed_sha)`——同一业务月、同一片目下读回摘要相同的多份实物只生成一条 `quota_charges`，占**一个**片目额度，合并份数记入 `copy_count`，逐行凭据只追加在 `quota_charge_occurrences`。

**月份与留痕**：`period_month`（`YYYY-MM`）是业务归属月，与 `received_at` 到达时间解耦；晚到的核对记录仍写入原月份（月报 `late_order_count` 按到达月晚于归属月统计），绝不并入当月。`POST /quota/months/{month}/close` 每结一次追加一版 `settlement_closings`（版本号递增、带整份月报与 `basis_sha` 依据哈希）；晚到记录补入后再次结账生成新版本，旧版本及其当时用量原样可查（`GET .../closings/{version}`），任何代码路径都不更新或删除结账证书。

**幂等**：签单带 `idempotency_key`（同键同内容重放返回原单 200，同键不同内容 409），外部核对记录可用 `source_record_id` 去重；`POST /checkout-orders/{code}/reconcile` 对已核对单直接返回存档报告（`replayed=true`），行级 `line_id` 唯一约束兜底，重试、补交、重复导入都不会重复占额度。开放月份且 `enforce_quota=true` 时，核对在月份行锁内精确计算新增占用，超过 `quota_units` 返回 409 且整笔回滚（签单仍为 `registered`，调额后可重试）；已结账月份允许晚到证据入账，月报以 `over_quota` 标出例外。

**接口**（除登录外均需 JWT；查询任意角色，签单录入/核对为 `operator`/`admin`，片目、额度配置与结账为 `admin`）：

| 方法与路径 | 作用 |
| --- | --- |
| `POST/GET /catalog-titles`（别名 `/catalogs`） | 登记/查询基金片目（基金摘要） |
| `POST/GET /donor-works` | 登记/查询捐赠方作品（可链接基金片目） |
| `PUT /quota/months/{month}`（别名 `/quota/{month}`） | 配置月度额度 `quota_units` 与片目单 `titles` |
| `GET /quota/months`、`GET /quota/months/{month}`（别名 `/quota/{month}`） | 月份列表 / 结清月报（按片目汇总、去重节省、晚到数、额度余量、费用台账） |
| `GET /quota/months/{month}/plan` | 当月片目单 |
| `POST /quota/months/{month}/close`（别名 `/quota/{month}/close`） | 追加一版不可覆盖的结账证书 |
| `GET /quota/months/{month}/closings[/{version}]` | 列出版本 / 取某版当时依据 |
| `POST/GET /checkout-orders`（别名 `/sign-orders`） | 录入签单清单（每行 `manifest_code`+`catalog_code`，修复版带 `donor_work_code`/`restored`）/列表 |
| `GET /checkout-orders/{code}`（别名 `/sign-orders/{code}`） | 签单、清单行证据快照与核对报告 |
| `POST /checkout-orders/{code}/reconcile`（别名 `/sign-orders/{code}/reconcile`） | 核对并占用额度（幂等） |
| `POST /checkout-orders/reconcile-batch`（别名 `/sign-orders/reconcile-batch`） | 批量核对，逐单事务隔离并返回 p90/最大耗时 |

请求字段同时接受规范名与短名别名（`month`/`items`/`catalog_id`/`manifest_id`/`quota`/`plan` 等）；`domain/quota.py`、`domain/checkout.py` 为服务层兼容导入名。种子（`scripts.seed_demo`）已带三张基金片目、一件链接到 `CAT-RESTORE-01` 的修复版捐赠作品和 `2026-12` 额度片目单（不放用量，避免干扰核对）。

**验证**：`backend/tests/` 下 15 个 pytest 用例覆盖同摘要去重、跨单合并、每份实物独立盘环/标签/回执、幂等重放与重试、外部记录去重、晚到归原月与结账版本不可变、额度闸门、基金摘要口径、证据缺失/受限许可拒绝、RBAC/真实登录和 300 单性能。本地 PostgreSQL 15 实测 300 份签单逐个核对：p50≈17ms、p90≈29ms、max≈97ms，300/300 在 2.5 秒内（要求为九成 ≤2.5s）。运行：

```bash
cd backend
DATABASE_URL=postgresql://wangxu:wangxu-local-only@localhost:18157/wangxu \
REDIS_URL=redis://localhost:6379/0 PROJECT_ID=wangxu-0078 \
JWT_SECRET=local-test-secret-key-at-least-32-chars-0123456789 \
python -m pytest tests/ -q
```

## 目录结构

```text
├── backend/                 FastAPI 应用、业务处理和后台任务
│   ├── main.py              应用入口，注册 API 路由并在启动时执行数据库迁移
│   ├── Dockerfile           构建 API 和 worker 共用的 Python 镜像
│   ├── requirements.txt     Python 依赖清单
│   ├── core/                运行配置、权限、数据库、审计与任务队列
│   │   ├── config.py        读取数据库、Redis 和应用运行配置
│   │   ├── auth_routes.py   登录和身份查询接口
│   │   ├── jobs.py          后台任务入队与状态查询
│   │   └── queue_worker.py  从 PostgreSQL 取任务，执行后记录结果并更新 Redis 心跳
│   ├── domain/              旧盘馆藏、光学标签比对、读回核验、备份清单与基金额度结清
│   │   ├── routes.py        业务 API 的路由入口
│   │   ├── catalog.py       登记旧光盘实物、标签及归档资料
│   │   ├── label_metric.py  比较光盘标签的合成光学指纹
│   │   ├── readbacks.py     核对只读备份的读回摘要
│   │   ├── manifests.py     生成绑定物理盘、授权和读回摘要的归档清单
│   │   ├── quota_policy.py  修复版归属口径常量（固定基金摘要，沿用到结账）
│   │   ├── settlement.py    片目/捐赠方作品、月度额度、签单核对去重与结账版本
│   │   ├── settlement_routes.py  额度结清与归档签单 HTTP 入口（含 /sign-orders 别名）
│   │   ├── quota.py、checkout.py  服务层兼容导入名
│   │   ├── tasks.py         为 worker 注册本项目的异步任务
│   │   └── seed.py          准备业务演示数据与额度片目主数据
│   ├── migrations/          按编号执行的 PostgreSQL 迁移，覆盖旧盘入库、标签核查、归档清单与额度结清
│   │   ├── 001_core.sql     创建账号、审计事件和任务队列表
│   │   └── 040_quota_settlement.sql  片目、捐赠作品、月度额度、签单、占用台账与结账证书
│   ├── tests/               pytest 验收用例（含 300 单 2.5 秒性能校验）
│   ├── pytest.ini           pytest 配置（pythonpath=backend）
│   └── scripts/             演示环境初始化命令
│       └── seed_demo.py     初始化演示账号并导入业务样例
├── gateway/                 Nginx 网关配置
│   └── default.conf         转发 HTTP 请求到 API，并限制登录频率
├── .env.example             本地启动所需的环境变量示例
└── docker-compose.yml       编排网关、API、worker、PostgreSQL 与 Redis
```
