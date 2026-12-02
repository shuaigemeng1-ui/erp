<div align="center">

# Ventasync ERP

**Multi-Tenant Cross-Border E-Commerce SaaS Platform & Control Plane**

English | [简体中文](./README.zh-CN.md)

[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.135-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Vue](https://img.shields.io/badge/Vue-3.5-4FC08D?logo=vuedotjs&logoColor=white)](https://vuejs.org/)
[![TypeScript](https://img.shields.io/badge/TypeScript-5.9-3178C6?logo=typescript&logoColor=white)](https://www.typescriptlang.org/)
[![MySQL](https://img.shields.io/badge/MySQL-8.4-4479A1?logo=mysql&logoColor=white)](https://www.mysql.com/)
[![Redis](https://img.shields.io/badge/Redis-7-DC382D?logo=redis&logoColor=white)](https://redis.io/)

</div>

---

## Overview

**Ventasync ERP** is a production-ready multi-tenant SaaS ERP built for cross-border e-commerce operations (Shopee & TikTok Shop). It adopts a **Database-per-Tenant** architecture (one Control Plane center database + isolated per-tenant MySQL schemas), strictly enforces a **zero-foreign-key** schema policy, decouples public platform OAuth/Webhook ingress via a standalone **Integration Gateway**, and supports both shared multi-tenant hosting and dedicated single-tenant instance deployments.

---

## Key Features

### Multi-Tenancy & Fine-Grained Governance
- **Platform Control Plane & Tenant Lifecycle**: Tenant provisioning, package quota enforcement (members, stores, products/SKUs), owner invitations, and cross-tenant membership with a single global account.
- **Role-Based Access Control (RBAC)**: Custom roles, store and stock-place data scoping, sensitive field masking (e.g. `catalog.cost.read` isolation), per-tenant sequential member numbering, and field-level audit logs.
- **Data Isolation**: Database-per-tenant routing with dual-mode runtime (`center` vs. strict single-tenant `tenant` mode) and zero-downtime tenant offloading/migration support.

### Product Center, Inventory & Multi-Cloud Storage
- **SPU–SKU Catalog**: Bilingual attributes, supplier/brand/category/tag/packaging dictionaries, dimensions, multi-alias SKU mapping (bridging TikTok listings, orders, and inventory), and three cost/weight tiers.
- **Inventory Ledger**: Stock places, versioned balances, and immutable inventory transaction ledgers.
- **Multi-Cloud Object Storage**: Unified adapter for Alibaba Cloud OSS, Tencent Cloud COS, Huawei Cloud OBS, AWS S3, and S3-compatible stores with encrypted credential persistence, connection testing, and CDN/public URL binding.

### Cross-Border Channel Integrations & Standalone Gateway
- **Shopee & TikTok Shop**: Long-lived revocable authorization links with ephemeral one-time OAuth state, product reading & SKU mapping, incremental/periodic order synchronization, inventory push (explicitly guarded for first-time push), and dedicated Celery queue isolation (`tiktok_refresh`).
- **Integration Gateway (`gateway/`)**: Independent service handling public OAuth callback relaying, Webhook signature verification & forwarding, distributed token-refresh locking, and HA deployment backed by SQLite or dual-replica PostgreSQL.

### High Availability & Horizontal Scaling (Phase 2)
- **Distributed Scheduler Leader Election**: Redis `SET NX EX` + atomic Lua lease renew/release (`fail-closed` in production), cross-replica periodic slot deduplication, heartbeat file healthcheck, and `SIGTERM`/`SIGINT` graceful shutdown.
- **Role-Based DB Pool Budgeting & ProxySQL**: Separate connection pool budgets per process role (`api`, `worker`, `scheduler`), multi-worker Uvicorn support, and ProxySQL read/write splitting templates (`deploy/proxysql/`).
- **Unified Redis Sliding-Window Rate Limiter**: Atomic ZSET Lua rate limiting (with thread-safe local fallback and standard `Retry-After` / `X-RateLimit-*` headers) protecting webhook relays, OAuth callbacks, and bulk jobs.
- **Async Bulk Export/Import (`202 {task_id}`)**: Zero-extra-table async orchestration reusing `sync_runs` + `outbox_events` + `files`, featuring CSV formula-injection escaping, scope checks, S3 presigned downloads, and row-level savepoint isolation for imports.
- **Stateless API Media & Bundles**: S3 presigned GET redirects for release bundles and an idempotent CLI (`migrate-media-to-s3`) to migrate legacy local media to cloud storage.

### Operations, Security & Observability (Phase 0 / 1 / 3)
- **KMS & Keyring Encryption Rotation**: Envelope/multi-version keyring encryption and HTTP KMS integration with zero-downtime key rotation (`rotate-keys`).
- **Automated Data Lifecycle**: Scheduled retention cleanup and optional gzipped JSONL cold archiving (`retention-cleanup`) for high-volume logs, outbox events, webhook events, and sync runs.
- **Full-Stack Observability**: Prometheus metrics (`/metrics` with bearer guard), Loki + Promtail log aggregation, pre-provisioned Grafana dashboards (`deploy/observability/`), plus an independent watchdog (`watchdog/`).
- **Server & Instance Ops**: Remote host agent (`agent/`) with interactive browser SSH terminal (`xterm.js`), probe thread-pool decoupling, and immutable SHA-tagged image delivery (`deploy/publish.sh`).

---

## Architecture

```mermaid
flowchart LR
    Client["Admin / Tenant Browser"] --> Caddy["Caddy / TLS Ingress"]
    Platforms["Shopee / TikTok Shop"] --> Caddy

    Caddy -->|"/api & SPA"| Nginx["Nginx"]
    Caddy -->|"/api/v1/gateway/*"| Gateway["Integration Gateway (SQLite / PG HA)"]

    Nginx --> API["FastAPI API (Stateless / Multi-Worker)"]
    Gateway -->|"Signed Relay"| Nginx

    API --> RedisSec["Redis Security (Session / CSRF / Rate Limit)"]
    API --> RedisCache["Redis Cache (Leader / Hot Cache)"]
    API --> RedisQueue["Redis Queue (Celery Broker / Results)"]
    API --> MySQL["MySQL 8.4 (Center DB + Tenant DBs)"]
    API --> S3["Cloud Object Storage (OSS / COS / OBS / S3)"]

    Scheduler["Scheduler (Redis Leader Election)"] --> RedisCache
    Scheduler --> RedisQueue
    Scheduler --> MySQL

    Worker["Celery Workers (default, outbox, channel, sales, tiktok_refresh)"] --> RedisQueue
    Worker --> MySQL
    Worker --> S3
    Worker --> Gateway

    API -->|"/metrics"| Prom["Prometheus + Alert Rules"]
    Promtail["Promtail"] --> Loki["Loki"]
    Prom --> Grafana["Grafana"]
    Loki --> Grafana
```

### Modular Monolith Boundaries
The backend organizes 13 business modules (`access`, `audit`, `catalog`, `channels`, `email`, `gateway`, `identity`, `inventory`, `ops`, `platform`, `sales`, `storage`, `tasks`) across an **L0–L8 directed acyclic graph (DAG)** verified in CI (`0` circular SCCs). Cross-module calls go through typed port contracts in `backend/app/shared/contracts/`.

---

## Tech Stack

| Layer | Technologies |
| --- | --- |
| **Backend API & Workers** | Python 3.12+, FastAPI 0.135, Pydantic 2.12, SQLAlchemy 2.0, Alembic 1.18, Celery 5.4, Uvicorn |
| **Frontend Admin** | Vue 3.5, TypeScript 5.9, Vite 7, Element Plus 2.11, Pinia 3.0, Vue Router 4.5, xterm.js 5.5 |
| **Databases & Caching** | MySQL 8.4 (PyMySQL), Redis 7 (3 isolated instances: cache / security / queue), PostgreSQL (Gateway HA option) |
| **Storage & Security** | Boto3 (OSS / COS / OBS / S3), Cryptography (Multi-version Keyring / KMS), Bcrypt, HttpOnly Session + CSRF |
| **Gateway, Agent & Watchdog** | Standalone FastAPI Gateway, Python Host Ops Agent (`erp-agent`), Center Host Watchdog (`erp-watchdog`) |
| **DevOps & Observability** | Docker Compose, Nginx, Caddy, Prometheus, Loki, Promtail, Grafana, ProxySQL, GitHub Actions, Jenkins |

---

## Project Structure

```text
.
├── backend/
│   ├── app/
│   │   ├── core/               # Config, security, Redis, leader election, rate limiter, KMS, metrics
│   │   ├── db/                 # Center & dynamic tenant engine cache, role-based pool budgets
│   │   ├── modules/            # 13 L0–L8 DAG-enforced business modules
│   │   ├── shared/contracts/   # Cross-module typed ports & hooks
│   │   ├── workers/            # Celery app, scheduler entrypoint, heartbeat/probe monitor
│   │   ├── cli.py              # Ops CLI (platform-init, migrate, retention, rotate-keys, S3 media)
│   │   └── main.py             # FastAPI application entrypoint
│   ├── alembic/                # Separate migration chains for center (20) & tenant (19) DBs
│   ├── scripts/                # DAG check, OpenAPI compat gate, contract verifier, migrations
│   ├── tests/                  # Unit & contract regression suites
│   ├── Dockerfile              # Non-root multi-stage runtime image
│   └── pyproject.toml          # Ruff & pytest configuration
├── frontend/                   # Vue 3 + TypeScript + Element Plus SPA (multi-stage Nginx Dockerfile)
├── gateway/                    # Standalone OAuth / Webhook / Refresh-Lock Integration Gateway
├── agent/                      # Host monitoring & remote terminal agent (erp-agent)
├── watchdog/                   # Independent center-host availability watchdog (erp-watchdog)
├── deploy/
│   ├── docker-compose.yml      # Full stack Compose (MySQL, 3x Redis, API, Workers, Scheduler, Nginx, Registry)
│   ├── docker-compose.server.yml # Low-memory single-host production overrides & limits
│   ├── observability/          # Prometheus, Loki, Promtail, Grafana Compose & alerts
│   ├── gateway/ha/             # Dual-replica Gateway + PostgreSQL HA Compose template
│   ├── proxysql/               # Optional ProxySQL MySQL read/write split template
│   ├── scripts/                # Backup & restore helpers
│   └── publish.sh              # Immutable SHA-tagged build, registry push, migrate & rolling deploy
├── scripts/                    # Gateway backup/HA migrate & webhook load-testing tools
├── .github/workflows/ci.yml    # GitHub Actions CI gates
└── Jenkinsfile                 # Jenkins pipeline definition
```

---

## Quick Start (Local Development)

### Prerequisites
- Python **3.12+**, Node.js **>= 20.19.0**
- MySQL **8.4** (or compatible 8.0+) and Redis **7**

### 1. Backend Setup

```bash
cd backend
python -m venv .venv
# Windows: .venv\Scripts\activate
source .venv/bin/activate

pip install -r requirements-dev.txt
```

Prepare environment variables (referencing `deploy/.env.example`) for `CENTER_DATABASE_URL`, `PROVISIONER_DATABASE_URL`, `TENANT_DB_*`, Redis URLs, and `SECRET_KEY`.

Run database migrations and bootstrap the initial platform admin:

```bash
# Migrate center DB and any existing tenant DBs (API startup never auto-migrates)
python -m alembic -c alembic/center.ini upgrade head
python -m app.cli tenant-migrate --db-url "mysql+pymysql://user:pass@127.0.0.1:3306/vs_tenant_1"

# Create the first platform administrator
python -m app.cli platform-init --email admin@example.com --password "ChangeMe123!" --name "Admin"

# Verify masked settings & dependency versions
python -m app.cli config-check
```

Start backend processes in separate terminals:

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000
celery -A app.workers.celery_app worker -Q default,outbox,scheduler,channel,sales --loglevel INFO
python -m app.workers.scheduler
```

### 2. Frontend Setup

```bash
cd frontend
npm ci
npm run dev
```

### 3. Operations CLI (`python -m app.cli`)

| Command | Purpose |
| --- | --- |
| `platform-init` | Idempotently create the initial platform administrator |
| `tenant-migrate --db-url ...` | Run Alembic `upgrade head` against a specific tenant database |
| `config-check` | Print masked runtime settings and installed package versions |
| `retention-cleanup [--dry-run] [--archive-dir ...]` | Purge expired outbox/webhook/sync/audit records with optional cold archiving |
| `rotate-keys [--dry-run \| --apply]` | Inventory or rotate encrypted secrets across keyring/KMS key versions |
| `migrate-media-to-s3 [--dry-run \| --apply]` | Migrate legacy local catalog media to default cloud object storage |

---

## Production Deployment

Production deployments follow a strict **"Backup → Migrate → Immutable Rolling Update"** lifecycle:

1. **Configure environment**:
   ```bash
   cp deploy/.env.example deploy/.env
   # Replace all passwords, SECRET_KEY, ENCRYPTION_KEY, APP_ORIGIN, and TRUSTED_HOSTS
   ```
2. **Validate Compose configuration**:
   ```bash
   docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.server.yml --env-file deploy/.env config -q
   ```
3. **Build, migrate, and publish immutable SHA images**:
   ```bash
   bash deploy/publish.sh
   ```
4. **Optional Production Extensions**:
   - **Observability Stack**: `deploy/observability/docker-compose.observability.yml` (Prometheus, Loki, Promtail, Grafana, Alerting rules).
   - **Gateway HA**: `deploy/gateway/ha/docker-compose.yml` (Dual Gateway instances + Nginx + PostgreSQL HA).
   - **ProxySQL Splitting**: `deploy/proxysql/docker-compose.proxysql.yml`.

---

## Engineering Standards & Quality Gates

All pull requests and releases must pass these local/CI checks:

- **Zero Foreign Keys & Full Chinese DDL Comments**: Center DB (30 tables, `center_0020`) and Tenant DB (34 tables, `tenant_0019`) forbid foreign-key constraints and require schema/column comments.
- **Financial & ID Precision**: `DECIMAL` for monetary amounts, `UTC` timestamps, and stringified 64-bit integer IDs in JSON responses.
- **Backward-Compatible OpenAPI**: Non-breaking schema changes enforced against `backend/tests/contract/openapi-baseline.json` (128 baseline routes) with RFC 8594 `Deprecation`/`Sunset` headers.

```bash
# Backend lint, compile, DAG, contracts, OpenAPI compat, and test suite
cd backend
python -m ruff check app scripts tests
python -m compileall -q app scripts
python scripts/check_module_dag.py
python scripts/verify_contracts.py
python scripts/check_openapi_compat.py
python -m pytest tests/unit tests/contract -q

# Frontend typecheck & production build
cd ../frontend
npm run build
```

---

## Contributing

1. Enforce L0–L8 module DAG boundaries, zero foreign keys, and backward-compatible OpenAPI contracts.
2. Keep `.env`, credentials, and private host inventories strictly untracked.
3. Run the full quality gates listed above before opening a pull request or tagging a release.

## License

No explicit `LICENSE` file is currently committed to this repository. Please check with the repository maintainer before external redistribution.
