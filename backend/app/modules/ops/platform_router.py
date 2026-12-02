"""平台管理员：服务器与实例运维接口。"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict

from app.api.deps import CenterDb, PlatformAdmin, PlatformViewer
from app.core import auth as auth_core
from app.core import redis as redis_core
from app.core.config import settings
from app.core.context import get_request_id, new_request_id
from app.core.errors import AppError, ErrorCode
from app.core.http import ApiEnvelope, IdStr, PagedEnvelope, PageParams, paged, success
from app.modules.identity import service as identity_service
from app.modules.ops import repository as ops_repo
from app.modules.ops import service
from app.modules.ops.monitoring_router import router as monitoring_router
from app.modules.ops.schemas import (
    AlertAckIn,
    BackupRestoreCheckIn,
    InstanceCreate,
    InstanceUpdate,
    MaintenanceWindowCreate,
    NodeSshConfigIn,
    NodeSshExecIn,
    NodeSshFingerprintConfirmIn,
    NodeSshFingerprintResetIn,
    OperationCreate,
    PlatformStepUpIn,
    ReleaseCreate,
    ReleaseUpdate,
)
from app.modules.ops.webhook_router import router as webhook_router

logger = logging.getLogger("ventasync.ssh")

router = APIRouter(prefix="/platform", tags=["platform-ops"])
# 监控总览路由独立成模块（task-29），这里只做一行接线，避免多人改大文件。
router.include_router(monitoring_router)
# TikTok Webhook 可观测性路由（task-42），同样独立文件接线。
router.include_router(webhook_router)


class OpsStepUpOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    step_up: bool = True
    ttl_seconds: int = 600


class OpsInstanceOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: IdStr
    tenant_id: IdStr | None = None


class OpsNodeOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: IdStr
    instance_id: IdStr | None = None


class OpsSshConfigOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    host: str = ""
    port: int = 22


class OpsSshExecOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    output: str = ""
    exit_status: int | None = None


class OpsNodeSeriesOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    node_id: IdStr
    items: list[dict] = []


class OpsReleaseOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: IdStr
    version: str = ""


class OpsOperationOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: IdStr
    instance_id: IdStr | None = None


class OpsBackupOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: IdStr
    instance_id: IdStr | None = None


class OpsMaintenanceWindowOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: IdStr
    instance_id: IdStr | None = None


class OpsAlertOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: IdStr
    node_id: IdStr | None = None
    instance_id: IdStr | None = None


def _client_ip(request: Request | None) -> str:
    if request is None or request.client is None:
        return ""
    return request.client.host or ""


@router.post("/auth/step-up", summary="平台运维高危操作二次密码认证", response_model=ApiEnvelope[OpsStepUpOut])
def platform_step_up(
    center: CenterDb,
    admin: PlatformAdmin,
    payload: PlatformStepUpIn,
    request: Request,
) -> dict:
    """验证当前平台管理员登录密码并在 Redis 颁发短期高危授权（默认 10 分钟）。"""
    session_id = str(getattr(request.state, "session_id", "") or "")
    if not session_id:
        raise AppError(ErrorCode.AUTH_SESSION_REQUIRED)
    identity_service.verify_step_up_password(
        center, admin.user_id, payload.password, ip=_client_ip(request)
    )
    ttl_seconds = max(60, int(settings.ssh_step_up_ttl_seconds or 600))
    redis_core.store_step_up_grant(session_id, admin.user_id, ttl_seconds=ttl_seconds)
    return success({"step_up": True, "ttl_seconds": ttl_seconds})


@router.get("/instances", summary="租户实例列表", response_model=PagedEnvelope[OpsInstanceOut])
def list_instances(
    center: CenterDb,
    _: PlatformViewer,
    pagination: PageParams = Depends(),
    q: str = Query(default="", max_length=100),
    status: str = Query(default="", max_length=32),
    deployment_mode: str = Query(default="", max_length=16, description="部署模式过滤：shared/independent"),
    migration_status: str = Query(
        default="", max_length=16, description="迁移状态过滤：registered/migrating/migrated/rollback"
    ),
) -> dict:
    data = service.list_instances(
        center,
        page=pagination.page,
        page_size=pagination.page_size,
        q=q,
        status=status,
        deployment_mode=deployment_mode,
        migration_status=migration_status,
    )
    return paged(data["items"], data["total"], data["page"], data["page_size"])


@router.post("/instances", summary="登记租户实例", response_model=ApiEnvelope[OpsInstanceOut])
def create_instance(center: CenterDb, admin: PlatformAdmin, payload: InstanceCreate) -> dict:
    return success(service.create_instance(center, payload, actor_user_id=admin.user_id))


@router.get("/instances/{instance_id}", summary="租户实例详情", response_model=ApiEnvelope[OpsInstanceOut])
def get_instance(center: CenterDb, _: PlatformViewer, instance_id: int) -> dict:
    instance = service.get_instance(center, instance_id)
    tenant = ops_repo.get_tenant(center, instance.tenant_id)
    return success(service.instance_payload(center, instance, tenant.name if tenant else ""))


@router.patch("/instances/{instance_id}", summary="更新租户实例", response_model=ApiEnvelope[OpsInstanceOut])
def update_instance(
    center: CenterDb,
    admin: PlatformAdmin,
    instance_id: int,
    payload: InstanceUpdate,
) -> dict:
    return success(service.update_instance(center, instance_id, payload, actor_user_id=admin.user_id))


@router.get("/instances/{instance_id}/nodes", summary="实例节点列表", response_model=ApiEnvelope[list[OpsNodeOut]])
def list_nodes(center: CenterDb, _: PlatformViewer, instance_id: int) -> dict:
    return success(service.list_nodes(center, instance_id))


@router.post("/instances/{instance_id}/nodes", summary="生成服务器接入令牌", response_model=ApiEnvelope[dict[str, object]])
def create_node_enrollment(
    center: CenterDb, admin: PlatformAdmin, instance_id: int
) -> dict:
    return success(service.create_node_enrollment(center, instance_id, actor_user_id=admin.user_id))


@router.post("/nodes/{node_id}/probe", summary="立即探测节点公网访问", response_model=ApiEnvelope[dict[str, object]])
def probe_node(center: CenterDb, _: PlatformAdmin, node_id: int) -> dict:
    return success(service.probe_node(center, node_id))


@router.get("/nodes/{node_id}/ssh", summary="读取服务器 SSH 配置", response_model=ApiEnvelope[OpsSshConfigOut])
def get_node_ssh(center: CenterDb, _: PlatformAdmin, node_id: int) -> dict:
    return success(service.get_ssh_config(center, node_id))


@router.put("/nodes/{node_id}/ssh", summary="保存服务器 SSH 账号", response_model=ApiEnvelope[OpsSshConfigOut])
def save_node_ssh(
    center: CenterDb,
    admin: PlatformAdmin,
    node_id: int,
    payload: NodeSshConfigIn,
    request: Request,
) -> dict:
    return success(
        service.save_ssh_config(
            center,
            node_id,
            payload,
            actor_user_id=admin.user_id,
            request_id=get_request_id(),
            ip=_client_ip(request),
        )
    )


@router.post("/nodes/{node_id}/ssh/fingerprint/confirm", summary="预置或确认服务器 SSH 主机指纹", response_model=ApiEnvelope[OpsSshConfigOut])
def confirm_node_ssh_fingerprint(
    center: CenterDb,
    admin: PlatformAdmin,
    node_id: int,
    payload: NodeSshFingerprintConfirmIn,
    request: Request,
) -> dict:
    return success(
        service.confirm_ssh_fingerprint_manual(
            center,
            node_id,
            payload.fingerprint,
            actor_user_id=admin.user_id,
            request_id=get_request_id(),
            ip=_client_ip(request),
        )
    )


@router.post("/nodes/{node_id}/ssh/fingerprint/reset", summary="重置服务器 SSH 主机指纹", response_model=ApiEnvelope[OpsSshConfigOut])
def reset_node_ssh_fingerprint(
    center: CenterDb,
    admin: PlatformAdmin,
    node_id: int,
    payload: NodeSshFingerprintResetIn,
    request: Request,
) -> dict:
    """管理员确认后清空主机指纹；重连前必须显式预置确认。"""
    del payload  # 已由模型校验 confirm=true
    return success(
        service.reset_ssh_host_fingerprint(
            center,
            node_id,
            actor_user_id=admin.user_id,
            request_id=get_request_id(),
            ip=_client_ip(request),
        )
    )


@router.post("/nodes/{node_id}/ssh/exec", summary="通过 SSH 执行命令", response_model=ApiEnvelope[OpsSshExecOut])
def exec_node_ssh(
    center: CenterDb,
    admin: PlatformAdmin,
    node_id: int,
    payload: NodeSshExecIn,
    request: Request,
) -> dict:
    session_id = str(getattr(request.state, "session_id", "") or "")
    has_grant = bool(session_id and redis_core.has_step_up_grant(session_id, admin.user_id))
    if not has_grant:
        if payload.confirm_password:
            identity_service.verify_step_up_password(
                center, admin.user_id, payload.confirm_password, ip=_client_ip(request)
            )
            if session_id:
                ttl_seconds = max(60, int(settings.ssh_step_up_ttl_seconds or 600))
                redis_core.store_step_up_grant(session_id, admin.user_id, ttl_seconds=ttl_seconds)
        else:
            raise AppError(
                ErrorCode.STEP_UP_REQUIRED,
                "请先完成二次密码验证后执行 SSH 命令",
            )
    return success(
        service.ssh_execute(
            center,
            node_id,
            payload.command,
            actor_user_id=admin.user_id,
            request_id=get_request_id(),
            ip=_client_ip(request),
        )
    )


@router.get("/nodes/{node_id}/metrics", summary="节点指标趋势", response_model=ApiEnvelope[OpsNodeSeriesOut])
def node_metrics(
    center: CenterDb,
    _: PlatformViewer,
    node_id: int,
    minutes: int = Query(default=60, ge=1, le=43200),
) -> dict:
    return success(service.list_metrics(center, node_id, minutes=minutes))


@router.get("/nodes/{node_id}/aggregates", summary="节点指标聚合趋势", response_model=ApiEnvelope[OpsNodeSeriesOut])
def node_aggregates(
    center: CenterDb,
    _: PlatformViewer,
    node_id: int,
    resolution: str = Query(default="5m", pattern="^(5m|1h)$"),
    hours: int = Query(default=24, ge=1, le=720),
) -> dict:
    return success(service.list_metric_aggregates(center, node_id, resolution=resolution, hours=hours))


@router.get("/nodes/{node_id}/checks", summary="节点公网探测记录", response_model=ApiEnvelope[OpsNodeSeriesOut])
def node_checks(
    center: CenterDb,
    _: PlatformViewer,
    node_id: int,
    limit: int = Query(default=20, ge=1, le=100),
) -> dict:
    return success(service.list_checks(center, node_id, limit=limit))


@router.get("/nodes/{node_id}/probe-latency", summary="节点公网探测耗时历史（按 target）", response_model=ApiEnvelope[OpsNodeSeriesOut])
def node_probe_latency(
    center: CenterDb,
    _: PlatformViewer,
    node_id: int,
    hours: int = Query(default=24, ge=1, le=720, description="回看小时数"),
) -> dict:
    """公网探测耗时（root/healthz/api 分开统计）与业务请求耗时分离展示。"""
    from app.modules.ops import performance

    return success(performance.probe_latency_overview(center, node_id, hours=hours))


@router.get("/metrics/http", summary="管理 API 请求性能（请求量 / 5xx / P95 / P99）", response_model=ApiEnvelope[dict[str, object]])
def http_metrics(
    _: PlatformViewer,
    window_seconds: int = Query(
        default=900, ge=60, le=86400, description="统计窗口（秒），默认 15 分钟"
    ),
    route: str = Query(default="", max_length=200, description="按路由模板过滤"),
    method: str = Query(default="", max_length=16, description="按 HTTP 方法过滤"),
) -> dict:
    """业务请求性能指标（P95/P99 由固定直方图桶计算，Redis 不可用时 degraded）。"""
    from app.modules.ops import performance

    return success(
        performance.http_metrics(
            window_seconds=window_seconds, route=route or None, method=method or None
        )
    )


@router.get("/releases", summary="发布版本列表", response_model=ApiEnvelope[list[OpsReleaseOut]])
def releases(center: CenterDb, _: PlatformViewer) -> dict:
    return success(service.list_releases(center))


@router.post("/releases", summary="登记发布版本", response_model=ApiEnvelope[OpsReleaseOut])
def create_release(center: CenterDb, admin: PlatformAdmin, payload: ReleaseCreate) -> dict:
    return success(service.create_release(center, payload, actor_user_id=admin.user_id))


@router.patch("/releases/{release_id}", summary="更新发布版本（回填 commit/构建信息）", response_model=ApiEnvelope[OpsReleaseOut])
def update_release(
    center: CenterDb, admin: PlatformAdmin, release_id: int, payload: ReleaseUpdate
) -> dict:
    return success(
        service.update_release(center, release_id, payload, actor_user_id=admin.user_id)
    )


@router.get("/operations", summary="运维任务列表", response_model=PagedEnvelope[OpsOperationOut])
def operations(center: CenterDb, _: PlatformViewer, pagination: PageParams = Depends(), instance_id: str = Query(default="", max_length=32)) -> dict:
    data = service.list_operations(center, instance_id=int(instance_id) if instance_id.isdigit() else None, page=pagination.page, page_size=pagination.page_size)
    return paged(data["items"], data["total"], data["page"], data["page_size"])


@router.post("/instances/{instance_id}/operations", summary="创建运维任务", response_model=ApiEnvelope[OpsOperationOut])
def create_operation(center: CenterDb, admin: PlatformAdmin, instance_id: int, payload: OperationCreate) -> dict:
    return success(service.create_operation(center, instance_id, payload, actor_user_id=admin.user_id))


@router.get("/operations/{job_id}", summary="运维任务详情", response_model=ApiEnvelope[OpsOperationOut])
def operation_detail(center: CenterDb, _: PlatformViewer, job_id: int) -> dict:
    return success(service.get_operation(center, job_id))


@router.post("/operations/{job_id}/retry", summary="重试运维任务", response_model=ApiEnvelope[OpsOperationOut])
def retry_operation(center: CenterDb, admin: PlatformAdmin, job_id: int) -> dict:
    return success(service.retry_operation(center, job_id, actor_user_id=admin.user_id))


@router.get("/backups", summary="备份记录列表", response_model=PagedEnvelope[OpsBackupOut])
def backups(center: CenterDb, _: PlatformViewer, pagination: PageParams = Depends(), instance_id: str = Query(default="", max_length=32)) -> dict:
    data = service.list_backups(center, instance_id=int(instance_id) if instance_id.isdigit() else None, page=pagination.page, page_size=pagination.page_size)
    return paged(data["items"], data["total"], data["page"], data["page_size"])


@router.get("/backups/{backup_id}", summary="备份详情", response_model=ApiEnvelope[OpsBackupOut])
def backup_detail(center: CenterDb, _: PlatformViewer, backup_id: int) -> dict:
    return success(service.get_backup(center, backup_id))


@router.post("/backups/{backup_id}/restore-check", summary="记录隔离环境恢复验证结果", response_model=ApiEnvelope[OpsBackupOut])
def backup_restore_check(
    center: CenterDb, admin: PlatformAdmin, backup_id: int, payload: BackupRestoreCheckIn
) -> dict:
    return success(
        service.record_restore_check(
            center,
            backup_id,
            status=payload.status,
            notes=payload.notes,
            actor_user_id=admin.user_id,
        )
    )


@router.get("/instances/{instance_id}/maintenance-windows", summary="实例维护窗口", response_model=ApiEnvelope[list[OpsMaintenanceWindowOut]])
def maintenance_windows(center: CenterDb, _: PlatformViewer, instance_id: int) -> dict:
    return success(service.list_maintenance_windows(center, instance_id))


@router.post("/instances/{instance_id}/maintenance-windows", summary="创建维护窗口", response_model=ApiEnvelope[OpsMaintenanceWindowOut])
def create_maintenance_window(center: CenterDb, admin: PlatformAdmin, instance_id: int, payload: MaintenanceWindowCreate) -> dict:
    return success(service.create_maintenance_window(center, instance_id, payload, actor_user_id=admin.user_id))


@router.delete("/maintenance-windows/{window_id}", summary="删除维护窗口", response_model=ApiEnvelope[dict[str, object]])
def delete_maintenance_window(center: CenterDb, _: PlatformAdmin, window_id: int) -> dict:
    return success(service.delete_maintenance_window(center, window_id))


@router.get("/alerts", summary="告警列表", response_model=PagedEnvelope[OpsAlertOut])
def list_alerts(
    center: CenterDb,
    _: PlatformViewer,
    pagination: PageParams = Depends(),
    status: str = Query(default="", max_length=16),
    node_id: str = Query(default="", max_length=32),
) -> dict:
    node_id_value = int(node_id) if node_id.isdigit() else None
    data = service.list_alerts(
        center,
        status=status,
        node_id=node_id_value,
        page=pagination.page,
        page_size=pagination.page_size,
    )
    return paged(data["items"], data["total"], data["page"], data["page_size"])


@router.post("/alerts/{alert_id}/ack", summary="确认告警", response_model=ApiEnvelope[OpsAlertOut])
def acknowledge_alert(
    center: CenterDb, viewer: PlatformViewer, alert_id: int, payload: AlertAckIn
) -> dict:
    return success(
        service.acknowledge_alert(
            center, alert_id, note=payload.note, actor_user_id=viewer.user_id
        )
    )


@router.websocket("/nodes/{node_id}/ssh/ws")
async def node_ssh_websocket(websocket: WebSocket, node_id: int) -> None:
    """浏览器交互式 SSH 终端：Cookie 鉴权 + 二次认证 + 30s 会话复核 + 15min 空闲 / 1h 上限断开。"""
    import asyncio
    import json
    import threading
    import time

    from starlette.concurrency import run_in_threadpool

    if settings.deployment_mode == "tenant":
        await websocket.close(code=4404)
        return

    request_id = new_request_id()
    origin = websocket.headers.get("origin", "")
    allowed = auth_core.allowed_origins()
    if not allowed or origin not in allowed:
        await websocket.close(code=4403)
        return
    session_id = websocket.cookies.get(settings.session_cookie_name, "")
    payload = (
        await run_in_threadpool(redis_core.read_session, session_id) if session_id else None
    )
    if not payload or auth_core.session_scope(payload) != "platform":
        await websocket.close(code=4401)
        return
    user_id = int(payload.get("user_id") or 0)
    user = (
        await run_in_threadpool(service.load_platform_ssh_user, user_id) if user_id else None
    )
    if user is None or user.status != "active" or not user.is_platform_admin:
        await websocket.close(code=4403)
        return
    step_up_ok = await run_in_threadpool(redis_core.has_step_up_grant, session_id, user_id)
    if not step_up_ok:
        await websocket.accept()
        await websocket.close(code=4428, reason="step_up_required")
        return
    ip = websocket.client.host if websocket.client is not None else ""
    try:
        await run_in_threadpool(service.ssh_prepare_terminal, node_id)
    except AppError as exc:
        await websocket.accept()
        await websocket.send_text(f"\r\n{exc.message}\r\n")
        await websocket.close(code=4404)
        return
    except Exception:
        logger.warning("SSH WS 目标不可用 node=%s", node_id, exc_info=True)
        await websocket.accept()
        await websocket.send_text("\r\n节点当前不可通过 SSH 访问\r\n")
        await websocket.close(code=4404)
        return

    await websocket.accept()
    resources: dict[str, Any] | None = None
    reason = "client_closed"
    started = time.monotonic()
    input_bytes = 0
    max_duration = float(getattr(service, "SSH_WS_MAX_DURATION_SECONDS", 3600))
    try:
        try:
            resources = await run_in_threadpool(
                service.ssh_open_terminal,
                node_id,
                actor_user_id=user_id,
                request_id=request_id,
                ip=ip,
            )
        except AppError as exc:
            details = exc.details if isinstance(exc.details, dict) else {}
            code = (
                4409
                if details.get("reason") in {"fingerprint_mismatch", "fingerprint_required"}
                else 1011
            )
            await websocket.send_text(f"\r\n{exc.message}\r\n")
            await websocket.close(code=code)
            return
        except Exception as exc:  # noqa: BLE001 - 连接异常反馈给终端页面
            logger.exception("SSH WS 连接失败 node=%s", node_id)
            await websocket.send_text(f"\r\nSSH 连接失败：{str(exc)[:300]}\r\n")
            await websocket.close(code=1011)
            return

        channel = resources["channel"]
        loop = asyncio.get_running_loop()

        def reader() -> None:
            while True:
                try:
                    data = channel.recv(4096)
                except TimeoutError:
                    continue
                except Exception:
                    break
                if not data:
                    break
                asyncio.run_coroutine_threadsafe(
                    websocket.send_text(data.decode("utf-8", "replace")), loop
                )
            asyncio.run_coroutine_threadsafe(websocket.close(), loop)

        threading.Thread(target=reader, daemon=True, name=f"ssh-reader-{node_id}").start()
        last_activity = time.monotonic()
        last_check = last_activity
        while True:
            now = time.monotonic()
            if now - started >= max_duration:
                reason = "max_duration"
                try:
                    await websocket.send_text("\r\n单次 SSH 会话已达最大时长，连接已断开。\r\n")
                    await websocket.close(code=4410)
                except Exception:  # pragma: no cover - 对端已断开
                    pass
                break
            if now - last_activity >= service.SSH_WS_IDLE_SECONDS:
                reason = "idle_timeout"
                try:
                    await websocket.send_text("\r\n空闲超过 15 分钟，SSH 连接已断开。\r\n")
                    await websocket.close(code=4410)
                except Exception:  # pragma: no cover - 对端已断开
                    pass
                break
            if now - last_check >= service.SSH_SESSION_RECHECK_SECONDS:
                last_check = now
                ok, check_reason = await run_in_threadpool(
                    service.ssh_session_recheck, session_id, user_id
                )
                if not ok:
                    reason = check_reason or "session_revoked"
                    try:
                        await websocket.send_text("\r\n会话或平台权限已失效，SSH 连接已断开。\r\n")
                        await websocket.close(code=4411)
                    except Exception:  # pragma: no cover - 对端已断开
                        pass
                    break
            wait_seconds = max(
                0.1,
                min(
                    service.SSH_SESSION_RECHECK_SECONDS - (time.monotonic() - last_check),
                    service.SSH_WS_IDLE_SECONDS - (time.monotonic() - last_activity),
                    max_duration - (time.monotonic() - started),
                ),
            )
            try:
                raw = await asyncio.wait_for(websocket.receive_text(), timeout=wait_seconds)
            except TimeoutError:
                continue
            last_activity = time.monotonic()
            try:
                message = json.loads(raw)
            except ValueError:
                input_bytes += len(raw)
                await run_in_threadpool(channel.send, raw)
                continue
            if not isinstance(message, dict):
                input_bytes += len(raw)
                await run_in_threadpool(channel.send, raw)
                continue
            if message.get("type") == "input":
                data = str(message.get("data") or "")
                input_bytes += len(data)
                await run_in_threadpool(channel.send, data)
            elif message.get("type") == "resize":
                cols = max(20, min(500, int(message.get("cols") or 120)))
                rows = max(10, min(200, int(message.get("rows") or 32)))
                await run_in_threadpool(channel.resize_pty, width=cols, height=rows)
    except WebSocketDisconnect:
        reason = "client_disconnected"
    except Exception:  # noqa: BLE001 - 终端异常不能影响其它连接
        logger.exception("SSH WS 会话异常 node=%s", node_id)
        reason = "error"
    finally:
        duration = int(time.monotonic() - started)
        if resources is not None:
            try:
                await run_in_threadpool(
                    service.ssh_close_terminal,
                    resources,
                    actor_user_id=user_id,
                    request_id=request_id,
                    ip=ip,
                    reason=reason,
                    duration_seconds=duration,
                    input_bytes=input_bytes,
                )
            except Exception:  # pragma: no cover - 关闭审计失败不影响资源释放
                logger.exception("SSH WS 关闭审计失败 node=%s", node_id)
