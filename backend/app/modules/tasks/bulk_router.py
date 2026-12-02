"""大批量异步导入导出路由（202 {task_id} + 进度查询 + 预签名/流式下载）。"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Path
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import CenterDb, TenantCtx, TenantDb
from app.core.access import effective_from_context
from app.core.config import settings
from app.core.errors import AppError, ErrorCode
from app.core.http import ApiEnvelope, accepted
from app.core.permissions import Permission
from app.core.rate_limit import check_sliding_window_rate_limit
from app.modules.tasks import bulk_service, repository
from app.modules.tasks import service as tasks_service
from app.modules.tasks.schemas import AsyncTaskOut

router = APIRouter()


class BulkExportIn(BaseModel):
    """大批量导出请求体。"""

    model_config = ConfigDict(extra="forbid")

    resource: Literal["products", "inventory", "orders"] = Field(description="导出资源类型")
    format: Literal["csv"] = Field(default="csv", description="导出文件格式（当前支持 csv）")
    filters: dict[str, Any] = Field(default_factory=dict, description="可选过滤条件")


class BulkImportIn(BaseModel):
    """大批量导入请求体（支持结构化行列表或 CSV 文本）。"""

    model_config = ConfigDict(extra="forbid")

    resource: Literal["products", "inventory"] = Field(description="导入资源类型")
    rows: list[dict[str, Any]] | None = Field(default=None, description="结构化导入行（最多 5000 行）")
    csv_text: str | None = Field(default=None, description="CSV 文本内容（最多 2MB）")


def task_visible_to_actor(context: TenantCtx, run: Any) -> bool:
    if run is None:
        return False
    effective = effective_from_context(context)
    if tasks_service.scope_covers_target(effective, Permission.TASK_READ, run.store_id):
        return True
    return (
        str(run.job_type or "") in {bulk_service.JOB_BULK_EXPORT, bulk_service.JOB_BULK_IMPORT}
        and run.requested_by is not None
        and int(run.requested_by) == int(context.user_id)
    )


@router.post(
    "/exports",
    status_code=202,
    summary="发起异步批量导出（202 task_id）",
    response_model=ApiEnvelope[AsyncTaskOut],
)
def create_bulk_export(
    tenant_ctx: TenantCtx,
    db: TenantDb,
    payload: BulkExportIn,
) -> Any:
    effective = effective_from_context(tenant_ctx)
    bulk_service.ensure_export_permission(effective, payload.resource, payload.filters)
    check_sliding_window_rate_limit(
        "bulk:export",
        f"{tenant_ctx.tenant_id}:{tenant_ctx.user_id}",
        limit=settings.rate_limit_export_per_minute,
        fail_open=True,
    )
    run_id = bulk_service.request_bulk_export(
        db,
        tenant_id=tenant_ctx.tenant_id,
        resource=payload.resource,
        fmt=payload.format,
        filters=payload.filters,
        actor_id=tenant_ctx.user_id,
    )
    db.commit()
    return accepted({"task_id": str(run_id)})


@router.post(
    "/imports",
    status_code=202,
    summary="发起异步批量导入（202 task_id）",
    response_model=ApiEnvelope[AsyncTaskOut],
)
def create_bulk_import(
    tenant_ctx: TenantCtx,
    db: TenantDb,
    payload: BulkImportIn,
) -> Any:
    effective = effective_from_context(tenant_ctx)
    bulk_service.ensure_import_permission(effective, payload.resource)
    rows = bulk_service.parse_import_rows(rows=payload.rows, csv_text=payload.csv_text)
    check_sliding_window_rate_limit(
        "bulk:import",
        f"{tenant_ctx.tenant_id}:{tenant_ctx.user_id}",
        limit=settings.rate_limit_import_per_minute,
        fail_open=True,
    )
    run_id = bulk_service.request_bulk_import(
        db,
        tenant_id=tenant_ctx.tenant_id,
        resource=payload.resource,
        rows=rows,
        actor_id=tenant_ctx.user_id,
    )
    db.commit()
    return accepted({"task_id": str(run_id)})


@router.get(
    "/tasks/{task_id}/download",
    summary="下载异步导出产物（对象存储预签名跳转或流式响应）",
)
def download_export_result(
    tenant_ctx: TenantCtx,
    db: TenantDb,
    center: CenterDb,
    task_id: str = Path(min_length=1, max_length=64, description="导出任务ID"),
):
    if not task_id.isdigit():
        raise AppError(ErrorCode.TASK_NOT_FOUND)
    run = repository.get_sync_run(db, tenant_ctx.tenant_id, int(task_id))
    if not task_visible_to_actor(tenant_ctx, run):
        raise AppError(ErrorCode.TASK_NOT_FOUND)
    if str(run.job_type or "") != bulk_service.JOB_BULK_EXPORT:
        raise AppError(ErrorCode.NOT_FOUND, "该任务没有可下载导出文件")
    resolved = bulk_service.resolve_export_download(
        db,
        center,
        tenant_id=tenant_ctx.tenant_id,
        run=run,
    )
    if resolved["mode"] == "redirect":
        return RedirectResponse(url=resolved["url"], status_code=302)
    return FileResponse(
        resolved["path"],
        media_type=resolved["content_type"],
        filename=resolved["filename"],
    )
