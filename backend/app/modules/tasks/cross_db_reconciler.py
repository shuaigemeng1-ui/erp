"""跨库一致性两段式操作辅助与 5 分钟周期对账补偿器（严格零外键）。"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.redis import revoke_user_sessions
from app.db.base import utcnow
from app.db.session import tenant_session
from app.modules.tasks.models_center import CrossDbOperation
from app.shared.contracts.channel_registry_port import (
    is_store_disconnected,
    reap_abandoned_channel_reservations_core,
    release_store_registry_rows,
)
from app.shared.cross_db_ops import (
    OP_ACCEPT_INVITATION,
    OP_MEMBER_STATUS_SYNC,
    OP_RELEASE_STORE_REGISTRY,
    OP_RESEND_INVITATION_AUDIT,
    OP_TRANSFER_OWNER,
)

logger = logging.getLogger(__name__)


def _backoff_seconds(attempts: int) -> int:
    return min(3600, 30 * (2 ** max(0, attempts - 1)))


def _replay_operation(center: Session, op: CrossDbOperation) -> None:
    payload = dict(op.payload_json or {})
    tenant_id = int(op.tenant_id)
    from app.modules.identity import repository as identity_repo
    from app.modules.identity import service as identity_service

    route = identity_service.load_tenant_db_route(center, tenant_id)
    if route is None:
        raise RuntimeError(f"租户数据库不可用：tenant_id={tenant_id}")

    if op.op_type == OP_RELEASE_STORE_REGISTRY:
        store_id = int(payload["store_id"])
        with tenant_session(route) as db:
            if not is_store_disconnected(db, tenant_id, store_id):
                return
        release_store_registry_rows(
            center,
            channel=str(payload["channel"]),
            tenant_id=tenant_id,
            store_id=store_id,
        )
        return

    if op.op_type == OP_ACCEPT_INVITATION:
        with tenant_session(route) as db:
            identity_service.apply_invitation_acceptance_tenant(
                db,
                tenant_id=tenant_id,
                membership_id=int(payload["membership_id"]),
                user_id=int(payload["user_id"]),
                user_email=str(payload["email"]),
                bindings=identity_service._bindings_from_json(payload.get("bindings")),
            )
            db.commit()
        identity_service.finalize_invitation_acceptance_center(
            center,
            invitation_id=int(payload["invitation_id"]),
            membership_id=int(payload["membership_id"]),
            user_id=int(payload["user_id"]),
        )
        return

    if op.op_type == OP_RESEND_INVITATION_AUDIT:
        with tenant_session(route) as db:
            identity_service.apply_resend_invitation_tenant(
                db,
                tenant_id=tenant_id,
                invitation_id=int(payload["invitation_id"]),
                previous_invitation_id=int(payload["previous_invitation_id"]),
                email=str(payload["email"]),
                actor_id=int(payload["actor_id"]),
            )
            db.commit()
        return

    if op.op_type == OP_MEMBER_STATUS_SYNC:
        status = str(payload["status"])
        user_id = int(payload["user_id"])
        if status == "disabled":
            revoke_user_sessions(user_id)
        with tenant_session(route) as db:
            identity_service.apply_member_status_tenant(
                db,
                tenant_id=tenant_id,
                member_id=int(payload["member_id"]),
                user_id=user_id,
                status=status,
                actor_id=int(payload["actor_id"]),
            )
            db.commit()
        return

    if op.op_type == OP_TRANSFER_OWNER:
        with tenant_session(route) as db:
            identity_service.apply_transfer_owner_tenant(
                db,
                tenant_id=tenant_id,
                target_member_id=int(payload["target_member_id"]),
                target_user_id=int(payload["target_user_id"]),
                previous_owner_ids=[int(item) for item in (payload.get("previous_owner_ids") or [])],
                actor_user_id=int(payload["actor_user_id"]),
                actor_is_platform_admin=bool(payload.get("actor_is_platform_admin")),
            )
            db.commit()
        # 确保中心库归属与目标一致性
        tenant = identity_repo.get_tenant(center, tenant_id)
        target = identity_repo.get_membership_by_id(center, tenant_id, int(payload["target_member_id"]))
        if tenant is not None and target is not None:
            for owner in identity_repo.list_owner_memberships(center, tenant_id):
                if int(owner.id) != int(target.id):
                    owner.is_owner = False
                    center.add(owner)
            target.is_owner = True
            center.add(target)
            tenant.owner_user_id = int(target.user_id)
            center.add(tenant)
        return

    raise ValueError(f"未知跨库补偿操作类型：{op.op_type}")


def reap_abandoned_channel_reservations(
    center: Session, *, now: datetime | None = None, stale_minutes: int = 30
) -> int:
    """回收超期未保存的 ChannelAccountRegistry(reserved) 占位，防止永久锁死外部店铺。"""
    return reap_abandoned_channel_reservations_core(center, now=now, stale_minutes=stale_minutes)


def run_cross_db_reconciler(
    center: Session, *, now: datetime | None = None, limit: int = 50
) -> dict[str, int]:
    """扫描并补偿待处理的跨库操作与过期预留。"""
    ts = now or utcnow()
    stmt = (
        select(CrossDbOperation)
        .where(
            CrossDbOperation.status == "pending",
            (CrossDbOperation.next_retry_at.is_(None)) | (CrossDbOperation.next_retry_at <= ts),
        )
        .order_by(CrossDbOperation.id.asc())
        .limit(max(1, limit))
        .with_for_update(skip_locked=True)
    )
    rows = list(center.execute(stmt).scalars())
    summary = {"claimed": len(rows), "completed": 0, "retried": 0, "failed": 0, "released_reservations": 0}
    for op in rows:
        op.status = "processing"
        center.add(op)
    if rows:
        center.commit()

    for op in rows:
        op_id = int(op.id)
        try:
            _replay_operation(center, op)
            fresh = center.get(CrossDbOperation, op_id)
            if fresh is not None:
                fresh.status = "completed"
                fresh.completed_at = utcnow()
                fresh.last_error = ""
                center.add(fresh)
            center.commit()
            summary["completed"] += 1
        except Exception as exc:  # noqa: BLE001
            center.rollback()
            fresh = center.get(CrossDbOperation, op_id)
            if fresh is None:
                continue
            fresh.attempts = int(fresh.attempts or 0) + 1
            msg = exc.message if isinstance(exc, AppError) else str(exc)
            fresh.last_error = (msg or type(exc).__name__)[:500]
            if fresh.attempts >= int(fresh.max_attempts or 20):
                fresh.status = "failed"
                summary["failed"] += 1
            else:
                fresh.status = "pending"
                fresh.next_retry_at = utcnow() + timedelta(seconds=_backoff_seconds(fresh.attempts))
                summary["retried"] += 1
            center.add(fresh)
            center.commit()
            logger.warning(
                "跨库补偿重试失败 op_id=%s type=%s tenant=%s attempts=%s",
                op_id,
                fresh.op_type,
                fresh.tenant_id,
                fresh.attempts,
                exc_info=True,
            )

    try:
        summary["released_reservations"] = reap_abandoned_channel_reservations(center, now=ts)
    except Exception:  # noqa: BLE001
        center.rollback()
        logger.warning("回收过期渠道占位失败", exc_info=True)
    return summary
