<div align="center">

# Ventasync ERP

**多租户跨境电商 SaaS 运营与管理控制平台**

[English](./README.md) | 简体中文

[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.135-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Vue](https://img.shields.io/badge/Vue-3.5-4FC08D?logo=vuedotjs&logoColor=white)](https://vuejs.org/)
[![TypeScript](https://img.shields.io/badge/TypeScript-5.9-3178C6?logo=typescript&logoColor=white)](https://www.typescriptlang.org/)
[![MySQL](https://img.shields.io/badge/MySQL-8.4-4479A1?logo=mysql&logoColor=white)](https://www.mysql.com/)
[![Redis](https://img.shields.io/badge/Redis-7-DC382D?logo=redis&logoColor=white)](https://redis.io/)

</div>

---

## 项目简介

**Ventasync ERP** 是一套面向跨境电商（Shopee、TikTok Shop 等）的生产级多租户 SaaS ERP 系统。项目采用 **Database-per-Tenant（一租户一库 + 平台中心库）** 架构，全库严格遵循**零外键约束**，通过独立的 **集成网关（Integration Gateway）** 解耦公网 OAuth 回调与 Webhook 验签转发，并支持共享中心托管与独立租户专享实例两种部署模式。

---

## 核心特性

### 多租户与精细化权限治理
- **平台控制面与租户生命周期**：租户创建、套餐额度校验（成员、店铺、商品/SKU 上限）、负责人邀请，以及单一全局账号加入多租户切换访问。
- **细粒度 RBAC 与数据隔离**：自定义角色、店铺与库存地点数据范围控制、敏感字段权限隔离（如 `catalog.cost.read` 成本列隔离）、租户内独立递增值班成员编号及字段级操作审计日志。
- **双模式运行时**：支持中心多租户模式（`center`）与严格单租户独立部署模式（`tenant`），支持租户平滑迁移与调度白名单控制。

### 商品中心、库存账本与多云存储
- **SPU–SKU 商品中心**：中英文商品资料、供应商/品牌/分类/标签/包材基础字典、尺寸包装规格、SKU 多别名映射（贯通 TikTok 商品、订单与库存识别），以及三类成本/重量与销售状态汇总。
- **库存账本**：分仓库存余额、版本并发校验与不可变库存流水记录。
- **多云对象存储统一适配**：平台后台统一管理阿里云 OSS、腾讯云 COS、华为云 OBS、AWS S3 及 S3 兼容存储，支持连接测试、默认切换、密文保存与 CDN/长期公网域名绑定。

### 跨境渠道集成与独立集成网关
- **Shopee / TikTok Shop**：可复制/可撤销的长期授权入口（打开时生成一次性短期 OAuth state）、现有商品拉取与 SKU 映射、周期性与增量订单同步、库存回写推送（首次真实推送显式保护）及专用队列隔离（`tiktok_refresh`）。
- **独立集成网关（`gateway/`）**：统一承接 OAuth 回调中继、平台 Webhook 验签路由转发与分布式 Token 刷新锁；支持轻量 SQLite 及双副本 + PostgreSQL 高可用部署。

### 高可用与水平扩容（Phase 2）
- **调度器分布式选主与优雅退出**：基于 Redis `SET NX EX` + Lua 原子续租/释放实现主备自动切换（生产环境默认 `fail-closed`），配备跨副本周期去重槽位、心跳探活健康检查与 `SIGTERM`/`SIGINT` 优雅停机。
- **按角色数据库连接池预算与 ProxySQL**：按 `api` / `worker` / `scheduler` 分角色控制中心库与租户库连接池上限，支持多 Worker Uvicorn 与 ProxySQL 读写分离部署模板（`deploy/proxysql/`）。
- **统一 Redis 滑动窗口限流**：基于 Redis ZSET + Lua 原子滑动窗口（附线程安全本地降级与标准 `Retry-After` / `X-RateLimit-*` 响应头），统一保护 Webhook 中继、OAuth 回调与批量导出/导入接口。
- **异步批量导出/导入协议（`202 {task_id}`）**：复用既有 `sync_runs`、`outbox_events` 与 `files` 表（零新增表），支持 CSV 公式注入防护、成本权限隔离、店铺/仓库边界校验、S3 私有预签名下载，以及导入行级 savepoint 隔离。
- **无状态 API 与媒体迁移**：支持 Agent 发布包走 S3 预签名 302 重定向下载，并提供幂等 CLI（`migrate-media-to-s3`）将历史本地媒体迁移至云对象存储。

### 规模化治理与全栈可观测性（Phase 0 / 1 / 3）
- **多版本密钥环与外部 KMS 轮换**：支持配置密钥环与 HTTP KMS 接入，提供 `rotate-keys` 无停机批量重加密轮换能力。
- **数据生命周期治理**：支持对 Outbox、Webhook 事件、同步运行记录及审计日志按天定期清理，并可输出压缩 `.jsonl.gz` 冷归档（`retention-cleanup`）。
- **全栈监控与远程运维**：内置 Prometheus 指标暴露（支持 Bearer Token 鉴权）、Loki + Promtail 日志聚合、Grafana 预置看板与告警规则（`deploy/observability/`）、独立主机看门狗（`watchdog/`），以及宿主机运维 Agent（`agent/` + `xterm.js` Web 终端）与不可变 SHA 镜像发布流水线（`deploy/publish.sh`）。

---

## 系统架构

```mermaid
flowchart LR
    Client["平台 / 租户浏览器"] --> Caddy["Caddy / TLS 公网入口"]
    Platforms["Shopee / TikTok Shop"] --> Caddy

    Caddy -->|"/api & SPA"| Nginx["Nginx"]
    Caddy -->|"/api/v1/gateway/*"| Gateway["独立集成网关 (SQLite / PG HA)"]

    Nginx --> API["FastAPI API (无状态 / 多 Worker)"]
    Gateway -->|"签名中继"| Nginx

    API --> RedisSec["Redis 安全实例 (会话 / CSRF / 限流)"]
    API --> RedisCache["Redis 缓存实例 (选主锁 / 业务缓存)"]
    API --> RedisQueue["Redis 队列实例 (Celery Broker / 结果)"]
    API --> MySQL["MySQL 8.4 (中心库 + 独立租户库)"]
    API --> S3["云对象存储 (OSS / COS / OBS / S3)"]

    Scheduler["独立调度器 (Redis 分布式选主)"] --> RedisCache
    Scheduler --> RedisQueue
    Scheduler --> MySQL

    Worker["Celery Workers (default, outbox, channel, sales, tiktok_refresh)"] --> RedisQueue
    Worker --> MySQL
    Worker --> S3
    Worker --> Gateway

    API -->|"/metrics"| Prom["Prometheus + 告警规则"]
    Promtail["Promtail"] --> Loki["Loki"]
    Prom --> Grafana["Grafana"]
    Loki --> Grafana
```

### 模块化单体边界
后端 13 个业务模块（`access`、`audit`、`catalog`、`channels`、`email`、`gateway`、`identity`、`inventory`、`ops`、`platform`、`sales`、`storage`、`tasks`）严格遵守 **L0–L8 单向有向无环图（DAG）**，由 CI 自动校验确保 **0 循环依赖**；跨模块交互统一通过 `backend/app/shared/contracts/` 中的契约接口进行。

---

## 技术栈

| 分层 | 核心技术 |
| --- | --- |
| **后端 API 与异步任务** | Python 3.12+、FastAPI 0.135、Pydantic 2.12、SQLAlchemy 2.0、Alembic 1.18、Celery 5.4、Uvicorn |
| **前端管理后台** | Vue 3.5、TypeScript 5.9、Vite 7、Element Plus 2.11、Pinia 3.0、Vue Router 4.5、xterm.js 5.5 |
| **数据库与缓存** | MySQL 8.4（PyMySQL）、Redis 7（三实例物理隔离：cache / security / queue）、PostgreSQL（网关 HA 可选） |
| **存储与安全** | Boto3（OSS / COS / OBS / S3）、Cryptography（多版本密钥环 / KMS）、Bcrypt、HttpOnly Session + CSRF |
| **网关、Agent 与守护** | 独立 FastAPI 网关（`gateway/`）、宿主机运维代理（`agent/`）、中心机可用性看门狗（`watchdog/`） |
| **部署与可观测性** | Docker Compose、Nginx、Caddy、Prometheus、Loki、Promtail、Grafana、ProxySQL、GitHub Actions、Jenkins |

---

## 仓库目录结构

```text
.
├── backend/
│   ├── app/
│   │   ├── core/               # 配置、安全认证、Redis、分布式选主、限流、KMS 与指标
│   │   ├── db/                 # 中心库与动态租户引擎缓存、按角色连接池预算
│   │   ├── modules/            # 13 个遵循 L0–L8 DAG 的业务模块
│   │   ├── shared/contracts/   # 跨模块契约端口与运行时钩子
│   │   ├── workers/            # Celery 应用、调度进程入口与心跳/探测监控
│   │   ├── cli.py              # 运维命令行工具入口
│   │   └── main.py             # FastAPI 主应用入口
│   ├── alembic/                # 中心库（20 个版本）与租户库（19 个版本）独立迁移链
│   ├── scripts/                # DAG 检查、OpenAPI 兼容门禁、契约校验与迁移脚本
│   ├── tests/                  # 单元测试与契约回归测试套件
│   ├── Dockerfile              # 非 root 多阶段运行时镜像
│   └── pyproject.toml          # Ruff 与 pytest 配置
├── frontend/                   # Vue 3 + TypeScript + Element Plus 管理后台及多阶段 Dockerfile
├── gateway/                    # 独立 OAuth / Webhook / 刷新锁集成网关
├── agent/                      # 宿主机监控采集与远程浏览器终端代理（erp-agent）
├── watchdog/                   # 独立于控制面的中心主机可用性看门狗（erp-watchdog）
├── deploy/
│   ├── docker-compose.yml      # 标准服务编排（MySQL、三 Redis、API、Workers、Scheduler、Nginx、Registry）
│   ├── docker-compose.server.yml # 低配单机生产资源限制与覆盖编排
│   ├── observability/          # Prometheus、Loki、Promtail、Grafana 监控栈与告警规则
│   ├── gateway/ha/             # 双网关实例 + Nginx + PostgreSQL HA 模板
│   ├── proxysql/               # 可选 ProxySQL MySQL 读写分离部署模板
│   ├── scripts/                # 数据库备份与恢复脚本
│   └── publish.sh              # 不可变 SHA 镜像构建、推送、迁移与滚动发布脚本
├── scripts/                    # 网关备份/HA 迁移及 Webhook 压测工具
├── .github/workflows/ci.yml    # GitHub Actions CI 门禁流水线
└── Jenkinsfile                 # Jenkins 构建检查流水线
```

---

## 快速开始（本地开发）

### 环境要求
- Python **3.12+**、Node.js **>= 20.19.0**
- MySQL **8.4**（或兼容 8.0+）、Redis **7**

### 1. 后端初始化与启动

```bash
cd backend
python -m venv .venv
# Windows: .venv\Scripts\activate
source .venv/bin/activate

pip install -r requirements-dev.txt
```

参照 `deploy/.env.example` 配置本地 `.env`（`CENTER_DATABASE_URL`、`PROVISIONER_DATABASE_URL`、`TENANT_DB_*`、Redis 地址与 `SECRET_KEY`）。

执行迁移与平台初始化：

```bash
# 迁移中心库及已有租户库（API 启动绝不自动执行迁移）
python -m alembic -c alembic/center.ini upgrade head
python -m app.cli tenant-migrate --db-url "mysql+pymysql://user:pass@127.0.0.1:3306/vs_tenant_1"

# 创建首个平台管理员（不开放公共注册）
python -m app.cli platform-init --email admin@example.com --password "ChangeMe123!" --name "平台管理员"

# 核对脱敏配置与依赖版本
python -m app.cli config-check
```

分别启动 API、Celery Worker 与 Scheduler 进程：

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000
celery -A app.workers.celery_app worker -Q default,outbox,scheduler,channel,sales --loglevel INFO
python -m app.workers.scheduler
```

### 2. 前端开发启动

```bash
cd frontend
npm ci
npm run dev
```

### 3. 常用运维 CLI（`python -m app.cli`）

| 子命令 | 用途说明 |
| --- | --- |
| `platform-init` | 幂等创建首个平台管理员 |
| `tenant-migrate --db-url ...` | 对指定租户业务库执行 Alembic 迁移至最新 head |
| `config-check` | 打印脱敏运行配置与关键依赖版本 |
| `retention-cleanup [--dry-run] [--archive-dir ...]` | 按保留策略清理超期 Outbox/Webhook/同步/审计记录，支持 `.jsonl.gz` 冷归档 |
| `rotate-keys [--dry-run \| --apply]` | 盘点或无停机轮换重加密多版本密钥环/KMS 凭据 |
| `migrate-media-to-s3 [--dry-run \| --apply]` | 幂等将历史本地商品图片迁移至默认云对象存储并回写数据库引用 |

---

## 生产部署与扩展模板

生产发布严格遵循 **「备份 → 独立迁移 → 不可变镜像滚动更新」** 流程：

1. **配置环境变量**：
   ```bash
   cp deploy/.env.example deploy/.env
   # 按实际环境替换全部密码、SECRET_KEY、ENCRYPTION_KEY、APP_ORIGIN 与 TRUSTED_HOSTS
   ```
2. **校验 Compose 配置**：
   ```bash
   docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.server.yml --env-file deploy/.env config -q
   ```
3. **构建、推送不可变镜像、迁移并滚动更新**：
   ```bash
   bash deploy/publish.sh
   ```
4. **可选高阶扩展组件**：
   - **全栈监控与日志**：`deploy/observability/docker-compose.observability.yml`（Prometheus、Loki、Promtail、Grafana 与告警规则）。
   - **网关高可用（HA）**：`deploy/gateway/ha/docker-compose.yml`（双网关 + Nginx + PostgreSQL HA）。
   - **数据库读写分离代理**：`deploy/proxysql/docker-compose.proxysql.yml`。

---

## 工程约束与质量门禁

- **零外键与中文注释**：中心库（30 张表，head `center_0020`）与租户库（34 张表，head `tenant_0019`）严禁定义外键，表与字段均需保留中文注释。
- **金额、时间与 ID 规范**：金额使用 `DECIMAL`，时间统一存 `UTC`，大整数 ID 在 JSON 响应中按字符串输出。
- **OpenAPI 向后兼容门禁**：对照 `backend/tests/contract/openapi-baseline.json`（128 条路由基线）禁止破坏性变更，并遵循 RFC 8594 `Deprecation`/`Sunset` 响应头规范。

提交前推荐运行全套本地验证：

```bash
# 后端规范、编译检查、DAG、契约校验、OpenAPI 兼容性与单测
cd backend
python -m ruff check app scripts tests
python -m compileall -q app scripts
python scripts/check_module_dag.py
python scripts/verify_contracts.py
python scripts/check_openapi_compat.py
python -m pytest tests/unit tests/contract -q

# 前端类型检查与生产构建
cd ../frontend
npm run build
```

---

## 贡献与许可

1. 遵守 L0–L8 模块单向 DAG 架构约束、零外键约定与向后兼容的 OpenAPI 契约。
2. 严禁将 `.env`、生产主机清单、密码或密钥提交至版本库。
3. 变更需通过全部后端契约/单测门禁与前端构建检查。

**License**：当前仓库尚未随附 `LICENSE` 开源协议文件，如需对外分发或二次授权，请联系仓库维护者确认授权方式。
