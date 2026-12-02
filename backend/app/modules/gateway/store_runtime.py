"""独立集成网关 OAuth state、刷新互斥锁、幂等交付、限流、审计与清理 Mixin。"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from app.modules.gateway.database import Row
from app.modules.gateway.store_schema import _json_loads, epoch_now, utc_now


class GatewayRuntimeMixin:
    """运行态协调、安全限流、审计与过期裁剪方法。"""

    # ------------------------------------------------------------------ OAuth state
    def create_oauth_state(
        self,
        *,
        state_hash: str,
        instance_id: int,
        tenant_id: int,
        store_id: int,
        channel: str,
        environment: str,
        redirect_path: str,
        ttl_seconds: int,
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self._ensure()
        now_epoch = epoch_now()
        created_at = utc_now()
        with self._write() as connection:
            connection.execute(
                """INSERT INTO gateway_oauth_states
                   (state_hash, instance_id, tenant_id, store_id, channel, environment,
                    redirect_path, context_json, created_at, expires_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    state_hash,
                    int(instance_id),
                    int(tenant_id),
                    int(store_id),
                    channel,
                    environment,
                    redirect_path,
                    json.dumps(context or {}, ensure_ascii=False, separators=(",", ":")),
                    created_at,
                    now_epoch + max(30, int(ttl_seconds)),
                ),
            )
        return {
            "instance_id": str(instance_id),
            "tenant_id": str(tenant_id),
            "store_id": str(store_id),
            "channel": channel,
            "environment": environment,
            "redirect_path": redirect_path,
            "created_at": created_at,
            "expires_at": now_epoch + max(30, int(ttl_seconds)),
        }

    def consume_oauth_state(
        self, state_hash: str, *, channel: str | None = None, used_ip: str = ""
    ) -> tuple[dict[str, Any] | None, str]:
        """原子消费 state；返回 ``(state, reason)``，reason 为 expired/used/not_found/channel_mismatch。"""
        self._ensure()
        now_epoch = epoch_now()
        now = utc_now()
        with self._write() as connection:
            row = connection.execute(
                "SELECT * FROM gateway_oauth_states WHERE state_hash = ?", (state_hash,)
            ).fetchone()
            if row is None:
                return None, "not_found"
            if channel is not None and str(row["channel"]) != channel:
                return None, "channel_mismatch"
            if row["used_at"]:
                return None, "used"
            if int(row["expires_at"] or 0) <= now_epoch:
                return None, "expired"
            cursor = connection.execute(
                """UPDATE gateway_oauth_states
                   SET used_at = ?, used_ip = ?
                   WHERE state_hash = ? AND used_at IS NULL AND expires_at > ?""",
                (now, used_ip, state_hash, now_epoch),
            )
            if cursor.rowcount != 1:
                return None, "used"
        return (
            {
                "instance_id": str(row["instance_id"]),
                "tenant_id": str(row["tenant_id"]),
                "store_id": str(row["store_id"]),
                "channel": row["channel"],
                "environment": row["environment"],
                "redirect_path": row["redirect_path"],
                "created_at": row["created_at"],
                "expires_at": int(row["expires_at"] or 0),
            },
            "",
        )

    def resolve_oauth_state(
        self, state_hash: str, *, instance_id: int
    ) -> tuple[dict[str, Any] | None, str]:
        """租户实例用 state 解析授权上下文（回调完成后一次性换取）。"""
        self._ensure()
        now_epoch = epoch_now()
        with self._write() as connection:
            row = connection.execute(
                "SELECT * FROM gateway_oauth_states WHERE state_hash = ?", (state_hash,)
            ).fetchone()
            if row is None:
                return None, "not_found"
            if str(row["instance_id"]) != str(instance_id):
                return None, "instance_mismatch"
            if not row["used_at"]:
                return None, "not_used"
            if row["resolved_at"]:
                return None, "replayed"
            if int(row["expires_at"] or 0) <= now_epoch:
                return None, "expired"
            cursor = connection.execute(
                """UPDATE gateway_oauth_states SET resolved_at = ?
                   WHERE state_hash = ? AND used_at IS NOT NULL AND resolved_at IS NULL""",
                (utc_now(), state_hash),
            )
            if cursor.rowcount != 1:
                return None, "replayed"
        context = _json_loads(row["context_json"], {})
        return (
            {
                "instance_id": str(row["instance_id"]),
                "tenant_id": str(row["tenant_id"]),
                "store_id": str(row["store_id"]),
                "channel": row["channel"],
                "environment": row["environment"],
                "redirect_path": row["redirect_path"],
                "context": context if isinstance(context, dict) else {},
                "created_at": row["created_at"],
                "expires_at": int(row["expires_at"] or 0),
            },
            "",
        )

    # ------------------------------------------------------------------ 刷新锁
    def acquire_refresh_lock(
        self,
        *,
        lock_key: str,
        instance_id: int,
        owner: str,
        ttl_seconds: int,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """返回 ``(acquired_lock, existing_lock)``；已存在他人有效锁时返回现有锁。"""
        self._ensure()
        now_epoch = epoch_now()
        now = utc_now()
        expires = now_epoch + max(10, int(ttl_seconds))
        with self._write() as connection:
            lock_clause = " FOR UPDATE" if self.backend.is_postgres else ""
            row = connection.execute(
                f"SELECT * FROM gateway_refresh_locks WHERE lock_key = ?{lock_clause}",
                (lock_key,),
            ).fetchone()
            if (
                row is not None
                and int(row["expires_at"] or 0) > now_epoch
                and str(row["owner"]) != owner
            ):
                return None, dict(row)
            cursor = connection.execute(
                """INSERT INTO gateway_refresh_locks
                   (lock_key, instance_id, owner, acquired_at, expires_at, renewed_at)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(lock_key) DO UPDATE SET
                     instance_id=excluded.instance_id, owner=excluded.owner,
                     acquired_at=excluded.acquired_at, expires_at=excluded.expires_at,
                     renewed_at=excluded.renewed_at
                   WHERE gateway_refresh_locks.expires_at <= ? OR gateway_refresh_locks.owner = excluded.owner
                   RETURNING *""",
                (lock_key, int(instance_id), owner, now, expires, now, now_epoch),
            )
            acquired = cursor.fetchone()
            if acquired is None:
                existing = connection.execute(
                    "SELECT * FROM gateway_refresh_locks WHERE lock_key = ?", (lock_key,)
                ).fetchone()
                return None, dict(existing) if existing is not None else None
        return (
            {
                "lock_key": lock_key,
                "instance_id": str(instance_id),
                "owner": owner,
                "acquired_at": now,
                "expires_at": expires,
                "ttl_seconds": max(10, int(ttl_seconds)),
            },
            None,
        )

    def renew_refresh_lock(
        self, *, lock_key: str, owner: str, ttl_seconds: int
    ) -> tuple[dict[str, Any] | None, str]:
        self._ensure()
        now_epoch = epoch_now()
        with self._write() as connection:
            row = connection.execute(
                "SELECT * FROM gateway_refresh_locks WHERE lock_key = ?", (lock_key,)
            ).fetchone()
            if row is None:
                return None, "not_found"
            if str(row["owner"]) != owner:
                return None, "not_owner"
            if int(row["expires_at"] or 0) <= now_epoch:
                connection.execute(
                    "DELETE FROM gateway_refresh_locks WHERE lock_key = ?", (lock_key,)
                )
                return None, "expired"
            expires = now_epoch + max(10, int(ttl_seconds))
            connection.execute(
                "UPDATE gateway_refresh_locks SET expires_at = ?, renewed_at = ? WHERE lock_key = ?",
                (expires, utc_now(), lock_key),
            )
        return (
            {
                "lock_key": lock_key,
                "owner": owner,
                "expires_at": expires,
                "ttl_seconds": max(10, int(ttl_seconds)),
            },
            "",
        )

    def release_refresh_lock(self, *, lock_key: str, owner: str) -> bool:
        self._ensure()
        with self._write() as connection:
            cursor = connection.execute(
                "DELETE FROM gateway_refresh_locks WHERE lock_key = ? AND owner = ?",
                (lock_key, owner),
            )
            return cursor.rowcount > 0

    # ------------------------------------------------------------------ 幂等交付
    def create_or_get_delivery(
        self,
        *,
        instance_id: int,
        idempotency_key: str,
        request_hash: str,
        kind: str,
        target: str,
        payload: dict[str, Any],
        max_attempts: int,
    ) -> tuple[dict[str, Any], bool]:
        """创建或返回已有交付；同 key 不同请求体抛 ``ValueError("idempotency_conflict")``。"""
        self._ensure()
        now = utc_now()
        with self._write() as connection:
            row = connection.execute(
                """SELECT * FROM gateway_deliveries
                   WHERE instance_id = ? AND idempotency_key = ?""",
                (int(instance_id), idempotency_key),
            ).fetchone()
            if row is not None:
                if str(row["request_hash"]) != request_hash:
                    raise ValueError("idempotency_conflict")
                return self._delivery_payload(row), True
            cursor = connection.execute(
                """INSERT INTO gateway_deliveries
                   (instance_id, idempotency_key, request_hash, kind, target, payload_json,
                    status, attempts, max_attempts, next_attempt_at, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, 'pending', 0, ?, 0, ?, ?)
                   ON CONFLICT(instance_id, idempotency_key) DO NOTHING
                   RETURNING id""",
                (
                    int(instance_id),
                    idempotency_key,
                    request_hash,
                    kind,
                    target,
                    json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                    max(1, int(max_attempts)),
                    now,
                    now,
                ),
            )
            inserted = cursor.fetchone()
            if inserted is None:
                row = connection.execute(
                    """SELECT * FROM gateway_deliveries
                       WHERE instance_id = ? AND idempotency_key = ?""",
                    (int(instance_id), idempotency_key),
                ).fetchone()
                if row is None:
                    raise RuntimeError("delivery insert conflict but row missing")
                if str(row["request_hash"]) != request_hash:
                    raise ValueError("idempotency_conflict")
                return self._delivery_payload(row), True
            delivery_id = int(inserted[0])
            row = connection.execute(
                "SELECT * FROM gateway_deliveries WHERE id = ?", (delivery_id,)
            ).fetchone()
        return self._delivery_payload(row), False

    def get_delivery(self, instance_id: int, delivery_id: int) -> dict[str, Any] | None:
        self._ensure()
        with self._read() as connection:
            row = connection.execute(
                "SELECT * FROM gateway_deliveries WHERE id = ? AND instance_id = ?",
                (int(delivery_id), int(instance_id)),
            ).fetchone()
        return self._delivery_payload(row) if row is not None else None

    def retry_delivery(
        self,
        instance_id: int,
        delivery_id: int,
        *,
        error: str = "",
        backoff_seconds: int = 30,
    ) -> dict[str, Any] | None:
        self._ensure()
        now = utc_now()
        now_epoch = epoch_now()
        with self._write() as connection:
            row = connection.execute(
                "SELECT * FROM gateway_deliveries WHERE id = ? AND instance_id = ?",
                (int(delivery_id), int(instance_id)),
            ).fetchone()
            if row is None:
                return None
            if str(row["status"]) in {"succeeded", "failed"}:
                return self._delivery_payload(row)
            attempts = int(row["attempts"] or 0) + 1
            max_attempts = int(row["max_attempts"] or 1)
            status = "failed" if attempts >= max_attempts else "pending"
            next_attempt_at = (
                0
                if status == "failed"
                else now_epoch + max(0, int(backoff_seconds))
            )
            connection.execute(
                """UPDATE gateway_deliveries
                   SET attempts = ?, status = ?, last_error = ?, next_attempt_at = ?, updated_at = ?
                   WHERE id = ?""",
                (attempts, status, (error or "delivery_failed")[:500], next_attempt_at, now, int(delivery_id)),
            )
            row = connection.execute(
                "SELECT * FROM gateway_deliveries WHERE id = ?", (int(delivery_id),)
            ).fetchone()
        return self._delivery_payload(row)

    def mark_delivery_succeeded(
        self, instance_id: int, delivery_id: int, response: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        self._ensure()
        with self._write() as connection:
            connection.execute(
                """UPDATE gateway_deliveries
                   SET status = 'succeeded', attempts = attempts + 1,
                       response_json = ?, next_attempt_at = 0, updated_at = ?
                   WHERE id = ? AND instance_id = ?""",
                (
                    json.dumps(response or {}, ensure_ascii=False),
                    utc_now(),
                    int(delivery_id),
                    int(instance_id),
                ),
            )
            row = connection.execute(
                "SELECT * FROM gateway_deliveries WHERE id = ?", (int(delivery_id),)
            ).fetchone()
        return self._delivery_payload(row) if row is not None else None

    @staticmethod
    def _delivery_payload(row: Row) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "instance_id": str(row["instance_id"]),
            "idempotency_key": row["idempotency_key"],
            "kind": row["kind"],
            "target": row["target"],
            "status": row["status"],
            "attempts": int(row["attempts"] or 0),
            "max_attempts": int(row["max_attempts"] or 0),
            "payload": _json_loads(row["payload_json"], {}),
            "response": _json_loads(row["response_json"], None),
            "last_error": row["last_error"],
            "next_attempt_at": int(row["next_attempt_at"] or 0),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    # ------------------------------------------------------------------ 限流
    def hit_rate_limit(
        self, *, scope: str, limit: int, window_seconds: int = 60
    ) -> dict[str, Any]:
        self._ensure()
        limit = max(1, int(limit))
        window = max(1, int(window_seconds))
        now_epoch = epoch_now()
        window_start = now_epoch - (now_epoch % window)
        with self._write() as connection:
            cursor = connection.execute(
                """INSERT INTO gateway_rate_limits(scope, window_start, count, updated_at)
                   VALUES (?, ?, 1, ?)
                   ON CONFLICT(scope) DO UPDATE SET
                     count = CASE
                       WHEN gateway_rate_limits.window_start = excluded.window_start
                       THEN gateway_rate_limits.count + 1
                       ELSE 1
                     END,
                     window_start = excluded.window_start,
                     updated_at = excluded.updated_at
                   RETURNING count""",
                (scope, window_start, utc_now()),
            )
            count = int(cursor.fetchone()[0])
        allowed = count <= limit
        reset_at = window_start + window
        return {
            "allowed": allowed,
            "limit": limit,
            "remaining": max(0, limit - count),
            "count": count,
            "retry_after": max(1, reset_at - now_epoch) if not allowed else 0,
            "reset_at": reset_at,
            "window_seconds": window,
        }

    # ------------------------------------------------------------------ 审计
    def audit(
        self,
        *,
        action: str,
        summary: str = "",
        actor: str = "",
        instance_id: int | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        self._ensure()
        with self._write() as connection:
            connection.execute(
                """INSERT INTO gateway_audit_logs
                   (instance_id, actor, action, summary, payload_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    int(instance_id) if instance_id is not None else None,
                    actor,
                    action,
                    summary,
                    json.dumps(payload or {}, ensure_ascii=False),
                    utc_now(),
                ),
            )

    def list_audit(self, *, limit: int = 100) -> list[dict[str, Any]]:
        self._ensure()
        with self._read() as connection:
            rows = connection.execute(
                "SELECT * FROM gateway_audit_logs ORDER BY id DESC LIMIT ?",
                (max(1, min(int(limit), 500)),),
            ).fetchall()
        return [
            {
                "id": str(row["id"]),
                "instance_id": str(row["instance_id"]) if row["instance_id"] is not None else None,
                "actor": row["actor"],
                "action": row["action"],
                "summary": row["summary"],
                "payload": _json_loads(row["payload_json"], {}),
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    # ------------------------------------------------------------------ 清理
    def purge_expired(self) -> dict[str, int]:
        """清理过期 state / 锁 / 旧限流窗口，并按 TTL 分批裁剪审计与终态回调事件。"""
        self._ensure()
        now_dt = datetime.now(UTC)
        now_epoch = epoch_now()
        batch_size = max(1, min(int(getattr(self.config, "purge_batch_size", 1000) or 1000), 1000))
        audit_days = int(getattr(self.config, "audit_retention_days", 90) or 0)
        webhook_days = int(getattr(self.config, "webhook_delivered_retention_days", 30) or 0)
        audit_logs_deleted = 0
        webhook_events_deleted = 0
        with self._write() as connection:
            states = connection.execute(
                "DELETE FROM gateway_oauth_states WHERE expires_at < ?", (now_epoch - 86400,)
            ).rowcount
            locks = connection.execute(
                "DELETE FROM gateway_refresh_locks WHERE expires_at < ?", (now_epoch - 3600,)
            ).rowcount
            limits = connection.execute(
                "DELETE FROM gateway_rate_limits WHERE window_start < ?", (now_epoch - 3600,)
            ).rowcount
            if audit_days > 0:
                audit_cutoff = (
                    (now_dt - timedelta(days=audit_days)).isoformat().replace("+00:00", "Z")
                )
                audit_logs_deleted = connection.execute(
                    "DELETE FROM gateway_audit_logs WHERE id IN ("
                    "SELECT id FROM gateway_audit_logs WHERE created_at < ? ORDER BY id ASC LIMIT ?"
                    ")",
                    (audit_cutoff, batch_size),
                ).rowcount
            if webhook_days > 0:
                wh_cutoff = (
                    (now_dt - timedelta(days=webhook_days)).isoformat().replace("+00:00", "Z")
                )
                webhook_events_deleted = connection.execute(
                    "DELETE FROM gateway_webhook_events WHERE id IN ("
                    "SELECT id FROM gateway_webhook_events "
                    "WHERE status IN ('delivered', 'ignored') AND updated_at < ? "
                    "ORDER BY id ASC LIMIT ?"
                    ")",
                    (wh_cutoff, batch_size),
                ).rowcount
        return {
            "states": int(states),
            "locks": int(locks),
            "rate_limits": int(limits),
            "audit_logs": int(audit_logs_deleted),
            "webhook_events": int(webhook_events_deleted),
        }
