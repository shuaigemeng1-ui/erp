"""大批量异步导入导出服务（202 {task_id} + 进度轮询 + 预签名/流式下载，严格零外键）。

* 复用 ``sync_runs``（``job_type="bulk_export"|"bulk_import"``）、``outbox_events`` 与 ``files``；
* 遵循 L0–L8 单向分层：``tasks``(L5) 可导入 ``storage``/``audit``(L0)、``access``(L1)、
  ``identity``(L2)、``catalog``(L3)、``inventory``(L4)，订单导出通过 ``app.shared.contracts.sales_port`` 回调 ``sales``(L7)。
"""

from __future__ import annotations

import csv
import io
import logging
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.access import EffectivePermissions
from app.core.config import settings
from app.core.errors import AppError, ErrorCode
from app.core.permissions import SCOPE_STOCK_PLACES, SCOPE_STORES, Permission
from app.modules.access import service as access_service
from app.modules.audit.service import record as record_audit
from app.modules.catalog.models_tenant import Product, ProductSku, SkuIdentifier
from app.modules.identity import service as identity_service
from app.modules.inventory import service as inventory_service
from app.modules.inventory.models_tenant import InventoryBalance, StockPlace
from app.modules.storage import service as storage_service
from app.modules.storage.models_tenant import FileRecord
from app.modules.tasks import repository as tasks_repo
from app.modules.tasks import service as tasks_service
from app.modules.tasks.models_tenant import SyncRun
from app.shared.contracts import sales_port

logger = logging.getLogger("ventasync.tasks.bulk")

JOB_BULK_EXPORT = "bulk_export"
JOB_BULK_IMPORT = "bulk_import"
EVENT_BULK_EXPORT_REQUESTED = "bulk.export.requested"
EVENT_BULK_IMPORT_REQUESTED = "bulk.import.requested"

EXPORT_RESOURCES: tuple[str, ...] = ("products", "inventory", "orders")
IMPORT_RESOURCES: tuple[str, ...] = ("products", "inventory")
MAX_EXPORT_ROWS = 50000
MAX_IMPORT_ROWS = 5000
MAX_IMPORT_CSV_BYTES = 2 * 1024 * 1024

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def csv_safe_cell(value: Any) -> str:
    """转义 CSV 公式注入字符（= / + / - / @ / Tab / CR）。"""
    text = "" if value is None else str(value)
    if text.startswith(_FORMULA_PREFIXES):
        return f"'{text}"
    return text


def _load_effective(center: Session, db: Session, tenant_id: int, actor_id: int | None) -> EffectivePermissions | None:
    if not actor_id:
        return None
    access = identity_service.load_tenant_access(center, int(tenant_id), int(actor_id))
    if access is None or access.tenant_status != "active" or access.member_status != "active":
        raise AppError(ErrorCode.PERMISSION_DENIED, "任务执行身份已失效")
    snapshot = access_service.load_access_snapshot(db, int(tenant_id), int(access.member_id))
    return snapshot.effective


def ensure_export_permission(effective: EffectivePermissions, resource: str, filters: dict[str, Any] | None = None) -> None:
    if resource == "products":
        if not effective.has(Permission.CATALOG_PRODUCT_READ):
            raise AppError(ErrorCode.PERMISSION_DENIED)
        return
    if resource == "inventory":
        if not effective.has(Permission.INVENTORY_READ):
            raise AppError(ErrorCode.PERMISSION_DENIED)
        allowed = effective.allowed_ids(Permission.INVENTORY_READ, SCOPE_STOCK_PLACES)
        if allowed is not None and len(allowed) == 0:
            raise AppError(ErrorCode.PERMISSION_DENIED)
        flt = filters or {}
        if flt.get("stock_place_id") is not None and allowed is not None:
            if int(flt["stock_place_id"]) not in allowed:
                raise AppError(ErrorCode.PERMISSION_DENIED)
        return
    if resource == "orders":
        if not effective.has(Permission.ORDER_READ):
            raise AppError(ErrorCode.PERMISSION_DENIED)
        allowed_stores = effective.allowed_ids(Permission.ORDER_READ, SCOPE_STORES)
        if allowed_stores is not None and len(allowed_stores) == 0:
            raise AppError(ErrorCode.PERMISSION_DENIED)
        flt = filters or {}
        if flt.get("store_id") is not None and allowed_stores is not None:
            if int(flt["store_id"]) not in allowed_stores:
                raise AppError(ErrorCode.PERMISSION_DENIED)
        return
    raise AppError(ErrorCode.VALIDATION_ERROR, f"不支持的导出资源类型: {resource}")


def ensure_import_permission(effective: EffectivePermissions, resource: str) -> None:
    if resource == "products":
        if not (effective.has(Permission.CATALOG_PRODUCT_CREATE) or effective.has(Permission.CATALOG_PRODUCT_UPDATE)):
            raise AppError(ErrorCode.PERMISSION_DENIED)
        return
    if resource == "inventory":
        if not effective.has(Permission.INVENTORY_ADJUST):
            raise AppError(ErrorCode.PERMISSION_DENIED)
        allowed = effective.allowed_ids(Permission.INVENTORY_ADJUST, SCOPE_STOCK_PLACES)
        if allowed is not None and len(allowed) == 0:
            raise AppError(ErrorCode.PERMISSION_DENIED)
        return
    raise AppError(ErrorCode.VALIDATION_ERROR, f"不支持的导入资源类型: {resource}")


def parse_import_rows(*, rows: list[dict[str, Any]] | None, csv_text: str | None) -> list[dict[str, Any]]:
    """标准化导入输入（JSON 行列表或 CSV 文本），并强制行数/体积上限。"""
    if rows is not None and len(rows) > 0:
        if len(rows) > MAX_IMPORT_ROWS:
            raise AppError(ErrorCode.VALIDATION_ERROR, f"单次最多导入 {MAX_IMPORT_ROWS} 行")
        return [dict(item) for item in rows]
    text_data = (csv_text or "").strip()
    if not text_data:
        raise AppError(ErrorCode.VALIDATION_ERROR, "请提供 rows 或 csv_text 导入数据")
    if len(text_data.encode("utf-8")) > MAX_IMPORT_CSV_BYTES:
        raise AppError(ErrorCode.VALIDATION_ERROR, "导入 CSV 文本不能超过 2MB")
    reader = csv.DictReader(io.StringIO(text_data))
    if not reader.fieldnames:
        raise AppError(ErrorCode.VALIDATION_ERROR, "CSV 缺少表头")
    parsed: list[dict[str, Any]] = []
    for item in reader:
        cleaned = {str(k).strip(): (v.strip() if isinstance(v, str) else v) for k, v in item.items() if k is not None}
        if any(str(v or "").strip() for v in cleaned.values()):
            parsed.append(cleaned)
        if len(parsed) > MAX_IMPORT_ROWS:
            raise AppError(ErrorCode.VALIDATION_ERROR, f"单次最多导入 {MAX_IMPORT_ROWS} 行")
    if not parsed:
        raise AppError(ErrorCode.VALIDATION_ERROR, "导入数据为空")
    return parsed


def request_bulk_export(
    db: Session,
    *,
    tenant_id: int,
    resource: str,
    fmt: str = "csv",
    filters: dict[str, Any] | None = None,
    actor_id: int,
) -> int:
    """登记异步导出任务并写 Outbox，返回 sync_runs.id 作为 202 task_id。"""
    clean_res = (resource or "").strip().lower()
    if clean_res not in EXPORT_RESOURCES:
        raise AppError(ErrorCode.VALIDATION_ERROR, f"不支持的导出资源类型: {resource}")
    clean_fmt = (fmt or "csv").strip().lower()
    if clean_fmt != "csv":
        raise AppError(ErrorCode.VALIDATION_ERROR, "当前仅支持 csv 格式导出")
    flt = dict(filters or {})
    store_id = int(flt["store_id"]) if flt.get("store_id") is not None else None

    run = SyncRun(
        tenant_id=int(tenant_id),
        job_type=JOB_BULK_EXPORT,
        store_id=store_id,
        status=tasks_service.RUN_PENDING,
        triggered_by="manual",
        requested_by=int(actor_id),
        cursor=f"resource:{clean_res}",
    )
    db.add(run)
    db.flush()
    run_id = int(run.id)
    tasks_service.enqueue_outbox(
        db,
        tenant_id=int(tenant_id),
        event_type=EVENT_BULK_EXPORT_REQUESTED,
        aggregate_type="sync_run",
        aggregate_id=run_id,
        payload={
            "sync_run_id": run_id,
            "tenant_id": int(tenant_id),
            "resource": clean_res,
            "format": clean_fmt,
            "filters": flt,
            "requested_by": int(actor_id),
        },
    )
    record_audit(
        db,
        tenant_id=int(tenant_id),
        action="task.bulk_export.request",
        resource_type="sync_run",
        resource_id=run_id,
        actor_id=int(actor_id),
        summary=f"提交异步导出任务：{clean_res}",
        payload={"resource": clean_res, "format": clean_fmt},
    )
    return run_id


def request_bulk_import(
    db: Session,
    *,
    tenant_id: int,
    resource: str,
    rows: list[dict[str, Any]],
    actor_id: int,
) -> int:
    """登记异步导入任务并写 Outbox，返回 sync_runs.id 作为 202 task_id。"""
    clean_res = (resource or "").strip().lower()
    if clean_res not in IMPORT_RESOURCES:
        raise AppError(ErrorCode.VALIDATION_ERROR, f"不支持的导入资源类型: {resource}")
    run = SyncRun(
        tenant_id=int(tenant_id),
        job_type=JOB_BULK_IMPORT,
        store_id=None,
        status=tasks_service.RUN_PENDING,
        triggered_by="manual",
        requested_by=int(actor_id),
        cursor=f"resource:{clean_res}",
    )
    db.add(run)
    db.flush()
    run_id = int(run.id)
    tasks_service.enqueue_outbox(
        db,
        tenant_id=int(tenant_id),
        event_type=EVENT_BULK_IMPORT_REQUESTED,
        aggregate_type="sync_run",
        aggregate_id=run_id,
        payload={
            "sync_run_id": run_id,
            "tenant_id": int(tenant_id),
            "resource": clean_res,
            "rows": rows,
            "requested_by": int(actor_id),
        },
    )
    record_audit(
        db,
        tenant_id=int(tenant_id),
        action="task.bulk_import.request",
        resource_type="sync_run",
        resource_id=run_id,
        actor_id=int(actor_id),
        summary=f"提交异步导入任务：{clean_res}（{len(rows)} 行）",
        payload={"resource": clean_res, "row_count": len(rows)},
    )
    return run_id


def _build_products_export(db: Session, tenant_id: int, *, can_view_cost: bool, filters: dict[str, Any]) -> tuple[list[str], list[list[Any]]]:
    stmt = (
        select(Product, ProductSku)
        .join(ProductSku, (ProductSku.product_id == Product.id) & (ProductSku.tenant_id == Product.tenant_id))
        .where(Product.tenant_id == int(tenant_id))
    )
    if filters.get("status"):
        stmt = stmt.where(Product.status == str(filters["status"]).strip())
    stmt = stmt.order_by(Product.id.desc(), ProductSku.id.asc()).limit(MAX_EXPORT_ROWS)
    rows = db.execute(stmt).all()
    headers = ["product_id", "product_code", "product_name", "brand", "category", "status", "sku_id", "sku_code", "sku_name", "price"]
    if can_view_cost:
        headers.extend(["cost_currency", "cost_amount", "guidance_cost", "average_cost"])
    output: list[list[Any]] = []
    for prod, sku in rows:
        line: list[Any] = [
            str(prod.id), prod.code, prod.name, prod.brand or "", prod.category or "", prod.status,
            str(sku.id), sku.sku_code, sku.name, str(sku.price),
        ]
        if can_view_cost:
            line.extend([
                prod.cost_currency,
                str(sku.cost_amount if sku.cost_amount is not None else (prod.cost_amount or "")),
                str(sku.guidance_cost or ""),
                str(sku.average_cost or ""),
            ])
        output.append(line)
    return headers, output


def _build_inventory_export(
    db: Session,
    tenant_id: int,
    *,
    allowed_place_ids: frozenset[int] | None,
    filters: dict[str, Any],
) -> tuple[list[str], list[list[Any]]]:
    headers = ["stock_place_id", "stock_place_code", "stock_place_name", "sku_id", "sku_code", "sku_name", "available_quantity", "reserved_quantity"]
    if allowed_place_ids is not None and len(allowed_place_ids) == 0:
        return headers, []
    stmt = (
        select(InventoryBalance, StockPlace, ProductSku)
        .join(StockPlace, (StockPlace.id == InventoryBalance.stock_place_id) & (StockPlace.tenant_id == InventoryBalance.tenant_id))
        .join(ProductSku, (ProductSku.id == InventoryBalance.sku_id) & (ProductSku.tenant_id == InventoryBalance.tenant_id))
        .where(InventoryBalance.tenant_id == int(tenant_id))
    )
    if allowed_place_ids is not None:
        stmt = stmt.where(InventoryBalance.stock_place_id.in_(sorted(int(x) for x in allowed_place_ids)))
    if filters.get("stock_place_id") is not None:
        stmt = stmt.where(InventoryBalance.stock_place_id == int(filters["stock_place_id"]))
    stmt = stmt.order_by(InventoryBalance.id.desc()).limit(MAX_EXPORT_ROWS)
    output: list[list[Any]] = []
    for bal, place, sku in db.execute(stmt).all():
        output.append([
            str(place.id), place.code, place.name,
            str(sku.id), sku.sku_code, sku.name,
            int(bal.available_quantity), int(bal.reserved_quantity),
        ])
    return headers, output


def _build_orders_export(
    db: Session,
    tenant_id: int,
    *,
    allowed_store_ids: frozenset[int] | None,
    filters: dict[str, Any],
) -> tuple[list[str], list[list[Any]]]:
    headers = ["order_id", "store_id", "channel", "external_order_no", "status", "platform_status", "currency", "total_amount", "buyer_name", "placed_at", "abnormal_reason"]
    items = sales_port.call_export_orders_rows(
        db,
        int(tenant_id),
        filters=filters,
        allowed_store_ids=allowed_store_ids,
        max_rows=MAX_EXPORT_ROWS,
    )
    output = [[item.get(col, "") for col in headers] for item in items]
    return headers, output


def _render_csv_bytes(headers: list[str], rows: list[list[Any]]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    for row in rows:
        writer.writerow([csv_safe_cell(cell) for cell in row])
    return buf.getvalue().encode("utf-8-sig")


def execute_bulk_export(
    db: Session,
    center: Session,
    *,
    tenant_id: int,
    sync_run_id: int,
    resource: str,
    fmt: str = "csv",
    filters: dict[str, Any] | None = None,
    actor_id: int | None = None,
) -> dict[str, Any]:
    """执行异步导出，生成 CSV 文件（优先对象存储，未配置回落受控本地导出目录）并关联 FileRecord。"""
    del fmt
    run = tasks_repo.get_sync_run(db, int(tenant_id), int(sync_run_id))
    if run is None:
        return {"status": "ignored", "reason": "task_not_found"}
    effective = _load_effective(center, db, int(tenant_id), actor_id or run.requested_by)
    flt = dict(filters or {})
    if effective is not None:
        ensure_export_permission(effective, resource, flt)

    if resource == "products":
        can_view_cost = bool(effective is None or effective.has(Permission.CATALOG_COST_READ))
        headers, rows = _build_products_export(db, int(tenant_id), can_view_cost=can_view_cost, filters=flt)
    elif resource == "inventory":
        allowed_places = effective.allowed_ids(Permission.INVENTORY_READ, SCOPE_STOCK_PLACES) if effective else None
        headers, rows = _build_inventory_export(db, int(tenant_id), allowed_place_ids=allowed_places, filters=flt)
    elif resource == "orders":
        allowed_stores = effective.allowed_ids(Permission.ORDER_READ, SCOPE_STORES) if effective else None
        headers, rows = _build_orders_export(db, int(tenant_id), allowed_store_ids=allowed_stores, filters=flt)
    else:
        raise AppError(ErrorCode.VALIDATION_ERROR, f"不支持的导出资源类型: {resource}")

    csv_bytes = _render_csv_bytes(headers, rows)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    filename = f"{resource}_t{int(tenant_id)}_{stamp}_{uuid4().hex[:8]}.csv"
    object_key = f"exports/{int(tenant_id)}/{filename}"

    storage_provider = "local"
    storage_profile_id: int | None = None
    url: str | None = None
    stored_key = object_key

    if storage_service.has_default_storage(center):
        uploaded = storage_service.upload_scoped_object(
            center,
            object_key=object_key,
            data=csv_bytes,
            content_type="text/csv; charset=utf-8",
            allowed_prefixes=(f"exports/{int(tenant_id)}/",),
            public_read=False,
        )
        storage_provider = uploaded.provider
        storage_profile_id = uploaded.profile_id
        stored_key = uploaded.object_key
        url = uploaded.url
    else:
        root = Path(settings.catalog_media_dir).resolve()
        target = (root / object_key).resolve()
        if not target.is_relative_to(root):
            raise AppError(ErrorCode.VALIDATION_ERROR, "导出路径不合法")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(csv_bytes)

    file_row = FileRecord(
        tenant_id=int(tenant_id),
        object_key=stored_key,
        filename=filename,
        content_type="text/csv; charset=utf-8",
        size_bytes=len(csv_bytes),
        uploaded_by=int(actor_id or run.requested_by or 0) or None,
        status="active",
        storage_profile_id=storage_profile_id,
        storage_provider=storage_provider,
        url=url,
    )
    db.add(file_row)
    db.flush()
    run.cursor = f"file:{int(file_row.id)}"
    tasks_service.mark_run_finished(
        db,
        run,
        status=tasks_service.RUN_SUCCEEDED,
        total_processed=len(rows),
        error_message="",
    )
    return {
        "status": tasks_service.RUN_SUCCEEDED,
        "total_processed": len(rows),
        "file_id": str(file_row.id),
        "filename": filename,
    }


def _import_product_row(
    db: Session,
    *,
    tenant_id: int,
    row: dict[str, Any],
    effective: EffectivePermissions | None,
) -> None:
    code = str(row.get("code") or row.get("product_code") or "").strip()
    name = str(row.get("name") or row.get("product_name") or "").strip()
    if not code or not name:
        raise ValueError("商品导入行缺少 code 或 name")
    sku_code = str(row.get("sku_code") or code).strip()
    raw_price = row.get("base_price") or row.get("price") or "0"
    try:
        price = Decimal(str(raw_price))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"价格格式不合法: {raw_price}") from exc
    if price < 0:
        raise ValueError("价格不能为负数")

    existing = db.execute(
        select(Product).where(Product.tenant_id == int(tenant_id), Product.code == code)
    ).scalar_one_or_none()
    if existing is None:
        if effective is not None and not effective.has(Permission.CATALOG_PRODUCT_CREATE):
            raise ValueError("无新建商品权限")
        product = Product(
            tenant_id=int(tenant_id),
            code=code[:64],
            name=name[:200],
            brand=(str(row.get("brand")).strip()[:100] if row.get("brand") else None),
            category=(str(row.get("category")).strip()[:100] if row.get("category") else None),
            base_price=price,
            status="active",
        )
        db.add(product)
        db.flush()
        sku = ProductSku(
            tenant_id=int(tenant_id),
            product_id=int(product.id),
            sku_code=sku_code[:64],
            name=str(row.get("sku_name") or name).strip()[:200],
            price=price,
            status="active",
        )
        db.add(sku)
        db.flush()
        db.add(
            SkuIdentifier(
                tenant_id=int(tenant_id),
                sku_id=int(sku.id),
                identifier=sku.sku_code,
                normalized_identifier=sku.sku_code.strip().lower(),
                kind="primary",
                is_active=True,
            )
        )
    else:
        if effective is not None and not effective.has(Permission.CATALOG_PRODUCT_UPDATE):
            raise ValueError("无修改商品权限")
        existing.name = name[:200]
        if row.get("brand") is not None:
            existing.brand = str(row.get("brand")).strip()[:100] or None
        if row.get("category") is not None:
            existing.category = str(row.get("category")).strip()[:100] or None
        existing.base_price = price
        existing.version = int(existing.version or 1) + 1
    db.flush()


def _import_inventory_row(
    db: Session,
    *,
    tenant_id: int,
    sync_run_id: int,
    actor_id: int | None,
    row: dict[str, Any],
    effective: EffectivePermissions | None,
    default_place: StockPlace | None,
) -> None:
    sku_code = str(row.get("sku_code") or "").strip()
    if not sku_code:
        raise ValueError("库存导入行缺少 sku_code")
    try:
        delta = int(row["quantity_change"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("quantity_change 必须为整数") from exc

    sku = db.execute(
        select(ProductSku).where(ProductSku.tenant_id == int(tenant_id), ProductSku.sku_code == sku_code)
    ).scalar_one_or_none()
    if sku is None:
        raise ValueError(f"SKU 不存在: {sku_code}")

    place = default_place
    if row.get("stock_place_id"):
        place = db.execute(
            select(StockPlace).where(
                StockPlace.tenant_id == int(tenant_id),
                StockPlace.id == int(row["stock_place_id"]),
                StockPlace.status == "active",
            )
        ).scalar_one_or_none()
    elif row.get("stock_place_code"):
        place = db.execute(
            select(StockPlace).where(
                StockPlace.tenant_id == int(tenant_id),
                StockPlace.code == str(row["stock_place_code"]).strip(),
                StockPlace.status == "active",
            )
        ).scalar_one_or_none()
    if place is None:
        raise ValueError("目标库存地点不存在或已停用")
    if effective is not None and not effective.covers(Permission.INVENTORY_ADJUST, stock_place_id=int(place.id)):
        raise ValueError(f"无权操作库存地点: {place.code}")

    inventory_service.apply_balance_delta(
        db,
        tenant_id=int(tenant_id),
        sku_id=int(sku.id),
        stock_place_id=int(place.id),
        quantity_change=delta,
        movement_type=inventory_service.MovementType.MANUAL_ADJUST.value,
        reference_type="bulk_import",
        reference_id=int(sync_run_id),
        operator_id=actor_id,
        note=str(row.get("note") or "批量导入调整")[:255],
        allow_negative=False,
    )


def execute_bulk_import(
    db: Session,
    center: Session,
    *,
    tenant_id: int,
    sync_run_id: int,
    resource: str,
    rows: list[dict[str, Any]],
    actor_id: int | None = None,
) -> dict[str, Any]:
    """执行异步批量导入，逐行 savepoint 隔离错误并生成汇总状态。"""
    run = tasks_repo.get_sync_run(db, int(tenant_id), int(sync_run_id))
    if run is None:
        return {"status": "ignored", "reason": "task_not_found"}
    effective = _load_effective(center, db, int(tenant_id), actor_id or run.requested_by)
    if effective is not None:
        ensure_import_permission(effective, resource)

    default_place = None
    if resource == "inventory":
        default_place = db.execute(
            select(StockPlace).where(
                StockPlace.tenant_id == int(tenant_id),
                StockPlace.is_default.is_(True),
                StockPlace.status == "active",
            )
        ).scalar_one_or_none()

    succeeded = 0
    errors: list[str] = []
    for idx, item in enumerate(rows, start=1):
        try:
            with db.begin_nested():
                if resource == "products":
                    _import_product_row(db, tenant_id=int(tenant_id), row=item, effective=effective)
                elif resource == "inventory":
                    _import_inventory_row(
                        db,
                        tenant_id=int(tenant_id),
                        sync_run_id=int(sync_run_id),
                        actor_id=actor_id or run.requested_by,
                        row=item,
                        effective=effective,
                        default_place=default_place,
                    )
                else:
                    raise ValueError(f"不支持的导入资源: {resource}")
            succeeded += 1
        except Exception as exc:  # noqa: BLE001 - 单行错误不中断后续有效行
            msg = getattr(exc, "message", None) or str(exc)
            if len(errors) < 20:
                errors.append(f"第{idx}行: {msg}")

    if errors and succeeded == 0:
        status = tasks_service.RUN_FAILED
    elif errors:
        status = tasks_service.RUN_PARTIAL
    else:
        status = tasks_service.RUN_SUCCEEDED

    summary = "；".join(errors)[:1000] if errors else ""
    tasks_service.mark_run_finished(
        db,
        run,
        status=status,
        total_processed=succeeded,
        error_message=summary,
    )
    return {
        "status": status,
        "total_processed": succeeded,
        "failed": len(rows) - succeeded,
        "errors": errors,
    }


def extract_export_file_id(run: SyncRun) -> int | None:
    if str(run.job_type or "") != JOB_BULK_EXPORT:
        return None
    cursor = str(run.cursor or "").strip()
    if not cursor.startswith("file:"):
        return None
    raw = cursor.partition(":")[2].strip()
    return int(raw) if raw.isdigit() and int(raw) > 0 else None


def resolve_export_download(
    db: Session,
    center: Session,
    *,
    tenant_id: int,
    run: SyncRun,
) -> dict[str, Any]:
    file_id = extract_export_file_id(run)
    if file_id is None or run.status != tasks_service.RUN_SUCCEEDED:
        raise AppError(ErrorCode.NOT_FOUND, "导出文件尚未就绪或任务未成功")
    file_row = db.execute(
        select(FileRecord).where(
            FileRecord.id == int(file_id),
            FileRecord.tenant_id == int(tenant_id),
            FileRecord.status == "active",
        )
    ).scalar_one_or_none()
    if file_row is None:
        raise AppError(ErrorCode.NOT_FOUND, "导出文件不存在")

    if file_row.storage_provider != "local":
        url = storage_service.presigned_download_url(
            center,
            object_key=file_row.object_key,
            expires_in=300,
            download_filename=file_row.filename,
            profile_id=file_row.storage_profile_id,
        )
        return {"mode": "redirect", "url": url, "filename": file_row.filename}

    root = Path(settings.catalog_media_dir).resolve()
    export_root = (root / f"exports/{int(tenant_id)}").resolve()
    path = (root / file_row.object_key).resolve()
    if not path.is_relative_to(export_root) or not path.is_file():
        raise AppError(ErrorCode.NOT_FOUND, "本地导出文件不存在或已被清理")
    return {
        "mode": "file",
        "path": path,
        "filename": file_row.filename,
        "content_type": file_row.content_type or "text/csv; charset=utf-8",
    }


def build_export_task_result(db: Session, run: SyncRun) -> dict[str, Any] | None:
    if run.status not in {tasks_service.RUN_SUCCEEDED, tasks_service.RUN_PARTIAL}:
        return None
    result: dict[str, Any] = {"total_processed": int(run.total_processed or 0)}
    file_id = extract_export_file_id(run)
    if file_id is not None:
        row = db.execute(
            select(FileRecord).where(
                FileRecord.id == int(file_id),
                FileRecord.tenant_id == int(run.tenant_id),
                FileRecord.status == "active",
            )
        ).scalar_one_or_none()
        if row is not None:
            result.update(
                {
                    "file_id": str(row.id),
                    "filename": row.filename,
                    "size_bytes": int(row.size_bytes or 0),
                    "download_path": f"{settings.api_prefix}/tenants/{int(run.tenant_id)}/tasks/{int(run.id)}/download",
                }
            )
    return result


__all__ = [
    "EVENT_BULK_EXPORT_REQUESTED",
    "EVENT_BULK_IMPORT_REQUESTED",
    "EXPORT_RESOURCES",
    "IMPORT_RESOURCES",
    "JOB_BULK_EXPORT",
    "JOB_BULK_IMPORT",
    "build_export_task_result",
    "csv_safe_cell",
    "ensure_export_permission",
    "ensure_import_permission",
    "execute_bulk_export",
    "execute_bulk_import",
    "extract_export_file_id",
    "parse_import_rows",
    "request_bulk_export",
    "request_bulk_import",
    "resolve_export_download",
]
