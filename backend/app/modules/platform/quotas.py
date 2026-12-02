"""套餐额度门禁兼容层（真实实现已迁至 :mod:`app.shared.quotas`）。"""

from __future__ import annotations

from collections.abc import Mapping

from sqlalchemy.orm import Session

from app.shared import quotas as _shared_quotas

center_session = _shared_quotas.center_session


def current_limits(
    center: Session, tenant_id: int, *, lock_tenant: bool = True
) -> dict[str, int | None]:
    return _shared_quotas.current_limits(center, tenant_id, lock_tenant=lock_tenant)


def ensure_member_capacity(center: Session, tenant_id: int, user_id: int) -> None:
    _shared_quotas.ensure_member_capacity(center, tenant_id, user_id)


def ensure_tenant_capacity(db: Session, tenant_id: int, additions: Mapping[str, int]) -> None:
    _shared_quotas.ensure_tenant_capacity(db, tenant_id, additions)


__all__ = [
    "center_session",
    "current_limits",
    "ensure_member_capacity",
    "ensure_tenant_capacity",
]
