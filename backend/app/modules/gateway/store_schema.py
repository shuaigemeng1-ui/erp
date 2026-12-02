"""独立集成网关持久化 Schema、默认开关与时间/JSON 工具。"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from typing import Any


def utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def epoch_now() -> int:
    return int(time.time())


def _json_loads(value: Any, default: Any) -> Any:
    if isinstance(value, (list, dict)):
        return value
    try:
        return json.loads(value or "")
    except (TypeError, ValueError):
        return default


def _json_dumps(value: Any) -> str:
    return json.dumps(value if value is not None else [], ensure_ascii=False, separators=(",", ":"))


SCHEMA = """
CREATE TABLE IF NOT EXISTS gateway_instances (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    instance_uuid TEXT NOT NULL UNIQUE,
    tenant_id INTEGER NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    channels_json TEXT NOT NULL DEFAULT '[]',
    environments_json TEXT NOT NULL DEFAULT '[]',
    store_ids_json TEXT NOT NULL DEFAULT '[]',
    callback_url TEXT NOT NULL DEFAULT '',
    token_hash TEXT NOT NULL DEFAULT '',
    token_version INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_seen_at TEXT,
    verified_at TEXT
);

CREATE TABLE IF NOT EXISTS gateway_channel_apps (
    channel TEXT NOT NULL,
    environment TEXT NOT NULL,
    app_key TEXT NOT NULL DEFAULT '',
    secret_cipher TEXT NOT NULL DEFAULT '',
    region TEXT NOT NULL DEFAULT '',
    extra_json TEXT NOT NULL DEFAULT '{}',
    updated_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (channel, environment)
);

CREATE TABLE IF NOT EXISTS gateway_oauth_states (
    state_hash TEXT PRIMARY KEY,
    instance_id INTEGER NOT NULL,
    tenant_id INTEGER NOT NULL,
    store_id INTEGER NOT NULL,
    channel TEXT NOT NULL,
    environment TEXT NOT NULL,
    redirect_path TEXT NOT NULL DEFAULT '',
    context_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    used_at TEXT,
    resolved_at TEXT,
    used_ip TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_gateway_oauth_states_expires ON gateway_oauth_states(expires_at);

CREATE TABLE IF NOT EXISTS gateway_refresh_locks (
    lock_key TEXT PRIMARY KEY,
    instance_id INTEGER NOT NULL,
    owner TEXT NOT NULL,
    acquired_at TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    renewed_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_gateway_refresh_locks_expires ON gateway_refresh_locks(expires_at);

CREATE TABLE IF NOT EXISTS gateway_deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    instance_id INTEGER NOT NULL,
    idempotency_key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT '',
    target TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 5,
    next_attempt_at INTEGER NOT NULL DEFAULT 0,
    response_json TEXT,
    last_error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(instance_id, idempotency_key)
);
CREATE INDEX IF NOT EXISTS ix_gateway_deliveries_status ON gateway_deliveries(status, next_attempt_at);

CREATE TABLE IF NOT EXISTS gateway_rate_limits (
    scope TEXT PRIMARY KEY,
    window_start INTEGER NOT NULL,
    count INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_gateway_rate_limits_window ON gateway_rate_limits(window_start);

CREATE TABLE IF NOT EXISTS gateway_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS gateway_audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    instance_id INTEGER,
    actor TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_gateway_audit_created ON gateway_audit_logs(created_at);

CREATE TABLE IF NOT EXISTS gateway_webhook_shops (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel TEXT NOT NULL,
    platform_shop_id TEXT NOT NULL,
    instance_id INTEGER NOT NULL,
    tenant_id INTEGER NOT NULL,
    store_id INTEGER NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(channel, platform_shop_id)
);
CREATE INDEX IF NOT EXISTS ix_gateway_webhook_shops_instance ON gateway_webhook_shops(instance_id);

CREATE TABLE IF NOT EXISTS gateway_webhook_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel TEXT NOT NULL,
    notification_id TEXT NOT NULL,
    event_type_code INTEGER NOT NULL DEFAULT 0,
    event_type_name TEXT NOT NULL DEFAULT '',
    platform_shop_id TEXT NOT NULL DEFAULT '',
    instance_id INTEGER,
    tenant_id INTEGER,
    store_id INTEGER,
    payload_cipher TEXT NOT NULL DEFAULT '',
    payload_sha256 TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    duplicate_count INTEGER NOT NULL DEFAULT 0,
    next_attempt_at INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    lease_token TEXT NOT NULL DEFAULT '',
    lease_expires_at INTEGER NOT NULL DEFAULT 0,
    last_attempt_at INTEGER NOT NULL DEFAULT 0,
    last_status_code INTEGER NOT NULL DEFAULT 0,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    delivered_at TEXT,
    replay_count INTEGER NOT NULL DEFAULT 0,
    failure_class TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(channel, notification_id)
);
CREATE INDEX IF NOT EXISTS ix_gateway_webhook_events_status
    ON gateway_webhook_events(status, next_attempt_at);
"""

DEFAULT_SETTINGS: dict[str, str] = {
    "instance_auth_enabled": "true",
    "legacy_tenant_admin_enabled": "false",
    "legacy_oauth_fallback_enabled": "false",
    "legacy_revoked_at": "",
    "migration_switched_at": "",
}
