"""Shopee Webhook 延迟补偿 Celery 任务。"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.security import utc_now
from app.modules.channels.constants import CHANNEL_SHOPEE
from app.workers.celery_app import celery_app

logger = logging.getLogger("ventasync.channels.tasks")

COMPENSATION_LIMIT_DEFAULT = 50
COMPENSATION_LIMIT_MAX = 200


def _tasks():
    from app.modules.channels import tasks as channel_tasks

    return channel_tasks


def _compensate_webhook_event(
    event: Any, tenant_id: int, db: Session, result: dict[str, Any]
) -> None:
    """处理单个未处理事件：安全重投订单同步；失败累计 attempts，超限标记 failed。"""
    service = _tasks().service
    meta = service.compensation_meta(event.payload)
    try:
        attempts = int(meta.get("attempts") or 0)
    except (TypeError, ValueError):
        attempts = 0
    now = utc_now()
    error = ""
    sync_run_id: int | None = None
    if not event.store_id:
        error = "missing_store_id"
    else:
        try:
            # 只创建同步任务（不直接归一化订单）：sales 侧按店铺复用 pending 任务，
            # 订单 / 库存归一化本身按 (tenant, store, external_order_no) 幂等，
            # 因此重复补偿不会重复扣减库存。
            sync_run_id = service.enqueue_order_sync(
                db, tenant_id, int(event.store_id), triggered_by="webhook_retry"
            )
            if sync_run_id is None:
                error = "sales_order_sync_unavailable"
        except AppError as exc:
            error = f"{exc.code.value}: {exc.message}"
        except Exception as exc:  # noqa: BLE001 - 单事件异常不影响同批其他事件
            logger.exception(
                "推送补偿单事件失败：tenant=%s event=%s", tenant_id, getattr(event, "id", None)
            )
            error = f"{exc.__class__.__name__}: {exc}"[:500]
    if sync_run_id is not None:
        event.status = "processed"
        event.processed_at = now
        event.updated_at = now
        event.payload = service.merge_compensation_meta(
            event.payload,
            attempts=attempts,
            last_error="",
            attempted_at=now,
            last_result="processed",
        )
        db.commit()
        result["processed"] += 1
        return
    plan = service.plan_compensation_attempt(attempts, error)
    # enqueue 内部可能抛数据库异常导致会话不可用：先回滚并重新加载事件行，
    # 再写补偿元数据（只写 status / processed_at / payload，不改表结构）。
    try:
        db.rollback()
        refreshed = db.get(type(event), int(event.id)) if getattr(event, "id", None) else None
        if refreshed is not None:
            event = refreshed
    except Exception:  # noqa: BLE001 - 重新加载失败时仍尝试写回原对象
        logger.exception(
            "推送补偿回滚/重载事件失败：tenant=%s event=%s",
            tenant_id,
            getattr(event, "id", None),
        )
    event.status = plan["status"]
    event.updated_at = now
    if plan["failed"]:
        event.processed_at = now
    event.payload = service.merge_compensation_meta(
        event.payload,
        attempts=plan["attempts"],
        last_error=error,
        attempted_at=now,
        last_result=plan["status"],
    )
    db.commit()
    if plan["failed"]:
        result["failed"] += 1
        logger.warning(
            "推送补偿达到上限，标记 failed：tenant=%s event=%s attempts=%s error=%s",
            tenant_id,
            getattr(event, "id", None),
            plan["attempts"],
            error,
        )
    else:
        result["retried"] += 1


def compensate_tenant_webhook_events(
    tenant_id: int, limit: int = COMPENSATION_LIMIT_DEFAULT
) -> dict[str, Any]:
    """补偿单个租户的未处理推送事件（同步函数，调度进程 / Celery 任务共用）。

    扫描 ``webhook_events`` 中 ``status='received'`` 且超过 2 分钟的订单类事件，
    用 ``FOR UPDATE SKIP LOCKED`` 降低并发领取冲突；只更新 status/processed_at/payload
    三列（表归 tasks/sales 模块，不新增列，attempts 记录在 payload 元数据中）。
    单租户异常自吞并记录日志，返回 dict 供调度进程汇总。
    """
    tmod = _tasks()
    service = tmod.service
    result: dict[str, Any] = {
        "tenant_id": int(tenant_id),
        "scanned": 0,
        "processed": 0,
        "retried": 0,
        "failed": 0,
        "skipped": 0,
        "errors": [],
    }
    try:
        from app.modules.tasks.models_tenant import WebhookEvent
    except (ImportError, AttributeError):
        logger.warning("webhook_events 模型不可用，跳过推送补偿：tenant=%s", tenant_id)
        result["skipped"] = 1
        return result
    cutoff = utc_now() - timedelta(seconds=service.WEBHOOK_COMPENSATION_MIN_AGE_SECONDS)
    batch = max(1, min(int(limit), COMPENSATION_LIMIT_MAX))
    try:
        with tmod.job_tenant_context(tenant_id) as (context, db):
            statement = (
                select(WebhookEvent)
                .where(
                    WebhookEvent.tenant_id == context.tenant_id,
                    WebhookEvent.channel == CHANNEL_SHOPEE,
                    WebhookEvent.status == "received",
                    WebhookEvent.event_type.in_(
                        tuple(service.COMPENSATION_ORDER_EVENT_TYPES)
                    ),
                    WebhookEvent.received_at.is_not(None),
                    WebhookEvent.received_at <= cutoff,
                )
                .order_by(WebhookEvent.received_at.asc())
                .limit(batch)
                .with_for_update(skip_locked=True)
            )
            events = list(db.execute(statement).scalars().all())
            result["scanned"] = len(events)
            for event in events:
                _compensate_webhook_event(event, context.tenant_id, db, result)
    except AppError as exc:
        logger.warning(
            "推送补偿跳过：tenant=%s code=%s message=%s",
            tenant_id,
            exc.code.value,
            exc.message,
        )
        result["errors"].append({"code": exc.code.value, "message": exc.message})
    except Exception:  # noqa: BLE001 - 单租户失败不影响调度进程
        logger.exception("推送补偿失败：tenant=%s", tenant_id)
        result["errors"].append({"code": "INTERNAL_ERROR"})
    return result


@celery_app.task(
    name="app.modules.channels.tasks.compensate_webhook_events",
    max_retries=0,
)
def compensate_webhook_events(
    tenant_id: int | None = None, limit: int = COMPENSATION_LIMIT_DEFAULT
) -> dict[str, Any]:
    """补偿入口：指定租户或遍历全部 active 租户（手动 / 运维重投用）。"""
    tmod = _tasks()
    if tenant_id is not None:
        return {"tenants": 1, **compensate_tenant_webhook_events(int(tenant_id), limit)}
    try:
        from app.modules.tasks.tenancy import active_tenant_ids

        tenant_ids = list(active_tenant_ids())
    except (ImportError, NotImplementedError):
        with tmod.center_session() as center:
            rows = center.execute(
                text("SELECT id FROM tenants WHERE status = 'active' ORDER BY id")
            ).all()
        tenant_ids = [int(row[0]) for row in rows]
    summary: dict[str, Any] = {
        "tenants": 0,
        "scanned": 0,
        "processed": 0,
        "retried": 0,
        "failed": 0,
        "skipped": 0,
        "errors": [],
    }
    for current_tenant_id in tenant_ids:
        one = compensate_tenant_webhook_events(int(current_tenant_id), limit)
        summary["tenants"] += 1
        for key in ("scanned", "processed", "retried", "failed", "skipped"):
            summary[key] += int(one.get(key) or 0)
        summary["errors"].extend(one.get("errors") or [])
    return summary
