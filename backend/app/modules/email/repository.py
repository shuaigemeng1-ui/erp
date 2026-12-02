"""平台邮件配置仓储层（中心库）。"""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.email.models_center import EmailProfile


def list_email_profiles(center: Session) -> list[EmailProfile]:
    return list(center.execute(select(EmailProfile).order_by(EmailProfile.id)).scalars().all())


def count_email_profiles(center: Session) -> int:
    return int(center.execute(select(func.count()).select_from(EmailProfile)).scalar_one())


def get_email_profile(
    center: Session, profile_id: int, *, lock: bool = False
) -> EmailProfile | None:
    stmt = select(EmailProfile).where(EmailProfile.id == int(profile_id))
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return center.execute(stmt).scalar_one_or_none()


def list_default_email_profiles(center: Session, *, lock: bool = False) -> list[EmailProfile]:
    stmt = select(EmailProfile).where(EmailProfile.is_default.is_(True))
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return list(center.execute(stmt).scalars().all())


def get_default_email_profile(center: Session) -> EmailProfile | None:
    return center.execute(
        select(EmailProfile)
        .where(EmailProfile.is_default.is_(True))
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
