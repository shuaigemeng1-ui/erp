"""调度进程：扫描各租户 ``sync_schedules``，按间隔投递同步任务。

独立进程运行（不放在 API 副本内）：``python -m app.workers.scheduler``
（Lead 提供的启动脚本会直接调用本模块的 ``main()``）。

职责：

1. 遍历中心库中 active 的租户，逐个打开租户库（连接路由只来自中心库受控映射）；
2. 补齐默认定时配置（订单同步默认 30 分钟）；
3. 扫描到点且启用的配置，创建 ``sync_runs`` 并在同一事务写 Outbox（事务提交后才投递）；
4. 回收长时间卡在 running 的任务（Worker 中断 / 被杀后可人工重试）；
5. 单租户、单轮异常只记录日志，不影响下一轮。

调度进程只做「到点生成任务」，真正的业务执行在 Worker 中完成，并通过
``app.core.context`` 重建 TenantContext。
"""

from __future__ import annotations

import logging
import os
import signal
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.leader import LeaderElector, claim_periodic_slot
from app.db.base import utcnow
from app.db.session import center_session, tenant_session
from app.modules.tasks import instance, repository
from app.modules.tasks import service as tasks_service
from app.modules.tasks.tenancy import active_tenant_ids, load_tenant_route

logger = logging.getLogger("ventasync.tasks.scheduler")

# 调度进程轮询间隔（秒）。TikTok Webhook 刷新队列要求每 15 秒扫描一次。
DEFAULT_TICK_SECONDS = 15
# 单租户一次最多生成的任务数
DEFAULT_BATCH_SIZE = 100


def compute_next_run_at(now: datetime, interval_minutes: int) -> datetime:
    """下一次执行时间（纯函数，供调度与测试共用）。"""
    return tasks_service.next_run_at(now, interval_minutes)


def run_tenant_schedules(
    db: Session, tenant_id: int, *, now: datetime, limit: int = DEFAULT_BATCH_SIZE
) -> dict[str, int]:
    """处理单个租户的一轮到点调度（调用方负责提交事务）。"""
    summary = {"scanned": 0, "created": 0, "reused": 0}
    # 补齐默认配置：新开通租户即使没有配置也能按默认频率拉单
    tasks_service.ensure_default_schedules(db, tenant_id=tenant_id)
    due = repository.due_schedules(db, tenant_id, now, limit=limit)
    summary["scanned"] = len(due)
    for schedule in due:
        if not tasks_service.job_enabled(db, tenant_id, str(schedule.job_type)):
            continue
        store_id = int(schedule.store_id) if schedule.store_id else None
        pending = repository.find_pending_sync_run(db, tenant_id, str(schedule.job_type), store_id)
        tasks_service.request_sync_run(
            db,
            tenant_id=tenant_id,
            job_type=str(schedule.job_type),
            store_id=store_id,
            triggered_by="schedule",
            requested_by=None,
        )
        if pending is None:
            summary["created"] += 1
        else:
            summary["reused"] += 1
        schedule.last_run_at = now
        schedule.next_run_at = compute_next_run_at(now, int(schedule.interval_minutes or 30))
    return summary


def recover_stale_runs_for_tenant(tenant_id: int, *, stale_minutes: int | None = None) -> int:
    """回收中断任务（延迟 import，避免调度进程导入 Celery 任务模块的重量级依赖）。"""
    from app.modules.tasks.tasks import recover_stale_runs

    return recover_stale_runs(tenant_id, stale_minutes=stale_minutes)


def tiktok_refresh_for_tenant(tenant_id: int) -> dict[str, int]:
    """TikTok Webhook 刷新队列维护（通过共享调度钩子调用，未注入时跳过）。"""
    from app.shared.contracts.scheduler_hooks import get_tiktok_refresh_maintenance

    hook = get_tiktok_refresh_maintenance()
    if not callable(hook):
        return {"reconciled": 0, "requeued": 0, "due": 0, "woken": 0}
    try:
        result = hook(int(tenant_id))
    except Exception:  # noqa: BLE001 - 单租户失败不影响调度轮次
        logger.exception("TikTok Webhook 刷新队列维护失败 tenant=%s", tenant_id)
        return {"reconciled": 0, "requeued": 0, "due": 0, "woken": 0}
    return {
        "reconciled": int((result or {}).get("reconciled") or 0),
        "requeued": int((result or {}).get("requeued") or 0),
        "due": int((result or {}).get("due") or 0),
        "woken": int(bool((result or {}).get("woken"))),
    }


def compensate_webhook_events_for_tenant(tenant_id: int) -> tuple[int, int]:
    """回调事件补偿扫描（通过共享调度钩子调用；未注入时跳过，不影响调度）。

    返回 ``(已处理数量, 失败数量)``，供调度日志对账。
    """
    from app.shared.contracts.scheduler_hooks import get_compensate_tenant_webhook_events

    hook = get_compensate_tenant_webhook_events()
    if not callable(hook):
        return 0, 0
    try:
        result = hook(int(tenant_id))
    except Exception:  # noqa: BLE001 - 补偿失败不影响调度轮次
        logger.exception("回调事件补偿失败 tenant=%s", tenant_id)
        return 0, 0
    if isinstance(result, dict):
        processed = int(result.get("processed") or 0) + int(result.get("retried") or 0)
        failed = int(result.get("failed") or 0)
        return processed, failed
    return int(result or 0), 0


def run_once(
    *,
    now: datetime | None = None,
    limit: int = DEFAULT_BATCH_SIZE,
    tenant_ids: list[int] | None = None,
    recover_stale: bool = True,
    compensate_webhooks: bool = True,
    binding: instance.WorkerBinding | None = None,
) -> dict[str, int]:
    """执行一轮调度扫描，返回汇总计数（异常只记录，不抛出）。

    只调度「本实例绑定 + 租户 active + 未独立部署 / 未迁移」的租户；其余跳过并计数，
    避免旧中心 Scheduler 继续为已迁出租户生成任务。
    """
    timestamp = now or utcnow()
    binding = binding if binding is not None else instance.current_binding()
    summary = {
        "tenants": 0,
        "scanned": 0,
        "created": 0,
        "reused": 0,
        "recovered": 0,
        "webhook_compensated": 0,
        "webhook_failed": 0,
        "tiktok_reconciled": 0,
        "tiktok_requeued": 0,
        "tiktok_due": 0,
        "tiktok_woken": 0,
        "skipped_tenants": 0,
        "failed": 0,
    }
    candidates = tenant_ids if tenant_ids is not None else active_tenant_ids()
    allowed, skipped = instance.filter_dispatchable_tenants(
        [int(item) for item in candidates], binding=binding
    )
    summary["skipped_tenants"] = len(skipped)
    if skipped:
        logger.info(
            "调度跳过 %s 个不可调度租户：%s",
            len(skipped),
            ", ".join(f"{item['tenant_id']}:{item.get('reason')}" for item in skipped[:10]),
        )
    for tenant_id in allowed:
        try:
            with center_session() as center:
                route = load_tenant_route(center, int(tenant_id))
            with tenant_session(route) as db:
                tenant_summary = run_tenant_schedules(
                    db, int(tenant_id), now=timestamp, limit=limit
                )
                db.commit()
        except Exception:  # noqa: BLE001 - 单租户失败不影响其它租户
            summary["failed"] += 1
            logger.exception("调度扫描租户 %s 失败", tenant_id)
            continue
        summary["tenants"] += 1
        for key in ("scanned", "created", "reused"):
            summary[key] += tenant_summary[key]
        if recover_stale:
            try:
                summary["recovered"] += recover_stale_runs_for_tenant(int(tenant_id))
            except Exception:  # noqa: BLE001
                logger.exception("回收中断任务失败 tenant=%s", tenant_id)
        if compensate_webhooks:
            compensated, compensation_failed = compensate_webhook_events_for_tenant(int(tenant_id))
            summary["webhook_compensated"] += compensated
            summary["webhook_failed"] += compensation_failed
        tiktok_summary = tiktok_refresh_for_tenant(int(tenant_id))
        for key in ("reconciled", "requeued", "due", "woken"):
            summary[f"tiktok_{key}"] += int(tiktok_summary.get(key) or 0)
    if (
        summary["created"]
        or summary["recovered"]
        or summary["webhook_compensated"]
        or summary["webhook_failed"]
        or summary["tiktok_reconciled"]
        or summary["tiktok_requeued"]
        or summary["tiktok_due"]
        or summary["skipped_tenants"]
        or summary["failed"]
    ):
        logger.info(
            "调度轮次: 绑定=%s 租户=%s 跳过=%s 扫描=%s 新建任务=%s 复用=%s 回收中断=%s "
            "回调补偿=%s 回调补偿失败=%s TikTok对账=%s TikTok重入队=%s TikTok到期=%s TikTok唤醒=%s 失败租户=%s",
            binding.describe(),
            summary["tenants"],
            summary["skipped_tenants"],
            summary["scanned"],
            summary["created"],
            summary["reused"],
            summary["recovered"],
            summary["webhook_compensated"],
            summary["webhook_failed"],
            summary["tiktok_reconciled"],
            summary["tiktok_requeued"],
            summary["tiktok_due"],
            summary["tiktok_woken"],
            summary["failed"],
        )
    return summary


def tick_seconds() -> int:
    """调度轮询间隔（可由配置派生，便于部署时调整）。"""
    return max(5, int(getattr(settings, "outbox_dispatch_interval_seconds", DEFAULT_TICK_SECONDS)))


_CROSS_DB_RECONCILE_INTERVAL_SECONDS = 300
_last_cross_db_reconcile_mono: float = 0.0
_last_retention_mono: float = 0.0


def run_lifecycle_retention_maintenance(
    *, now: datetime | None = None, binding: instance.WorkerBinding | None = None, force: bool = False
) -> dict[str, Any]:
    """按保留周期定时执行大数据表历史清理与可选冷归档。"""
    if not settings.retention_enabled:
        return {}
    global _last_retention_mono
    interval = max(60, int(settings.retention_interval_seconds))
    mono_now = time.monotonic()
    if not force and _last_retention_mono and (mono_now - _last_retention_mono) < interval:
        return {}
    if not force and settings.is_production:
        binding_now = binding if binding is not None else instance.current_binding()
        slot_id = f"retention:{binding_now.deployment_mode}:{binding_now.instance_id or 0}:{binding_now.tenant_id or 0}"
        if not claim_periodic_slot(slot_id, interval):
            _last_retention_mono = mono_now
            return {}
    _last_retention_mono = mono_now

    from app.modules.tasks.retention import run_lifecycle_retention

    binding = binding if binding is not None else instance.current_binding()
    candidates = active_tenant_ids()
    allowed, _ = instance.filter_dispatchable_tenants(
        [int(item) for item in candidates], binding=binding
    )
    res = run_lifecycle_retention(now=now, tenant_ids=allowed)
    logger.info(
        "生命周期保留清理轮次完成: 中心=%s 租户数=%s 归档文件数=%s 错误数=%s",
        res.center,
        len(res.tenants),
        len(res.archived_files),
        len(res.errors),
    )
    return res.as_dict()


def run_cross_db_maintenance(
    *, now: datetime | None = None, binding: instance.WorkerBinding | None = None, force: bool = False
) -> dict[str, int]:
    """每 5 分钟执行一次跨库一致性补偿与过期幂等记录清理。"""
    global _last_cross_db_reconcile_mono
    mono_now = time.monotonic()
    if not force and _last_cross_db_reconcile_mono and (mono_now - _last_cross_db_reconcile_mono) < _CROSS_DB_RECONCILE_INTERVAL_SECONDS:
        return {}
    if not force and settings.is_production:
        binding_now = binding if binding is not None else instance.current_binding()
        slot_id = f"cross_db:{binding_now.deployment_mode}:{binding_now.instance_id or 0}:{binding_now.tenant_id or 0}"
        if not claim_periodic_slot(slot_id, _CROSS_DB_RECONCILE_INTERVAL_SECONDS):
            _last_cross_db_reconcile_mono = mono_now
            return {}
    _last_cross_db_reconcile_mono = mono_now

    from app.modules.audit import repository as audit_repo
    from app.modules.tasks.cross_db_reconciler import run_cross_db_reconciler

    ts = now or utcnow()
    binding = binding if binding is not None else instance.current_binding()
    with center_session() as center:
        summary = run_cross_db_reconciler(center, now=ts)
    purged_idempotency = 0
    try:
        candidates = active_tenant_ids()
        allowed, _ = instance.filter_dispatchable_tenants([int(item) for item in candidates], binding=binding)
        for tenant_id in allowed:
            try:
                with center_session() as center:
                    route = load_tenant_route(center, int(tenant_id))
                with tenant_session(route) as db:
                    deleted = audit_repo.purge_expired_idempotency_records(
                        db, int(tenant_id), before=ts, limit=1000
                    )
                    if deleted:
                        db.commit()
                        purged_idempotency += deleted
            except Exception:  # noqa: BLE001
                logger.warning("清理租户过期幂等记录失败 tenant=%s", tenant_id, exc_info=True)
    except Exception:  # noqa: BLE001
        logger.warning("遍历租户清理过期幂等记录失败", exc_info=True)
    summary["purged_idempotency"] = purged_idempotency
    return summary


def _scheduler_leader_key(binding: instance.WorkerBinding) -> str:
    custom = (getattr(settings, "scheduler_leader_key", "") or "").strip()
    if custom:
        return custom
    return (
        f"scheduler:{binding.deployment_mode}:"
        f"{binding.instance_id or 0}:{binding.tenant_id or 0}"
    )


def _touch_heartbeat_file(path_str: str | None = None) -> None:
    """刷新本地探针心跳文件 mtime（供 Docker Compose healthcheck 检测）。"""
    target_str = (path_str or getattr(settings, "scheduler_heartbeat_file", "") or "").strip()
    if not target_str:
        return
    try:
        target = Path(target_str)
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=str(target.parent), prefix=".sched-hb.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(f"{os.getpid()} {int(time.time())}\n")
            os.replace(tmp_path, target)
        finally:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
    except OSError:
        logger.debug("更新调度器心跳文件失败 path=%s", target_str, exc_info=True)


def install_signal_handlers(stop_event: threading.Event) -> None:
    """捕获 SIGTERM/SIGINT，通知主循环在本轮安全收尾后退出并释放主锁。"""

    def _on_signal(signum: int, _frame: Any) -> None:
        logger.info("调度进程收到停止信号 sig=%s，准备优雅退出", signum)
        stop_event.set()

    for sig_name in ("SIGTERM", "SIGINT"):
        sig = getattr(signal, sig_name, None)
        if sig is None:
            continue
        try:
            if threading.current_thread() is threading.main_thread():
                signal.signal(sig, _on_signal)
        except (ValueError, OSError):
            pass


def _run_leader_tick(*, dispatch_outbox: bool) -> None:
    from app.modules.tasks import outbox

    try:
        run_once()
    except Exception:  # noqa: BLE001
        logger.exception("调度轮次失败")
    try:
        from app.shared.contracts.scheduler_hooks import get_run_center_maintenance

        maint = get_run_center_maintenance()
        if callable(maint):
            with center_session() as center:
                maint(center)
    except Exception:  # noqa: BLE001
        logger.exception("运维监控轮次失败")
    try:
        run_cross_db_maintenance()
    except Exception:  # noqa: BLE001
        logger.exception("跨库一致性补偿轮次失败")
    try:
        run_lifecycle_retention_maintenance()
    except Exception:  # noqa: BLE001
        logger.exception("生命周期保留清理轮次失败")
    if dispatch_outbox:
        try:
            outbox.dispatch_pending()
        except Exception:  # noqa: BLE001
            logger.exception("Outbox 投递轮次失败")


def main(
    dispatch_outbox: bool = True,
    *,
    max_ticks: int | None = None,
    stop_event: threading.Event | None = None,
    elector: LeaderElector | None = None,
) -> int:
    """调度进程入口（阻塞运行，支持 Redis 分布式选主与 SIGTERM 优雅退出）。

    除「到点生成任务」外，同一进程还负责一轮 Outbox 投递；启用分布式选主时，
    同一时刻仅获得主锁的副本执行调度与维护任务，备节点保持心跳并随时接管。
    """
    from app.core.logging import configure_logging

    configure_logging()
    binding = instance.current_binding()
    stop = stop_event or threading.Event()
    install_signal_handlers(stop)

    election_enabled = bool(getattr(settings, "scheduler_leader_election_enabled", True))
    leader_elector = elector
    if leader_elector is None and election_enabled:
        ttl = max(int(getattr(settings, "scheduler_leader_ttl_seconds", 45)), tick_seconds() * 2 + 10)
        leader_elector = LeaderElector(
            _scheduler_leader_key(binding),
            ttl_seconds=ttl,
        )

    logger.info(
        "调度进程启动，绑定=%s，轮询间隔 %s 秒，内置 Outbox 投递=%s，分布式选主=%s",
        binding.describe(),
        tick_seconds(),
        dispatch_outbox,
        election_enabled,
    )
    was_leader: bool | None = None
    ticks = 0
    try:
        while not stop.is_set():
            _touch_heartbeat_file()
            is_leader = True if leader_elector is None else leader_elector.try_acquire_or_renew()
            if was_leader is not is_leader:
                if is_leader:
                    logger.info("调度器成为主节点 leader=%s", getattr(leader_elector, "owner_id", "single"))
                else:
                    logger.info("调度器处于备节点待命状态 key=%s", getattr(leader_elector, "key", "-"))
                was_leader = is_leader
            if is_leader:
                _run_leader_tick(dispatch_outbox=dispatch_outbox)
            ticks += 1
            if max_ticks is not None and ticks >= max_ticks:
                break
            stop.wait(tick_seconds())
        return 0
    except KeyboardInterrupt:  # pragma: no cover - 进程信号
        logger.info("调度进程收到停止信号")
        return 0
    finally:
        stop.set()
        if leader_elector is not None:
            released = leader_elector.release()
            logger.info("调度进程退出：主锁释放=%s", released)


if __name__ == "__main__":  # pragma: no cover - 进程入口
    raise SystemExit(main())
