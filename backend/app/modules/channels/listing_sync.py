"""平台商品远程同步、入库编排与订单读取（具体解析与本地查询已拆分至子模块）。"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.errors import AppError, ErrorCode
from app.core.security import utc_now
from app.modules.channels.constants import (
    CHANNEL_TIKTOK,
    LINK_STATUS_AMBIGUOUS,
    LINK_STATUS_MAPPED,
    LISTING_STATUS_INACTIVE,
    MAPPING_SOURCE_AUTO,
    MAPPING_SOURCE_MANUAL,
    STORE_STATUS_CONNECTED,
    STORE_STATUS_REAUTH_REQUIRED,
    normalize_external_id,
)
from app.modules.channels.listing_catalog_lookup import (
    _SKU_CANDIDATES_SQL as _SKU_CANDIDATES_SQL,
)
from app.modules.channels.listing_catalog_lookup import (
    _candidates_from_rows as _candidates_from_rows,
)
from app.modules.channels.listing_catalog_lookup import (
    _rows_from_text as _rows_from_text,
)
from app.modules.channels.listing_catalog_lookup import (
    get_listing_or_raise,
    link_listing,
    list_listing_summaries,
    load_sku,
    load_sku_candidates,
    load_sku_candidates_optional,
    load_sku_details,
    read_available_stock,
    resolve_listing_sku,
    resolve_listings_sku,
    unlink_listing,
)
from app.modules.channels.listing_parsers import (
    RemoteListing,
    SkuCandidate,
    SkuMatch,
    attach_item_statuses,
    build_listing_specs,
    build_stock_update_payload,
    clamp_stock_quantity,
    extract_listing_model_id,
    find_stale_listings,
    listing_unique_key,
    match_listing_to_skus,
    normalize_specs,
    parse_remote_listings,
    parse_tiktok_listings,
)
from app.modules.channels.listing_parsers import (
    _decimal_price as _decimal_price,
)
from app.modules.channels.listing_parsers import (
    _item_status_value as _item_status_value,
)
from app.modules.channels.listing_parsers import (
    _price_from_payload as _price_from_payload,
)
from app.modules.channels.listing_parsers import (
    _stock_from_payload as _stock_from_payload,
)
from app.modules.channels.listing_parsers import (
    _tiktok_currency as _tiktok_currency,
)
from app.modules.channels.listing_parsers import (
    _tiktok_image_url as _tiktok_image_url,
)
from app.modules.channels.listing_parsers import (
    _tiktok_listing_status as _tiktok_listing_status,
)
from app.modules.channels.listing_parsers import (
    _tiktok_price as _tiktok_price,
)
from app.modules.channels.listing_parsers import (
    _tiktok_specs as _tiktok_specs,
)
from app.modules.channels.listing_parsers import (
    _tiktok_stock as _tiktok_stock,
)
from app.modules.channels.listing_parsers import (
    _to_positive_int as _to_positive_int,
)
from app.modules.channels.models_tenant import ChannelListing, ChannelListingLink, Store
from app.modules.channels.shopee.client import ShopeeApiError
from app.modules.channels.tiktok.client import TikTokApiError

logger = logging.getLogger("ventasync.channels")

MAX_ITEM_PAGES = 40
ITEM_PAGE_SIZE = 50


def _svc():
    from app.modules.channels import service

    return service


def _fetch_tiktok_listings(
    center: Session, db: Session, tenant_id: int, store: Store
) -> list[RemoteListing]:
    svc = _svc()
    client = svc.build_tiktok_client(center, db, tenant_id, store)
    try:
        rows: list[RemoteListing] = []
        page_token = ""
        for _ in range(MAX_ITEM_PAGES):
            payload = client.search_products(page_size=100, page_token=page_token)
            data = payload.get("data") if isinstance(payload, Mapping) else None
            products = data.get("products") if isinstance(data, Mapping) else None
            if not isinstance(products, Sequence):
                products = []
            detailed: list[Mapping[str, Any]] = []
            for product in products:
                if not isinstance(product, Mapping):
                    continue
                product_id = normalize_external_id(product.get("id") or product.get("product_id"))
                detail_product = product
                if product_id:
                    try:
                        detail = client.get_product(product_id)
                        detail_data = detail.get("data") if isinstance(detail, Mapping) else None
                        candidate = (
                            detail_data.get("product")
                            if isinstance(detail_data, Mapping) and isinstance(detail_data.get("product"), Mapping)
                            else detail_data
                        )
                        if isinstance(candidate, Mapping):
                            # 搜索接口含价格/库存，详情接口含主图；合并时保留搜索 SKU 的价格。
                            detail_product = {**product, **candidate}
                            detail_product["skus"] = product.get("skus") or candidate.get("skus")
                    except TikTokApiError as exc:
                        logger.warning("TikTok 商品详情读取失败 product=%s：%s", product_id, exc)
                detailed.append(detail_product)
            rows.extend(parse_tiktok_listings(detailed))
            page_token = str((data or {}).get("next_page_token") or "") if isinstance(data, Mapping) else ""
            if not page_token:
                break
        return rows
    except TikTokApiError as exc:
        raise svc._tiktok_error(exc) from exc
    finally:
        client.close()


def _fetch_tiktok_orders(
    center: Session,
    db: Session,
    *,
    tenant_id: int,
    store_id: int,
    since: datetime | None,
    until: datetime | None = None,
    cursor: str | None,
    page_size: int,
) -> dict[str, Any]:
    svc = _svc()
    store = svc.get_store_or_raise(db, tenant_id, store_id)
    client = svc.build_tiktok_client(center, db, tenant_id, store)
    try:
        now = until or utc_now()
        start = since or (now - timedelta(days=1))
        if start.tzinfo is not None:
            start = start.astimezone(UTC).replace(tzinfo=None)
        payload = client.search_orders(
            update_time_ge=int(start.replace(tzinfo=UTC).timestamp()),
            update_time_lt=int(now.replace(tzinfo=UTC).timestamp()),
            page_size=max(1, min(int(page_size), 100)),
            next_page_token=cursor or "",
        )
        data = payload.get("data") if isinstance(payload, Mapping) else None
        orders = data.get("orders") if isinstance(data, Mapping) else None
        if not isinstance(orders, list):
            orders = []
        next_cursor = str((data or {}).get("next_page_token") or "") if isinstance(data, Mapping) else ""
        return {
            "orders": [dict(order) for order in orders if isinstance(order, Mapping)],
            "next_cursor": next_cursor or None,
            "has_more": bool(next_cursor),
        }
    except TikTokApiError as exc:
        raise svc._tiktok_error(exc) from exc
    finally:
        client.close()


def fetch_remote_listings(
    center: Session, db: Session, tenant_id: int, store: Store
) -> list[RemoteListing]:
    """读取店铺全部商品与规格（HTTP 请求在事务之外，不在循环里写库）。"""
    svc = _svc()
    if store.channel == CHANNEL_TIKTOK:
        return svc._fetch_tiktok_listings(center, db, tenant_id, store)
    client = svc.build_store_client(center, db, tenant_id, store)
    try:
        item_statuses: dict[str, str] = {}
        item_ids: list[str] = []
        offset = 0
        for _ in range(MAX_ITEM_PAGES):
            page = client.get_item_list(offset=offset, page_size=ITEM_PAGE_SIZE)
            items = page.get("item") or []
            for item in items:
                if isinstance(item, Mapping):
                    item_id = normalize_external_id(item.get("item_id"))
                    if item_id:
                        item_ids.append(item_id)
                        item_statuses[item_id] = str(item.get("item_status") or "NORMAL")
            if not page.get("has_next_page"):
                break
            offset += ITEM_PAGE_SIZE
        unique_ids = list(dict.fromkeys(item_ids))
        item_infos: list[Mapping[str, Any]] = []
        for start in range(0, len(unique_ids), ITEM_PAGE_SIZE):
            item_infos.extend(client.get_item_base_info(unique_ids[start : start + ITEM_PAGE_SIZE]))
        item_infos = attach_item_statuses(item_infos, item_statuses)
        models_by_item: dict[str, list[Mapping[str, Any]]] = {}
        for item in item_infos:
            item_id = normalize_external_id(item.get("item_id"))
            if not item_id:
                continue
            if item.get("has_model"):
                try:
                    models_by_item[item_id] = client.get_model_list(item_id)
                except ShopeeApiError as exc:
                    logger.warning("读取 Shopee 店铺商品规格失败 item=%s：%s", item_id, exc)
                    models_by_item[item_id] = []
        return parse_remote_listings(item_infos, models_by_item)
    except ShopeeApiError as exc:
        svc.raise_store_api_error(db, tenant_id, store.id, exc)
        raise  # pragma: no cover - raise_store_api_error 必定抛出
    finally:
        client.close()


def _upsert_listing_row(
    db: Session, tenant_id: int, store_id: int, remote: RemoteListing, now: datetime
) -> tuple[ChannelListing, bool]:
    svc = _svc()
    listing = None
    raw_sku = remote.raw.get("sku") if isinstance(remote.raw.get("sku"), Mapping) else {}
    native_id = normalize_external_id(raw_sku.get("id") or raw_sku.get("sku_id"))
    if remote.raw.get("channel") == CHANNEL_TIKTOK and native_id:
        matches = (
            db.execute(
                select(ChannelListing).where(
                    ChannelListing.tenant_id == tenant_id,
                    ChannelListing.store_id == store_id,
                    ChannelListing.external_item_id == remote.external_item_id,
                    or_(
                        ChannelListing.raw["sku"]["id"].as_string() == native_id,
                        ChannelListing.raw["sku"]["sku_id"].as_string() == native_id,
                    ),
                )
            )
            .scalars()
            .all()
        )
        if len(matches) > 1:
            raise AppError(ErrorCode.SKU_MAPPING_NOT_UNIQUE, "平台 SKU 存在重复历史商品行，需人工核对")
        listing = matches[0] if matches else None
    if listing is None:
        listing = svc.repo.find_listing_by_external(
            db, tenant_id, store_id, remote.external_item_id, remote.external_sku_id
        )
        if listing is not None and native_id and remote.raw.get("channel") == CHANNEL_TIKTOK:
            old_raw = listing.raw if isinstance(listing.raw, Mapping) else {}
            old_sku = old_raw.get("sku") if isinstance(old_raw.get("sku"), Mapping) else {}
            previous_native = normalize_external_id(old_sku.get("id") or old_sku.get("sku_id"))
            if previous_native and previous_native != native_id:
                raise AppError(ErrorCode.SKU_MAPPING_NOT_UNIQUE, "多个平台 SKU 使用同一商家编码，需先核对平台商品")
    created = listing is None
    if listing is None:
        listing = ChannelListing(
            tenant_id=tenant_id,
            store_id=store_id,
            external_item_id=remote.external_item_id,
            external_sku_id=remote.external_sku_id,
            title=remote.title,
            price=remote.price,
            currency=remote.currency,
            image_url=remote.image_url,
            remote_stock=remote.remote_stock,
            status=remote.status,
            raw=dict(remote.raw),
            synced_at=now,
            created_at=now,
            updated_at=now,
        )
        db.add(listing)
        db.flush()
    else:
        listing.external_sku_id = remote.external_sku_id
        listing.title = remote.title or listing.title
        listing.price = remote.price if remote.price is not None else listing.price
        listing.currency = remote.currency or listing.currency
        listing.image_url = remote.image_url or listing.image_url
        listing.remote_stock = remote.remote_stock
        listing.status = remote.status
        listing.raw = dict(remote.raw)
        listing.synced_at = now
        listing.updated_at = now
    return listing, created


def _match_and_save_link(
    db: Session,
    tenant_id: int,
    listing: ChannelListing,
    candidates: Sequence[SkuCandidate],
    *,
    member_id: int | None = None,
) -> SkuMatch:
    """自动匹配并写映射；人工映射永不被自动覆盖。"""
    existing = _svc().repo.get_link_by_listing(db, tenant_id, listing.id)
    if existing is not None and (
        existing.mapping_source == MAPPING_SOURCE_MANUAL
        or (existing.link_status == LINK_STATUS_MAPPED and existing.sku_id is not None)
    ):
        return SkuMatch(
            status=existing.link_status,
            sku_id=existing.sku_id,
            product_id=existing.product_id,
            reason=existing.note or "保留已确认映射",
        )
    raw = listing.raw if isinstance(listing.raw, Mapping) else {}
    item_info = raw.get("item") if isinstance(raw.get("item"), Mapping) else None
    model_info = raw.get("model") if isinstance(raw.get("model"), Mapping) else None
    listing_specs = build_listing_specs(item_info, model_info)
    if not listing_specs and isinstance(raw.get("specs"), Mapping):
        listing_specs = {
            str(key): str(value)
            for key, value in raw["specs"].items()
            if str(key).strip() and str(value).strip()
        }
    raw_sku = raw.get("sku") if isinstance(raw.get("sku"), Mapping) else {}
    seller_code = raw_sku.get("seller_sku") if raw.get("channel") == CHANNEL_TIKTOK else listing.external_sku_id
    match = match_listing_to_skus(
        external_sku_id=seller_code,
        listing_specs=listing_specs,
        candidates=candidates,
    )
    if existing is None:
        existing = ChannelListingLink(
            tenant_id=tenant_id,
            listing_id=listing.id,
            link_status=match.status,
            mapping_source=MAPPING_SOURCE_AUTO,
            created_at=utc_now(),
            updated_at=utc_now(),
        )
        db.add(existing)
    existing.product_id = match.product_id
    existing.sku_id = match.sku_id
    existing.link_status = match.status
    existing.mapping_source = MAPPING_SOURCE_AUTO
    existing.note = match.reason[:255]
    existing.updated_at = utc_now()
    if member_id is not None:
        existing.updated_by = member_id
    return match


def sync_store_listings(
    center: Session,
    db: Session,
    tenant_id: int,
    store_id: int,
    *,
    actor_id: int | None = None,
) -> dict[str, Any]:
    """同步店铺平台商品与规格 → upsert 平台商品 → 自动匹配本地 SKU。"""
    svc = _svc()
    store = svc.get_store_or_raise(db, tenant_id, store_id)
    if store.status == STORE_STATUS_REAUTH_REQUIRED:
        raise AppError(ErrorCode.STORE_REAUTH_REQUIRED)
    if store.status != STORE_STATUS_CONNECTED:
        raise AppError(ErrorCode.STORE_NOT_CONNECTED)
    remote_rows = svc.fetch_remote_listings(center, db, tenant_id, store)
    candidates = svc.load_sku_candidates_optional(db, tenant_id)
    now = utc_now()
    created = updated = mapped = pending = ambiguous = 0
    for remote in remote_rows:
        listing, is_new = svc._upsert_listing_row(db, tenant_id, store_id, remote, now)
        created += 1 if is_new else 0
        updated += 0 if is_new else 1
        if candidates is None:
            pending += 1
            continue
        match = svc._match_and_save_link(db, tenant_id, listing, candidates)
        if match.status == LINK_STATUS_MAPPED:
            mapped += 1
        elif match.status == LINK_STATUS_AMBIGUOUS:
            ambiguous += 1
        else:
            pending += 1
    remote_keys = {
        listing_unique_key(store_id, remote.external_item_id, remote.external_sku_id)
        for remote in remote_rows
    }
    stale_rows = find_stale_listings(
        svc.repo.list_store_listings(db, tenant_id, store_id), remote_keys
    )
    stale = 0
    for stale_row in stale_rows:
        if stale_row.status != LISTING_STATUS_INACTIVE:
            stale += 1
        stale_row.status = LISTING_STATUS_INACTIVE
        stale_row.updated_at = now
    store.last_synced_at = now
    store.updated_at = now
    store.last_error = None
    result = {
        "fetched": len(remote_rows),
        "created": created,
        "updated": updated,
        "mapped": mapped,
        "pending": pending,
        "ambiguous": ambiguous,
        "stale": stale,
        "auto_match_skipped": candidates is None,
    }
    svc.record_audit(
        db,
        tenant_id=tenant_id,
        action="listing.synced",
        resource_type="store",
        resource_id=store_id,
        actor_id=actor_id,
        summary=(
            f"同步平台商品 {result['fetched']} 条，新建 {created}，更新 {updated}，"
            f"自动映射 {mapped}，待处理 {pending}，歧义 {ambiguous}，"
            f"远端删除/下架 {stale}"
        ),
        payload=result,
    )
    db.commit()
    return result


# --------------------------------------------------------------------------- 订单读取（供 sales 拉单）
def fetch_orders(
    db: Session,
    *,
    tenant_id: int,
    store_id: int,
    since: datetime | None = None,
    until: datetime | None = None,
    cursor: str | None = None,
    page_size: int = 50,
    center: Session | None = None,
) -> dict[str, Any]:
    """读取店铺订单原始明细（只读远端，不写库），供 sales 归一化入库。"""
    from app.db.session import center_session as _center_session

    svc = _svc()
    if center is not None:
        return svc._fetch_orders(
            center,
            db,
            tenant_id=tenant_id,
            store_id=store_id,
            since=since,
            until=until,
            cursor=cursor,
            page_size=page_size,
        )
    with _center_session() as session:
        return svc._fetch_orders(
            session,
            db,
            tenant_id=tenant_id,
            store_id=store_id,
            since=since,
            until=until,
            cursor=cursor,
            page_size=page_size,
        )


def _fetch_orders(
    center: Session,
    db: Session,
    *,
    tenant_id: int,
    store_id: int,
    since: datetime | None,
    until: datetime | None = None,
    cursor: str | None,
    page_size: int,
) -> dict[str, Any]:
    svc = _svc()
    store = svc.get_store_or_raise(db, tenant_id, store_id)
    if store.status == STORE_STATUS_REAUTH_REQUIRED:
        raise AppError(ErrorCode.STORE_REAUTH_REQUIRED)
    if store.status != STORE_STATUS_CONNECTED:
        raise AppError(ErrorCode.STORE_NOT_CONNECTED)
    if store.channel == CHANNEL_TIKTOK:
        return svc._fetch_tiktok_orders(
            center,
            db,
            tenant_id=tenant_id,
            store_id=store_id,
            since=since,
            until=until,
            cursor=cursor,
            page_size=page_size,
        )
    client = svc.build_store_client(center, db, tenant_id, store)
    try:
        now = until or utc_now()
        start = since or (now - timedelta(days=1))
        if start.tzinfo is not None:
            start = start.astimezone(UTC).replace(tzinfo=None)
        time_from = int(start.replace(tzinfo=UTC).timestamp())
        time_to = int(now.replace(tzinfo=UTC).timestamp())
        page = client.get_order_list(
            time_from=time_from,
            time_to=time_to,
            page_size=max(1, min(int(page_size), 50)),
            cursor=cursor or "",
        )
        order_numbers = [
            str(item.get("order_sn") or "")
            for item in (page.get("order_list") or [])
            if isinstance(item, Mapping) and item.get("order_sn")
        ]
        orders: list[dict[str, Any]] = []
        for start_index in range(0, len(order_numbers), 50):
            orders.extend(client.get_order_detail(order_numbers[start_index : start_index + 50]))
        next_cursor = str(page.get("next_cursor") or "") or None
        has_more = bool(page.get("more"))
        return {"orders": orders, "next_cursor": next_cursor, "has_more": has_more}
    except ShopeeApiError as exc:
        svc.raise_store_api_error(db, tenant_id, store.id, exc)
        raise  # pragma: no cover - raise_store_api_error 必定抛出
    finally:
        client.close()


__all__ = [
    "ITEM_PAGE_SIZE",
    "MAX_ITEM_PAGES",
    "RemoteListing",
    "SkuCandidate",
    "SkuMatch",
    "_fetch_orders",
    "_fetch_tiktok_listings",
    "_fetch_tiktok_orders",
    "_match_and_save_link",
    "_upsert_listing_row",
    "attach_item_statuses",
    "build_listing_specs",
    "build_stock_update_payload",
    "clamp_stock_quantity",
    "extract_listing_model_id",
    "fetch_orders",
    "fetch_remote_listings",
    "find_stale_listings",
    "get_listing_or_raise",
    "link_listing",
    "list_listing_summaries",
    "listing_unique_key",
    "load_sku",
    "load_sku_candidates",
    "load_sku_candidates_optional",
    "load_sku_details",
    "match_listing_to_skus",
    "normalize_specs",
    "parse_remote_listings",
    "parse_tiktok_listings",
    "read_available_stock",
    "resolve_listing_sku",
    "resolve_listings_sku",
    "sync_store_listings",
    "unlink_listing",
]
