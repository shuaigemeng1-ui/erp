"""独立集成网关设置、租户实例与渠道应用存储 Mixin。"""

from __future__ import annotations

import json
from typing import Any

from app.modules.gateway.database import Row
from app.modules.gateway.store_schema import _json_dumps, _json_loads, utc_now


class GatewayInstancesMixin:
    """运行期开关、租户实例与渠道应用持久化方法。"""

    # ------------------------------------------------------------------ 设置
    def get_setting(self, key: str, default: str = "") -> str:
        self._ensure()
        with self._read() as connection:
            row = connection.execute(
                "SELECT value FROM gateway_settings WHERE key = ?", (key,)
            ).fetchone()
        return str(row["value"]) if row is not None else default

    def set_setting(self, key: str, value: str) -> None:
        self._ensure()
        with self._write() as connection:
            connection.execute(
                """INSERT INTO gateway_settings(key, value, updated_at) VALUES (?, ?, ?)
                   ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
                (key, value, utc_now()),
            )

    def setting_bool(self, key: str, default: bool = False) -> bool:
        raw = self.get_setting(key, "true" if default else "false")
        return raw.strip().lower() in {"1", "true", "yes", "on"}

    def instance_auth_enabled(self) -> bool:
        return self.setting_bool("instance_auth_enabled", self.config.instance_auth_enabled)

    def legacy_tenant_admin_enabled(self) -> bool:
        return self.setting_bool(
            "legacy_tenant_admin_enabled", self.config.legacy_tenant_admin_enabled
        )

    def legacy_oauth_fallback_enabled(self) -> bool:
        return self.setting_bool(
            "legacy_oauth_fallback_enabled", self.config.legacy_oauth_fallback_enabled
        )

    # ------------------------------------------------------------------ 实例
    def create_instance(
        self,
        *,
        instance_uuid: str,
        tenant_id: int,
        name: str,
        channels: list[str],
        environments: list[str],
        store_ids: list[int],
        callback_url: str,
        token_hash: str,
        notes: str = "",
    ) -> dict[str, Any]:
        self._ensure()
        now = utc_now()
        with self._write() as connection:
            cursor = connection.execute(
                """INSERT INTO gateway_instances
                   (instance_uuid, tenant_id, name, status, channels_json, environments_json,
                    store_ids_json, callback_url, token_hash, token_version, notes, created_at, updated_at)
                   VALUES (?, ?, ?, 'active', ?, ?, ?, ?, ?, 1, ?, ?, ?)
                   RETURNING id""",
                (
                    instance_uuid,
                    int(tenant_id),
                    name,
                    _json_dumps(sorted(set(channels))),
                    _json_dumps(sorted(set(environments))),
                    _json_dumps(sorted({int(item) for item in store_ids})),
                    callback_url,
                    token_hash,
                    notes,
                    now,
                    now,
                ),
            )
            instance_id = int(cursor.fetchone()[0])
        return self.get_instance(instance_id) or {}

    def update_instance(self, instance_id: int, **fields: Any) -> dict[str, Any] | None:
        self._ensure()
        allowed = {
            "name": "name",
            "status": "status",
            "channels": "channels_json",
            "environments": "environments_json",
            "store_ids": "store_ids_json",
            "callback_url": "callback_url",
            "notes": "notes",
        }
        updates: list[str] = []
        values: list[Any] = []
        for key, column in allowed.items():
            if key not in fields or fields[key] is None:
                continue
            value = fields[key]
            if key in {"channels", "environments"}:
                value = _json_dumps(sorted({str(item).lower() for item in value}))
            elif key == "store_ids":
                value = _json_dumps(sorted({int(item) for item in value}))
            updates.append(f"{column} = ?")
            values.append(value)
        if not updates:
            return self.get_instance(instance_id)
        updates.append("updated_at = ?")
        values.append(utc_now())
        values.append(int(instance_id))
        with self._write() as connection:
            connection.execute(
                f"UPDATE gateway_instances SET {', '.join(updates)} WHERE id = ?", values
            )
        return self.get_instance(instance_id)

    def rotate_instance_token(self, instance_id: int, token_hash: str) -> dict[str, Any] | None:
        self._ensure()
        with self._write() as connection:
            connection.execute(
                """UPDATE gateway_instances
                   SET token_hash = ?, token_version = token_version + 1, updated_at = ?
                   WHERE id = ?""",
                (token_hash, utc_now(), int(instance_id)),
            )
        return self.get_instance(instance_id)

    def set_instance_status(self, instance_id: int, status: str) -> dict[str, Any] | None:
        return self.update_instance(instance_id, status=status)

    def mark_instance_seen(self, instance_id: int) -> None:
        self._ensure()
        with self._write() as connection:
            connection.execute(
                "UPDATE gateway_instances SET last_seen_at = ?, updated_at = ? WHERE id = ?",
                (utc_now(), utc_now(), int(instance_id)),
            )

    def mark_instance_verified(self, instance_id: int) -> dict[str, Any] | None:
        self._ensure()
        with self._write() as connection:
            connection.execute(
                "UPDATE gateway_instances SET verified_at = ?, updated_at = ? WHERE id = ?",
                (utc_now(), utc_now(), int(instance_id)),
            )
        return self.get_instance(instance_id)

    def get_instance(self, instance_id: int) -> dict[str, Any] | None:
        self._ensure()
        with self._read() as connection:
            row = connection.execute(
                "SELECT * FROM gateway_instances WHERE id = ?", (int(instance_id),)
            ).fetchone()
        return self._instance_payload(row) if row is not None else None

    def get_instance_by_token_hash(self, token_hash: str) -> tuple[dict[str, Any] | None, Row | None]:
        self._ensure()
        with self._read() as connection:
            row = connection.execute(
                "SELECT * FROM gateway_instances WHERE token_hash = ? AND token_hash != ''",
                (token_hash,),
            ).fetchone()
        return (self._instance_payload(row) if row is not None else None), row

    def list_instances(self) -> list[dict[str, Any]]:
        self._ensure()
        with self._read() as connection:
            rows = connection.execute(
                "SELECT * FROM gateway_instances ORDER BY id ASC"
            ).fetchall()
        return [self._instance_payload(row) for row in rows]

    def instance_counts(self) -> dict[str, int]:
        self._ensure()
        with self._read() as connection:
            active = connection.execute(
                "SELECT COUNT(*) FROM gateway_instances WHERE status = 'active'"
            ).fetchone()[0]
            verified = connection.execute(
                "SELECT COUNT(*) FROM gateway_instances WHERE status = 'active' AND verified_at IS NOT NULL"
            ).fetchone()[0]
            total = connection.execute("SELECT COUNT(*) FROM gateway_instances").fetchone()[0]
        return {"total": int(total), "active": int(active), "verified": int(verified)}

    @staticmethod
    def _instance_payload(row: Row) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "instance_uuid": row["instance_uuid"],
            "tenant_id": str(row["tenant_id"]),
            "name": row["name"],
            "status": row["status"],
            "channels": _json_loads(row["channels_json"], []),
            "environments": _json_loads(row["environments_json"], []),
            "store_ids": [str(item) for item in _json_loads(row["store_ids_json"], [])],
            "callback_url": row["callback_url"],
            "token_version": int(row["token_version"] or 0),
            "has_token": bool(row["token_hash"]),
            "notes": row["notes"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "last_seen_at": row["last_seen_at"],
            "verified_at": row["verified_at"],
        }

    # ------------------------------------------------------------------ 渠道应用
    def list_channel_apps(self) -> list[dict[str, Any]]:
        self._ensure()
        with self._read() as connection:
            rows = connection.execute(
                "SELECT * FROM gateway_channel_apps ORDER BY channel, environment"
            ).fetchall()
        return [dict(row) for row in rows]

    def get_channel_app(self, channel: str, environment: str) -> dict[str, Any] | None:
        self._ensure()
        with self._read() as connection:
            row = connection.execute(
                "SELECT * FROM gateway_channel_apps WHERE channel = ? AND environment = ?",
                (channel, environment),
            ).fetchone()
        return dict(row) if row is not None else None

    def upsert_channel_app(
        self,
        *,
        channel: str,
        environment: str,
        app_key: str,
        secret_cipher: str,
        region: str,
        extra: dict[str, Any],
        updated_by: str,
    ) -> None:
        self._ensure()
        with self._write() as connection:
            connection.execute(
                """INSERT INTO gateway_channel_apps
                   (channel, environment, app_key, secret_cipher, region, extra_json, updated_by, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(channel, environment) DO UPDATE SET
                     app_key=excluded.app_key, secret_cipher=excluded.secret_cipher,
                     region=excluded.region, extra_json=excluded.extra_json,
                     updated_by=excluded.updated_by, updated_at=excluded.updated_at""",
                (
                    channel,
                    environment,
                    app_key,
                    secret_cipher,
                    region,
                    json.dumps(extra, ensure_ascii=False),
                    updated_by,
                    utc_now(),
                ),
            )

    def channel_app_count(self) -> int:
        self._ensure()
        with self._read() as connection:
            return int(
                connection.execute("SELECT COUNT(*) FROM gateway_channel_apps").fetchone()[0]
            )

    def stats(self) -> dict[str, int]:
        counts = self.instance_counts()
        return {
            **counts,
            "channel_apps": self.channel_app_count(),
        }
