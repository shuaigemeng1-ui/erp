"""渠道外部店铺归属与授权链接端口（SQLAlchemy Core 实现，供 tasks 补偿器使用）。"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import JSON, BigInteger, DateTime, String, column, select, table, update
from sqlalchemy.orm import Session

from app.db.base import utcnow

_STORES = table(
    "stores",
    column("id", BigInteger),
    column("tenant_id", BigInteger),
    column("status", String(32)),
)

_CHANNEL_REGISTRY = table(
    "channel_account_registry",
    column("id", BigInteger),
    column("channel", String(32)),
    column("environment", String(16)),
    column("tenant_id", BigInteger),
    column("store_id", BigInteger),
    column("status", String(16)),
    column("released_at", DateTime),
    column("updated_at", DateTime),
)

_AUTH_LINKS = table(
    "channel_authorization_links",
    column("id", BigInteger),
    column("tenant_id", BigInteger),
    column("channel", String(32)),
    column("status", String(32)),
    column("context", JSON),
)


def is_store_disconnected(db: Session, tenant_id: int, store_id: int) -> bool:
    """检查租户库店铺是否已处于 disconnected 状态。"""
    row = db.execute(
        select(_STORES.c.status).where(
            _STORES.c.tenant_id == int(tenant_id),
            _STORES.c.id == int(store_id),
        )
    ).first()
    return row is not None and str(row[0] or "") == "disconnected"


def release_store_registry_rows(
    center: Session, *, channel: str, tenant_id: int, store_id: int
) -> int:
    """释放中心库外部店铺归属登记（保留行用于追溯）。"""
    now = utcnow()
    result = center.execute(
        update(_CHANNEL_REGISTRY)
        .where(
            _CHANNEL_REGISTRY.c.channel == channel,
            _CHANNEL_REGISTRY.c.tenant_id == int(tenant_id),
            _CHANNEL_REGISTRY.c.store_id == int(store_id),
            _CHANNEL_REGISTRY.c.status != "released",
        )
        .values(status="released", released_at=now, updated_at=now)
    )
    center.flush()
    return int(result.rowcount or 0)


def reap_abandoned_channel_reservations_core(
    center: Session, *, now: datetime | None = None, stale_minutes: int = 30
) -> int:
    """回收超期未保存的 channel_account_registry(reserved) 占位。"""
    ts = now or utcnow()
    cutoff = ts - timedelta(minutes=max(5, stale_minutes))
    reserved_rows = center.execute(
        select(
            _CHANNEL_REGISTRY.c.id,
            _CHANNEL_REGISTRY.c.channel,
            _CHANNEL_REGISTRY.c.environment,
            _CHANNEL_REGISTRY.c.tenant_id,
        ).where(
            _CHANNEL_REGISTRY.c.status == "reserved",
            _CHANNEL_REGISTRY.c.updated_at < cutoff,
        )
    ).all()
    if not reserved_rows:
        return 0
    pending_links = center.execute(
        select(_AUTH_LINKS.c.channel, _AUTH_LINKS.c.context, _AUTH_LINKS.c.tenant_id).where(
            _AUTH_LINKS.c.status == "pending_save"
        )
    ).all()
    active_keys: set[tuple[str, str, int]] = {
        (
            str(ch),
            str((ctx or {}).get("environment") or "") if isinstance(ctx, dict) else "",
            int(tid),
        )
        for ch, ctx, tid in pending_links
        if tid is not None
    }
    release_ids = [
        int(row[0])
        for row in reserved_rows
        if (str(row[1]), str(row[2]), int(row[3] or 0)) not in active_keys
    ]
    if not release_ids:
        return 0
    center.execute(
        update(_CHANNEL_REGISTRY)
        .where(_CHANNEL_REGISTRY.c.id.in_(release_ids))
        .values(status="released", released_at=ts, updated_at=ts)
    )
    center.commit()
    return len(release_ids)


__all__ = [
    "is_store_disconnected",
    "reap_abandoned_channel_reservations_core",
    "release_store_registry_rows",
]
