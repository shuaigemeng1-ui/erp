"""TikTok Webhook 订单刷新队列 Celery 任务与对账维护。"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, timedelta
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.core.errors import AppError, ErrorCode
from app.modules.channels.constants import CHANNEL_TIKTOK
from app.modules.channels.shopee.client import ShopeeApiError
from app.workers.celery_app import celery_app

logger = logging.getLogger("ventasync.channels.tasks")

TIKTOK_REFRESH_LEASE_SECONDS = 120
TIKTOK_REFRESH_MAX_ATTEMPTS = 8
TIKTOK_REFRESH_WAKE_LIMIT = 50


def _tasks():
    from app.modules.channels import tasks as channel_tasks

    return channel_tasks


class TiktokRefreshError(Exception):
    """订单刷新失败（逐单记录分类：detail_missing/order_no_mismatch/normalize_failed）。"""

    def __init__(self, failure_code: str, message: str = "") -> None:
        self.failure_code = str(failure_code)[:32]
        self.message = str(message or failure_code)[:500]
        super().__init__(self.message)


def _refresh_due_condition(now: Any) -> Any:
    """待领取条件：pending/retry_wait 到期，或 processing 但租约已过期。"""
    from app.modules.channels.models_tenant import TiktokOrderRefreshQueue

    return or_(
        and_(
            TiktokOrderRefreshQueue.status.in_(("pending", "retry_wait")),
            or_(
                TiktokOrderRefreshQueue.next_attempt_at.is_(None),
                TiktokOrderRefreshQueue.next_attempt_at <= now,
            ),
        ),
        and_(
            TiktokOrderRefreshQueue.status == "processing",
            TiktokOrderRefreshQueue.lease_expires_at.is_not(None),
            TiktokOrderRefreshQueue.lease_expires_at <= now,
        ),
    )


def claim_tiktok_refresh_batch(
    db: Session,
    tenant_id: int,
    *,
    now: Any | None = None,
    limit: int = 20,
    lease_owner: str = "tiktok-webhook",
    lease_seconds: int = TIKTOK_REFRESH_LEASE_SECONDS,
) -> list[dict[str, Any]]:
    """短事务领取：SELECT ... FOR UPDATE SKIP LOCKED + 写入 lease_token/generation。

    返回 claim 列表；调用方提交事务后即可在外呼前释放行锁。lease_token 与 generation
    由 Worker 保存，确认/失败写回前必须同时匹配。
    """
    from datetime import datetime

    from app.modules.channels.models_tenant import TiktokOrderRefreshQueue

    timestamp = now or datetime.now(UTC).replace(tzinfo=None)
    batch = max(1, min(int(limit), 50))
    rows = list(
        db.execute(
            select(TiktokOrderRefreshQueue)
            .where(
                TiktokOrderRefreshQueue.tenant_id == int(tenant_id),
                _refresh_due_condition(timestamp),
            )
            .order_by(TiktokOrderRefreshQueue.id.asc())
            .limit(batch)
            .with_for_update(skip_locked=True)
        ).scalars()
    )
    claims: list[dict[str, Any]] = []
    for row in rows:
        token = uuid.uuid4().hex
        row.status = "processing"
        row.lease_owner = str(lease_owner)[:64]
        row.lease_token = token
        row.lease_expires_at = timestamp + timedelta(seconds=max(10, int(lease_seconds)))
        row.attempts = int(row.attempts or 0) + 1
        claims.append(
            {
                "queue_id": int(row.id),
                "tenant_id": int(row.tenant_id),
                "store_id": int(row.store_id),
                "external_order_no": str(row.external_order_no),
                "generation": int(row.generation or 0),
                "lease_token": token,
                "attempts": int(row.attempts or 0),
            }
        )
    db.flush()
    return claims


def _locked_refresh_row(db: Session, claim: dict[str, Any]) -> Any | None:
    from app.modules.channels.models_tenant import TiktokOrderRefreshQueue

    return db.execute(
        select(TiktokOrderRefreshQueue)
        .where(
            TiktokOrderRefreshQueue.id == int(claim["queue_id"]),
            TiktokOrderRefreshQueue.tenant_id == int(claim["tenant_id"]),
        )
        .with_for_update()
    ).scalar_one_or_none()


def refresh_claim_is_current(db: Session, claim: dict[str, Any]) -> bool:
    """校验租约与 generation 是否仍属于本次领取（外呼返回后、写订单前调用）。"""
    row = _locked_refresh_row(db, claim)
    if row is None:
        return False
    return (
        str(row.status or "") == "processing"
        and str(row.lease_token or "") == str(claim["lease_token"])
        and int(row.generation or 0) == int(claim["generation"])
    )


def confirm_tiktok_refresh_success(
    db: Session,
    claim: dict[str, Any],
    *,
    processed_order_ids: list[str] | None = None,
) -> bool:
    """只确认已处理版本：token/generation/status 全部匹配才写 idle 并标记事件 processed。"""
    service = _tasks().service
    row = _locked_refresh_row(db, claim)
    if row is None:
        return False
    if (
        str(row.status or "") != "processing"
        or str(row.lease_token or "") != str(claim["lease_token"])
        or int(row.generation or 0) != int(claim["generation"])
    ):
        logger.info(
            "TikTok refresh confirm skipped (stale version): queue=%s gen=%s/%s",
            claim.get("queue_id"),
            claim.get("generation"),
            getattr(row, "generation", None),
        )
        return False
    row.status = "idle"
    row.processed_generation = int(claim["generation"])
    row.attempts = 0
    row.next_attempt_at = None
    row.lease_owner = None
    row.lease_token = None
    row.lease_expires_at = None
    row.last_error = None
    row.last_failure_code = None
    service.mark_tiktok_webhook_events_processed(
        db,
        int(claim["tenant_id"]),
        store_id=int(claim["store_id"]),
        order_ids=list(processed_order_ids or [claim["external_order_no"]]),
    )
    db.flush()
    return True


def fail_tiktok_refresh(
    db: Session,
    claim: dict[str, Any],
    *,
    error: str,
    failure_code: str,
    now: Any | None = None,
) -> bool:
    """失败写回：仅 token/generation 匹配时生效；超限置 dead，否则退避 retry_wait。"""
    from datetime import datetime

    row = _locked_refresh_row(db, claim)
    if row is None:
        return False
    if (
        str(row.status or "") != "processing"
        or str(row.lease_token or "") != str(claim["lease_token"])
        or int(row.generation or 0) != int(claim["generation"])
    ):
        return False
    timestamp = now or datetime.now(UTC).replace(tzinfo=None)
    attempts = int(row.attempts or 0)
    row.last_error = str(error or failure_code)[:1000]
    row.last_failure_code = str(failure_code or "refresh_failed")[:32]
    row.lease_owner = None
    row.lease_token = None
    row.lease_expires_at = None
    if attempts >= TIKTOK_REFRESH_MAX_ATTEMPTS:
        row.status = "dead"
        row.next_attempt_at = None
    else:
        row.status = "retry_wait"
        row.next_attempt_at = timestamp + timedelta(
            seconds=min(3600, 15 * (2 ** min(attempts, 8)))
        )
    db.flush()
    return True


def _order_identity(order: Any) -> str:
    if not isinstance(order, dict):
        return ""
    for key in ("id", "order_id", "order_sn", "main_order_id"):
        value = str(order.get(key) or "").strip()
        if value:
            return value
    return ""


def _classify_refresh_exception(exc: Exception) -> tuple[str, str]:
    """失败分类（逐单记录）：detail_missing / order_no_mismatch / normalize_failed / api_error。"""
    if isinstance(exc, TiktokRefreshError):
        return exc.failure_code, exc.message
    if isinstance(exc, AppError):
        if exc.code == ErrorCode.ORDER_NOT_FOUND:
            return "detail_missing", exc.message or "订单详情为空"
        if exc.code == ErrorCode.VALIDATION_ERROR:
            return "normalize_failed", exc.message or "订单归一化失败"
    if isinstance(exc, ShopeeApiError):  # 渠道 API 错误（TikTok client 复用同类异常）
        return "api_error", str(exc)
    return "refresh_failed", f"{type(exc).__name__}: {exc}"


@celery_app.task(
    name="app.modules.channels.tasks.process_tiktok_webhook_events",
    max_retries=0,
)
def process_tiktok_webhook_events(tenant_id: int, limit: int = 20) -> dict[str, Any]:
    """领取租户 TikTok 订单刷新队列并定向拉取订单详情（Celery 仅作为唤醒触发器）。

    * 领取：``SELECT ... FOR UPDATE SKIP LOCKED`` 短事务写 lease_token/generation；
    * 外呼：只按 external_order_no 拉取，不持锁；
    * 写订单前：校验 token/generation，旧版本直接跳过（防旧 Worker 覆盖新结果）；
    * 确认：仅匹配版本才置 idle + 标记关联 webhook 事件 processed；失败逐单记录分类。
    """
    from app.shared.contracts.sales_port import call_ingest_platform_orders

    tmod = _tasks()
    service = tmod.service
    result: dict[str, Any] = {
        "tenant_id": int(tenant_id),
        "scanned": 0,
        "processed": 0,
        "failed": 0,
        "stale": 0,
        "errors": [],
    }
    with tmod.job_tenant_context(int(tenant_id)) as (context, db):
        claims = claim_tiktok_refresh_batch(db, context.tenant_id, limit=limit)
        db.commit()
    result["scanned"] = len(claims)
    if not claims:
        return result

    for claim in claims:
        order_no = str(claim["external_order_no"])
        failure_code = ""
        failure_error = ""
        try:
            with tmod.job_tenant_context(int(tenant_id)) as (context, db):
                store = service.get_store_or_raise(db, context.tenant_id, int(claim["store_id"]))
                with tmod.center_session() as center:
                    client = service.build_tiktok_client(center, db, context.tenant_id, store)
                payload = client.get_order_details([order_no])
            data = payload.get("data") if isinstance(payload, dict) else None
            orders = data.get("orders") if isinstance(data, dict) else None
            if not isinstance(orders, list) or not orders:
                raise TiktokRefreshError("detail_missing", "TikTok order detail is empty")
            matched = [item for item in orders if _order_identity(item) == order_no]
            if not matched:
                raise TiktokRefreshError(
                    "order_no_mismatch",
                    f"订单号不匹配：请求 {order_no}，返回 {[_order_identity(item) for item in orders][:5]}",
                )
            with tmod.job_tenant_context(int(tenant_id)) as (context, db):
                if not refresh_claim_is_current(db, claim):
                    db.rollback()
                    result["stale"] += 1
                    continue
                summary = call_ingest_platform_orders(
                    db,
                    tenant_id=context.tenant_id,
                    store_id=int(claim["store_id"]),
                    channel=CHANNEL_TIKTOK,
                    payloads=matched[:1],
                    triggered_by="webhook",
                )
                if int(summary.get("errors") or 0) > 0:
                    raise TiktokRefreshError(
                        "normalize_failed",
                        "订单归一化失败：" + "；".join((summary.get("messages") or [])[:3]),
                    )
            with tmod.job_tenant_context(int(tenant_id)) as (context, db):
                confirmed = confirm_tiktok_refresh_success(
                    db, claim, processed_order_ids=[order_no]
                )
                db.commit()
            if confirmed:
                result["processed"] += 1
            else:
                result["stale"] += 1
        except Exception as exc:  # noqa: BLE001 - 单订单失败不影响其它订单
            failure_code, failure_error = _classify_refresh_exception(exc)
            logger.warning(
                "TikTok order refresh failed: tenant=%s order=%s code=%s error=%s",
                tenant_id,
                order_no,
                failure_code,
                exc,
            )
            failure_applied = False
            try:
                with tmod.job_tenant_context(int(tenant_id)) as (context, db):
                    failure_applied = fail_tiktok_refresh(
                        db,
                        claim,
                        error=failure_error,
                        failure_code=failure_code,
                    )
                    db.commit()
            except Exception:  # noqa: BLE001
                logger.exception("TikTok refresh failure state write failed")
            if failure_applied:
                result["failed"] += 1
                result["errors"].append(
                    {
                        "queue_id": claim["queue_id"],
                        "external_order_no": order_no,
                        "failure_code": failure_code,
                        "error": failure_error[:300],
                    }
                )
            else:
                # 失败写回时发现新事件已递增 generation：旧 Worker 不得覆盖新结果
                result["stale"] += 1
    return result


def scan_due_tiktok_refresh(tenant_id: int, limit: int = TIKTOK_REFRESH_WAKE_LIMIT) -> int:
    """调度进程只读扫描：用 SKIP LOCKED 数一下到期行，不领取、不写租约。"""
    from datetime import datetime

    from app.modules.channels.models_tenant import TiktokOrderRefreshQueue

    tmod = _tasks()
    now = datetime.now(UTC).replace(tzinfo=None)
    with tmod.job_tenant_context(int(tenant_id)) as (context, db):
        rows = list(
            db.execute(
                select(TiktokOrderRefreshQueue.id)
                .where(
                    TiktokOrderRefreshQueue.tenant_id == context.tenant_id,
                    _refresh_due_condition(now),
                )
                .order_by(TiktokOrderRefreshQueue.id.asc())
                .limit(max(1, min(int(limit), 200)))
                .with_for_update(skip_locked=True)
            ).scalars()
        )
        db.rollback()
    return len(rows)


def wake_tiktok_refresh(tenant_id: int) -> dict[str, Any]:
    """调度进程唤醒：有到期行才投递 Celery 任务（Celery 只负责触发 Worker 领取）。"""
    tmod = _tasks()
    due = tmod.scan_due_tiktok_refresh(int(tenant_id))
    woken = False
    if due > 0:
        tmod.dispatch(tmod.process_tiktok_webhook_events, tenant_id=int(tenant_id))
        woken = True
    return {"due": due, "woken": woken}


def reconcile_tiktok_webhook_events_in_db(
    db: Session, tenant_id: int, *, limit: int = 50
) -> dict[str, int]:
    """历史 received 事件按订单对账：已有业务结果补 processed，缺结果重新入队。

    只处理 ``channel=tiktok, status=received``；订单存在即认为业务结果已落库，
    缺订单时检查刷新队列：活跃中则跳过，dead/idle 或缺失则重新入队（generation 递增）。
    """
    from datetime import datetime

    from app.modules.channels.models_tenant import TiktokOrderRefreshQueue
    from app.modules.tasks.models_tenant import WebhookEvent
    from app.shared.contracts.sales_port import list_existing_external_order_nos

    service = _tasks().service
    result = {"scanned": 0, "reconciled": 0, "requeued": 0, "skipped": 0, "mapping_missing": 0}
    rows = list(
        db.execute(
            select(WebhookEvent)
            .where(
                WebhookEvent.tenant_id == int(tenant_id),
                WebhookEvent.channel == CHANNEL_TIKTOK,
                WebhookEvent.status == "received",
            )
            .order_by(WebhookEvent.received_at.asc(), WebhookEvent.id.asc())
            .limit(max(1, min(int(limit), 200)))
            .with_for_update(skip_locked=True)
        ).scalars()
    )
    result["scanned"] = len(rows)
    now = datetime.now(UTC).replace(tzinfo=None)
    for event in rows:
        payload = event.payload if isinstance(event.payload, dict) else {}
        order_ids = [str(item).strip() for item in (payload.get("order_ids") or []) if str(item or "").strip()]
        if not event.store_id:
            result["mapping_missing"] += 1
            continue
        if not order_ids:
            event.status = "ignored"
            event.processed_at = now
            result["skipped"] += 1
            continue
        existing = list_existing_external_order_nos(
            db,
            tenant_id=int(tenant_id),
            store_id=int(event.store_id),
            external_order_nos=order_ids,
        )
        missing = [order_no for order_no in order_ids if order_no not in existing]
        if not missing:
            event.status = "processed"
            event.processed_at = now
            result["reconciled"] += 1
            continue
        for order_no in missing:
            queue_row = db.execute(
                select(TiktokOrderRefreshQueue).where(
                    TiktokOrderRefreshQueue.tenant_id == int(tenant_id),
                    TiktokOrderRefreshQueue.store_id == int(event.store_id),
                    TiktokOrderRefreshQueue.external_order_no == order_no,
                )
            ).scalar_one_or_none()
            if queue_row is not None and str(queue_row.status or "") in service.TIKTOK_REFRESH_STATUS_ACTIVE:
                result["skipped"] += 1
                continue
            service.enqueue_tiktok_order_refresh(
                db,
                int(tenant_id),
                int(event.store_id),
                order_no,
                reason="reconcile_received",
            )
            result["requeued"] += 1
    db.flush()
    return result


def reconcile_tiktok_webhook_events(tenant_id: int, limit: int = 50) -> dict[str, Any]:
    """历史 received 对账入口（调度进程调用，单租户异常自吞并返回）。"""
    tmod = _tasks()
    try:
        with tmod.job_tenant_context(int(tenant_id)) as (context, db):
            summary = reconcile_tiktok_webhook_events_in_db(db, context.tenant_id, limit=limit)
            db.commit()
        return {"tenant_id": int(tenant_id), **summary}
    except Exception:  # noqa: BLE001 - 单租户失败不影响调度轮次
        logger.exception("TikTok webhook 历史对账失败：tenant=%s", tenant_id)
        return {"tenant_id": int(tenant_id), "scanned": 0, "reconciled": 0, "requeued": 0}


def tiktok_refresh_maintenance(tenant_id: int) -> dict[str, Any]:
    """调度进程每 15 秒调用：历史对账 + 到期扫描 + Celery 唤醒（只唤醒，不做业务处理）。"""
    tmod = _tasks()
    reconciliation = tmod.reconcile_tiktok_webhook_events(int(tenant_id))
    wake = tmod.wake_tiktok_refresh(int(tenant_id))
    return {
        "reconciled": int(reconciliation.get("reconciled") or 0),
        "requeued": int(reconciliation.get("requeued") or 0),
        "due": int(wake.get("due") or 0),
        "woken": bool(wake.get("woken")),
    }
