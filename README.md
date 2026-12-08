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
│   ├── domain/              旧盘馆藏、光学标签比对、读回核验及备份清单
│   │   ├── routes.py        业务 API 的路由入口
│   │   ├── catalog.py       登记旧光盘实物、标签及归档资料
│   │   ├── label_metric.py  比较光盘标签的合成光学指纹
│   │   ├── readbacks.py     核对只读备份的读回摘要
│   │   ├── manifests.py     生成绑定物理盘、授权和读回摘要的归档清单
│   │   ├── tasks.py         为 worker 注册本项目的异步任务
│   │   └── seed.py          准备业务演示数据
│   ├── migrations/          按编号执行的 PostgreSQL 迁移，覆盖旧盘入库、标签核查和归档清单
│   │   └── 001_core.sql     创建账号、审计事件和任务队列表
│   └── scripts/             演示环境初始化命令
│       └── seed_demo.py     初始化演示账号并导入业务样例
├── gateway/                 Nginx 网关配置
│   └── default.conf         转发 HTTP 请求到 API，并限制登录频率
├── .env.example             本地启动所需的环境变量示例
└── docker-compose.yml       编排网关、API、worker、PostgreSQL 与 Redis
```
