"""平台对象存储仓储层（中心库）。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.storage.models_center import StorageProfile, SystemSettings


def get_system_settings(
    center: Session, *, lock: bool = False, populate_existing: bool = False
) -> SystemSettings | None:
    if not lock and not populate_existing:
        return center.get(SystemSettings, 1)
    stmt = select(SystemSettings).where(SystemSettings.id == 1)
    if lock:
        stmt = stmt.with_for_update()
    if populate_existing or lock:
        stmt = stmt.execution_options(populate_existing=True)
    return center.execute(stmt).scalar_one_or_none()


def list_storage_profiles(center: Session) -> list[StorageProfile]:
    return list(center.execute(select(StorageProfile).order_by(StorageProfile.id)).scalars())


def get_storage_profile(
    center: Session, profile_id: int, *, lock: bool = False
) -> StorageProfile | None:
    stmt = select(StorageProfile).where(StorageProfile.id == profile_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return center.execute(stmt).scalar_one_or_none()
