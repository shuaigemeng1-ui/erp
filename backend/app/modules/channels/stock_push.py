"""店铺库存推送：单 SKU 串行锁、权限复核与批量调度。"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy.orm import Session

from app.core.errors import AppError, ErrorCode
from app.core.redis import acquire_lock, release_lock
from app.core.security import utc_now
from app.modules.channels.constants import (
    CHANNEL_TIKTOK,
    STORE_STATUS_CONNECTED,
    STORE_STATUS_REAUTH_REQUIRED,
    normalize_external_id,
)
from app.modules.channels.models_tenant import ChannelListing, Store
from app.modules.channels.shopee.client import ShopeeApiError
from app.modules.channels.tiktok.client import TikTokApiError

logger = logging.getLogger("ventasync.channels")

STOCK_PUSH_LOCK_TTL_SECONDS = 120


def _svc():
    from app.modules.channels import service

    return service


def _check_push_access(tenant_id: int, store_id: int, actor_id: int | None) -> None:
    """每个 SKU 使用新事务复核开关和手动操作者，避免批次中途撤权后继续写平台。"""
    from app.db.session import center_session, tenant_session
    from app.modules.access.service import load_access_snapshot
    from app.modules.identity.service import (
        load_authenticated_user,
        load_tenant_access,
        load_tenant_db_route,
    )
    from app.modules.tasks.service import ensure_job_access, ensure_job_enabled

    svc = _svc()
    with center_session() as center:
        svc.ensure_tenant_active(center, tenant_id)
        route = load_tenant_db_route(center, tenant_id)
        access = None
        if actor_id is not None:
            user = load_authenticated_user(center, actor_id)
            access = load_tenant_access(center, tenant_id, actor_id)
            if user is None or user.status != "active" or access is None or access.member_status != "active":
                raise AppError(ErrorCode.PERMISSION_DENIED)
    if route is None:
        raise AppError(ErrorCode.TENANT_DATABASE_UNAVAILABLE)
    with tenant_session(route) as current:
        ensure_job_enabled(current, tenant_id, "stock_push")
        store = svc.get_store_or_raise(current, tenant_id, store_id)
        if store.status != STORE_STATUS_CONNECTED:
            raise AppError(ErrorCode.STORE_NOT_CONNECTED)
        if access is not None:
            snapshot = load_access_snapshot(current, tenant_id, access.member_id)
            ensure_job_access(snapshot.effective, "stock_push", store_id)


def _push_tiktok_stock(
    center: Session,
    db: Session,
    tenant_id: int,
    store: Store,
    listings: Sequence[ChannelListing],
    stock: int,
) -> dict[str, Any]:
    svc = _svc()
    client = svc.build_tiktok_client(center, db, tenant_id, store)
    try:
        warehouse_id = (store.warehouse_id or "").strip()
        if not warehouse_id:
            warehouses = client.get_warehouses()
            sales = [item for item in warehouses if str(item.get("type") or "") == "SALES_WAREHOUSE"]
            chosen = (sales or warehouses or [{}])[0]
            warehouse_id = str(chosen.get("id") or "")
            if warehouse_id:
                store.warehouse_id = warehouse_id[:64]
        if not warehouse_id:
            raise AppError(ErrorCode.CHANNEL_CALLBACK_UNKNOWN, "TikTok 店铺未返回可用仓库")
        pushed = 0
        for listing in listings:
            raw = listing.raw if isinstance(listing.raw, Mapping) else {}
            raw_sku = raw.get("sku") if isinstance(raw.get("sku"), Mapping) else {}
            api_sku_id = normalize_external_id(
                raw_sku.get("id") or raw_sku.get("sku_id")
            )
            if not api_sku_id:
                raise AppError(ErrorCode.SKU_MAPPING_MISSING, "TikTok 商品缺少平台 SKU ID，请重新同步商品")
            client.update_inventory(
                listing.external_item_id,
                [{"id": api_sku_id, "inventory": [{"warehouse_id": warehouse_id, "quantity": svc.clamp_stock_quantity(stock)}]}],
            )
            listing.remote_stock = stock
            listing.synced_at = utc_now()
            listing.updated_at = utc_now()
            pushed += 1
        db.commit()
        return {"stock": stock, "pushed": pushed, "skipped": False}
    except TikTokApiError as exc:
        raise svc._tiktok_error(exc) from exc
    finally:
        client.close()


def push_stock_for_sku(
    center: Session,
    db: Session,
    tenant_id: int,
    store_id: int,
    sku_id: int,
    *,
    actor_id: int | None = None,
) -> dict[str, Any]:
    """推送单个 SKU 的库存到店铺（按 store+sku 串行，执行时读取最新库存）。"""
    from app.modules.tasks.service import ensure_job_enabled

    svc = _svc()
    ensure_job_enabled(db, tenant_id, "stock_push")
    svc.ensure_tenant_active(center, tenant_id)
    lock_name = f"shopee:stock:{tenant_id}:{store_id}:{sku_id}"
    try:
        lock_token = acquire_lock(lock_name, ttl_seconds=STOCK_PUSH_LOCK_TTL_SECONDS)
    except Exception as exc:  # noqa: BLE001 - 缓存不可用统一转 503
        raise AppError(ErrorCode.SERVICE_UNAVAILABLE, "缓存服务不可用") from exc
    if lock_token is None:
        return {"sku_id": sku_id, "pushed": 0, "skipped": True, "reason": "同一 SKU 推送进行中"}
    try:
        svc._check_push_access(tenant_id, store_id, actor_id)
        # 本函数是独立外部写入操作；结束旧读视图后取得最新库存与凭据。
        db.commit()
        center.commit()
        store = svc.get_store_or_raise(db, tenant_id, store_id)
        if store.status == STORE_STATUS_REAUTH_REQUIRED:
            raise AppError(ErrorCode.STORE_REAUTH_REQUIRED)
        if store.status != STORE_STATUS_CONNECTED:
            return {"sku_id": sku_id, "pushed": 0, "skipped": True, "reason": "店铺未连接"}
        listings = svc.repo.list_mapped_listings_for_sku(db, tenant_id, store_id, sku_id)
        if not listings:
            return {"sku_id": sku_id, "pushed": 0, "skipped": True, "reason": "SKU 未映射平台商品"}
        stock = svc.read_available_stock(db, tenant_id, sku_id)
        if stock is None:
            return {"sku_id": sku_id, "pushed": 0, "skipped": True, "reason": "库存数据不可用"}
        if store.channel == CHANNEL_TIKTOK:
            item = svc._push_tiktok_stock(center, db, tenant_id, store, listings, stock)
            return {"sku_id": sku_id, **item}
        client = svc.build_store_client(center, db, tenant_id, store)
        pushed = 0
        try:
            for listing in listings:
                payload = svc.build_stock_update_payload(
                    listing.external_item_id,
                    svc.extract_listing_model_id(
                        listing.raw if isinstance(listing.raw, Mapping) else None
                    ),
                    stock,
                )
                client.update_stock(listing.external_item_id, payload["stock_list"])
                listing.remote_stock = stock
                listing.synced_at = utc_now()
                listing.updated_at = utc_now()
                pushed += 1
        finally:
            client.close()
        db.commit()
        return {"sku_id": sku_id, "stock": stock, "pushed": pushed, "skipped": False}
    except ShopeeApiError as exc:
        if exc.transient:
            raise AppError(ErrorCode.SERVICE_UNAVAILABLE, "Shopee 接口暂不可用，请稍后重试") from exc
        svc.raise_store_api_error(db, tenant_id, store_id, exc)
        raise  # pragma: no cover - raise_store_api_error 必定抛出
    finally:
        try:
            release_lock(lock_name, lock_token)
        except Exception:  # noqa: BLE001 - 释放锁失败不影响业务结果
            logger.warning("释放库存推送锁失败：%s", lock_name)


def stock_push_sku_ids(
    db: Session, tenant_id: int, store_id: int, sku_ids: Sequence[int] | None = None
) -> list[int]:
    """待推送 SKU 列表（优先复用 sales 的库存推送项构建器，未就绪时回落到映射表）。"""
    if sku_ids is not None:
        return sorted({int(item) for item in sku_ids})
    svc = _svc()
    try:
        from app.shared.contracts.sales_port import call_build_stock_push_items
    except ImportError:
        return svc.repo.list_mapped_sku_ids(db, tenant_id, store_id)
    try:
        items = call_build_stock_push_items(db, tenant_id=tenant_id, store_id=store_id, sku_ids=None)
    except (ImportError, NotImplementedError):
        return svc.repo.list_mapped_sku_ids(db, tenant_id, store_id)
    except Exception:  # noqa: BLE001 - sales 构建器异常不影响推送兜底
        logger.exception("sales.build_stock_push_items 调用失败，回落到渠道映射表")
        return svc.repo.list_mapped_sku_ids(db, tenant_id, store_id)
    resolved: set[int] = set()
    for item in items or []:
        value = getattr(item, "sku_id", None)
        if value is None and isinstance(item, Mapping):
            value = item.get("sku_id")
        if value:
            resolved.add(int(value))
    return sorted(resolved) or svc.repo.list_mapped_sku_ids(db, tenant_id, store_id)


def run_stock_push(
    center: Session,
    db: Session,
    tenant_id: int,
    store_id: int,
    *,
    sku_ids: Sequence[int] | None = None,
    actor_id: int | None = None,
) -> dict[str, Any]:
    """批量库存推送：按 SKU 升序逐个串行执行（同一 store+sku 不并发）。"""
    svc = _svc()
    targets = svc.stock_push_sku_ids(db, tenant_id, store_id, sku_ids)
    result: dict[str, Any] = {"total": 0, "pushed": 0, "skipped": 0, "failed": 0, "errors": []}
    for sku_id in sorted(set(targets)):
        result["total"] += 1
        try:
            item = svc.push_stock_for_sku(
                center, db, tenant_id, store_id, sku_id, actor_id=actor_id
            )
            if item.get("skipped"):
                result["skipped"] += 1
            elif item.get("pushed"):
                result["pushed"] += 1
        except AppError as exc:
            result["failed"] += 1
            result["errors"].append(
                {"sku_id": sku_id, "code": exc.code.value, "message": exc.message}
            )
            # 凭据失效 / 店铺未连接：后续 SKU 也必然失败，停止整批避免重复打平台
            if exc.code in {
                ErrorCode.STORE_REAUTH_REQUIRED,
                ErrorCode.STORE_NOT_CONNECTED,
                ErrorCode.CHANNEL_APP_NOT_CONFIGURED,
                ErrorCode.PERMISSION_DENIED,
                ErrorCode.FEATURE_DISABLED,
                ErrorCode.TENANT_SUSPENDED,
            }:
                break
        except Exception as exc:  # noqa: BLE001 - 单 SKU 失败不阻断整批
            logger.exception("SKU 库存推送失败：tenant=%s store=%s sku=%s", tenant_id, store_id, sku_id)
            result["failed"] += 1
            result["errors"].append({"sku_id": sku_id, "code": "INTERNAL_ERROR", "message": str(exc)})
    return result
