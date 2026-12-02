"""网关持久化存储门面（SQLite / PostgreSQL，严格独立于管理中心库与业务模块）。

表结构定义与时间工具拆分至 :mod:`store_schema`，业务存储方法按领域拆分至
:mod:`store_instances`、:mod:`store_webhooks` 与 :mod:`store_runtime`。
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager

from app.modules.gateway.config import GatewayConfig
from app.modules.gateway.database import Connection, create_backend
from app.modules.gateway.store_instances import GatewayInstancesMixin
from app.modules.gateway.store_runtime import GatewayRuntimeMixin
from app.modules.gateway.store_schema import (
    DEFAULT_SETTINGS,
    SCHEMA,
    epoch_now,
    utc_now,
)
from app.modules.gateway.store_schema import (
    _json_dumps as _json_dumps,
)
from app.modules.gateway.store_schema import (
    _json_loads as _json_loads,
)
from app.modules.gateway.store_webhooks import GatewayWebhooksMixin


class GatewayStore(GatewayInstancesMixin, GatewayWebhooksMixin, GatewayRuntimeMixin):
    """Gateway store; SQLite (default) or PostgreSQL when ``GATEWAY_DATABASE_URL`` set."""

    def __init__(self, config: GatewayConfig) -> None:
        self.config = config
        self.backend = create_backend(config)
        self._init_lock = threading.Lock()
        self._initialized = False

    def _connect(self) -> Connection:
        """兼容旧测试/运维探针：返回当前后端连接（调用方负责 close）。"""
        return self.backend.connect()

    @contextmanager
    def _read(self) -> Iterator[Connection]:
        connection = self.backend.connect()
        try:
            yield connection
        finally:
            connection.close()

    @contextmanager
    def _write(self) -> Iterator[Connection]:
        connection = self.backend.connect()
        try:
            self.backend.begin(connection)
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def init(self) -> None:
        if self._initialized:
            return
        with self._init_lock:
            if self._initialized:
                return
            with self._write() as connection:
                if self.backend.is_postgres:
                    # 双实例同时首次启动时串行化 schema/migration（事务级 advisory lock）。
                    connection.execute("SELECT pg_advisory_xact_lock(?)", (94715041,))
                self.backend.init_schema(connection, SCHEMA)
                # 旧网关 SQLite/Postgres 升级：oauth_states 增加 context_json/resolved_at。
                columns = self.backend.table_columns(connection, "gateway_oauth_states")
                if "context_json" not in columns:
                    connection.execute(
                        "ALTER TABLE gateway_oauth_states ADD COLUMN context_json TEXT NOT NULL DEFAULT '{}'"
                    )
                if "resolved_at" not in columns:
                    connection.execute(
                        "ALTER TABLE gateway_oauth_states ADD COLUMN resolved_at TEXT"
                    )
                # 旧网关升级（task-41）：webhook 并发租约/真实状态码/延迟/重放字段。
                webhook_columns = self.backend.table_columns(connection, "gateway_webhook_events")
                webhook_migrations = {
                    "lease_token": "TEXT NOT NULL DEFAULT ''",
                    "lease_expires_at": "BIGINT NOT NULL DEFAULT 0",
                    "last_attempt_at": "BIGINT NOT NULL DEFAULT 0",
                    "last_status_code": "INTEGER NOT NULL DEFAULT 0",
                    "latency_ms": "INTEGER NOT NULL DEFAULT 0",
                    "delivered_at": "TEXT",
                    "replay_count": "INTEGER NOT NULL DEFAULT 0",
                    "failure_class": "TEXT NOT NULL DEFAULT ''",
                }
                for column, definition in webhook_migrations.items():
                    if column not in webhook_columns:
                        connection.execute(
                            f"ALTER TABLE gateway_webhook_events ADD COLUMN {column} {definition}"
                        )
                connection.execute(
                    """CREATE INDEX IF NOT EXISTS ix_gateway_webhook_events_claim
                       ON gateway_webhook_events(status, next_attempt_at, lease_expires_at, last_attempt_at)"""
                )
                for key, value in DEFAULT_SETTINGS.items():
                    row = connection.execute(
                        "SELECT value FROM gateway_settings WHERE key = ?", (key,)
                    ).fetchone()
                    if row is not None:
                        continue
                    if key == "instance_auth_enabled":
                        value = "true" if self.config.instance_auth_enabled else "false"
                    elif key == "legacy_tenant_admin_enabled":
                        value = "true" if self.config.legacy_tenant_admin_enabled else "false"
                    elif key == "legacy_oauth_fallback_enabled":
                        value = "true" if self.config.legacy_oauth_fallback_enabled else "false"
                    connection.execute(
                        "INSERT INTO gateway_settings(key, value, updated_at) VALUES (?, ?, ?)",
                        (key, value, utc_now()),
                    )
            self._initialized = True

    def _ensure(self) -> None:
        if not self._initialized:
            self.init()


__all__ = ["DEFAULT_SETTINGS", "GatewayStore", "SCHEMA", "epoch_now", "utc_now"]
