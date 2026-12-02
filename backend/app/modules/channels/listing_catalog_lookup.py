"""本地 SKU 查询、平台商品分页列表、人工映射与批量 SKU 解析。"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.errors import AppError, ErrorCode
from app.core.security import utc_now
from app.modules.channels.constants import (
    CHANNEL_TIKTOK,
    LINK_STATUS_MAPPED,
    LINK_STATUS_PENDING,
    MAPPING_SOURCE_MANUAL,
    normalize_external_id,
    normalize_sku_code,
)
from app.modules.channels.listing_parsers import (
    SkuCandidate,
    clamp_stock_quantity,
    normalize_specs,
)
from app.modules.channels.models_tenant import ChannelListing, ChannelListingLink

logger = logging.getLogger("ventasync.channels")


def _svc():
    from app.modules.channels import service

    return service


def _rows_from_text(
    db: Session, sql: str, params: dict[str, Any]
) -> list[Mapping[str, Any]] | None:
    """执行只读原生查询；表尚未迁移 / 数据库错误时返回 ``None`` 而不是空列表。"""
    try:
        return list(db.execute(text(sql), params).mappings().all())
    except SQLAlchemyError as exc:
        logger.warning("读取本地 catalog / inventory 数据失败（可能尚未迁移）：%s", exc)
        return None


def _candidates_from_rows(
    rows: Sequence[Mapping[str, Any]],
    aliases: Mapping[int, tuple[str, ...]] | None = None,
) -> list[SkuCandidate]:
    candidates: list[SkuCandidate] = []
    for row in rows:
        code = normalize_sku_code(row.get("sku_code"))
        if not code:
            continue
        candidates.append(
            SkuCandidate(
                sku_id=int(row["id"]),
                product_id=int(row["product_id"]),
                sku_code=code,
                specs=normalize_specs(row.get("specs")),
                aliases=(aliases or {}).get(int(row["id"]), ()),
            )
        )
    return candidates


_SKU_CANDIDATES_SQL = (
    "SELECT s.id, s.product_id, s.sku_code, s.specs FROM product_skus s "
    "JOIN products p ON p.id=s.product_id AND p.tenant_id=s.tenant_id "
    "WHERE s.tenant_id = :tenant_id AND s.status = 'active' AND p.status = 'active'"
)


def load_sku_candidates(db: Session, tenant_id: int) -> list[SkuCandidate]:
    """读取本租户启用 SKU 作为自动匹配候选（catalog 表未就绪时返回空列表）。"""
    return _svc().load_sku_candidates_optional(db, tenant_id) or []


def load_sku_candidates_optional(db: Session, tenant_id: int) -> list[SkuCandidate] | None:
    """读取匹配候选；``None`` 表示 catalog 表不可用（此时不得覆盖既有自动映射）。"""
    rows = _rows_from_text(db, _SKU_CANDIDATES_SQL, {"tenant_id": tenant_id})
    if rows is None:
        return None
    from app.modules.catalog.identifiers import list_aliases

    aliases = list_aliases(db, tenant_id, [int(row["id"]) for row in rows])
    return _candidates_from_rows(
        rows,
        {
            sku_id: tuple(row["identifier"] for row in values if row["is_active"])
            for sku_id, values in aliases.items()
        },
    )


def load_sku(db: Session, tenant_id: int, sku_id: int) -> Mapping[str, Any] | None:
    """读取本租户 SKU 及其商品状态（不存在返回 ``None``）。"""
    rows = _rows_from_text(
        db,
        "SELECT s.id, s.product_id, s.sku_code, s.status AS sku_status, "
        "p.name AS product_name, p.status AS product_status "
        "FROM product_skus s JOIN products p "
        "ON p.id = s.product_id AND p.tenant_id = s.tenant_id "
        "WHERE s.tenant_id = :tenant_id AND s.id = :sku_id",
        {"tenant_id": tenant_id, "sku_id": sku_id},
    )
    return rows[0] if rows else None


def load_sku_details(
    db: Session, tenant_id: int, sku_ids: Iterable[int]
) -> dict[int, Mapping[str, Any]]:
    """批量读取 SKU 编码 / 商品名（列表展示用；表未就绪时返回空）。"""
    ids = sorted({int(item) for item in sku_ids if item})
    if not ids:
        return {}
    placeholders = ", ".join(f":id_{index}" for index in range(len(ids)))
    params = {"tenant_id": tenant_id}
    params.update({f"id_{index}": value for index, value in enumerate(ids)})
    rows = _rows_from_text(
        db,
        "SELECT s.id, s.sku_code, p.name AS product_name "
        "FROM product_skus s JOIN products p "
        "ON p.id = s.product_id AND p.tenant_id = s.tenant_id "
        f"WHERE s.tenant_id = :tenant_id AND s.id IN ({placeholders})",
        params,
    )
    if not rows:
        return {}
    return {int(row["id"]): row for row in rows}


def read_available_stock(db: Session, tenant_id: int, sku_id: int) -> int | None:
    """读取 SKU 当前可售库存合计（执行时读取最新值，最低 0）。"""
    rows = _rows_from_text(
        db,
        "SELECT COALESCE(SUM(available_quantity), 0) AS available "
        "FROM inventory_balances WHERE tenant_id = :tenant_id AND sku_id = :sku_id",
        {"tenant_id": tenant_id, "sku_id": sku_id},
    )
    if rows is None:
        return None
    if not rows:
        return 0
    return clamp_stock_quantity(rows[0].get("available"))


def list_listing_summaries(
    db: Session,
    tenant_id: int,
    *,
    store_ids: frozenset[int] | None = None,
    store_id: int | None = None,
    mapping_status: str | None = None,
    offset: int = 0,
    limit: int = 20,
) -> tuple[list[dict[str, Any]], int]:
    """平台商品分页（含映射状态与本地 SKU 编码），列表与总数使用同一过滤。"""
    svc = _svc()
    try:
        rows, total = svc.repo.list_listings_with_links(
            db,
            tenant_id,
            store_ids=store_ids,
            store_id=store_id,
            mapping_status=mapping_status,
            offset=offset,
            limit=limit,
        )
    except ValueError as exc:
        raise AppError(ErrorCode.VALIDATION_ERROR, str(exc)) from exc
    sku_ids = [
        link.sku_id
        for _, link in rows
        if link is not None and link.sku_id is not None
    ]
    sku_details = load_sku_details(db, tenant_id, sku_ids)
    store_names = {
        int(store.id): store.name
        for store in svc.repo.list_stores_by_ids(
            db, tenant_id, {int(listing.store_id) for listing, _ in rows}
        )
    }
    items: list[dict[str, Any]] = []
    for listing, link in rows:
        details = sku_details.get(int(link.sku_id)) if link and link.sku_id else None
        items.append(
            {
                "id": listing.id,
                "store_id": listing.store_id,
                "store_name": store_names.get(int(listing.store_id), ""),
                "external_item_id": listing.external_item_id,
                "external_sku_id": listing.external_sku_id,
                "title": listing.title,
                "image_url": listing.image_url,
                "price": listing.price,
                "currency": listing.currency,
                "remote_stock": listing.remote_stock,
                "status": listing.status,
                "synced_at": listing.synced_at,
                "link_status": link.link_status if link else None,
                "mapping_source": link.mapping_source if link else None,
                "product_id": link.product_id if link else None,
                "sku_id": link.sku_id if link else None,
                "sku_code": str(details["sku_code"]) if details else None,
                "product_name": str(details["product_name"]) if details else None,
            }
        )
    return items, total


def get_listing_or_raise(db: Session, tenant_id: int, listing_id: int) -> ChannelListing:
    listing = _svc().repo.get_listing(db, tenant_id, listing_id)
    if listing is None:
        raise AppError(ErrorCode.NOT_FOUND, "平台商品不存在或不可见")
    return listing


def link_listing(
    db: Session,
    tenant_id: int,
    *,
    listing_id: int,
    product_id: int,
    sku_id: int,
    actor_id: int | None = None,
    request_id: str = "",
    ip: str = "",
) -> dict[str, Any]:
    """人工建立平台商品 → 本地 SKU 映射；SKU 必须属于本租户且商品有效。"""
    svc = _svc()
    listing = svc.get_listing_or_raise(db, tenant_id, listing_id)
    sku = load_sku(db, tenant_id, sku_id)
    if sku is None:
        raise AppError(ErrorCode.SKU_NOT_FOUND, "SKU 不存在或不属于本租户")
    if int(sku["product_id"]) != int(product_id):
        raise AppError(ErrorCode.SKU_NOT_FOUND, "SKU 不属于所选商品")
    if str(sku.get("product_status") or "") == "archived":
        raise AppError(ErrorCode.CONFLICT, "商品已归档，不能建立映射")
    now = utc_now()
    link = svc.repo.get_link_by_listing(db, tenant_id, listing_id)
    if link is None:
        link = ChannelListingLink(
            tenant_id=tenant_id,
            listing_id=listing_id,
            created_by=actor_id,
            created_at=now,
            updated_at=now,
        )
        db.add(link)
    link.product_id = int(product_id)
    link.sku_id = int(sku_id)
    link.link_status = LINK_STATUS_MAPPED
    link.mapping_source = MAPPING_SOURCE_MANUAL
    link.note = "人工映射"
    link.updated_by = actor_id
    link.updated_at = now
    svc.record_audit(
        db,
        tenant_id=tenant_id,
        action="listing.linked",
        resource_type="channel_listing",
        resource_id=listing_id,
        actor_id=actor_id,
        summary=f"平台商品映射到本地 SKU {sku.get('sku_code')}",
        payload={"product_id": int(product_id), "sku_id": int(sku_id)},
        request_id=request_id,
        ip=ip,
    )
    db.commit()
    return {
        "listing_id": listing.id,
        "product_id": int(product_id),
        "sku_id": int(sku_id),
        "link_status": link.link_status,
        "mapping_source": link.mapping_source,
    }


def unlink_listing(
    db: Session,
    tenant_id: int,
    *,
    listing_id: int,
    actor_id: int | None = None,
    request_id: str = "",
    ip: str = "",
) -> dict[str, Any]:
    """解除映射：保留人工标记，避免自动匹配立刻又绑回去。"""
    svc = _svc()
    listing = svc.get_listing_or_raise(db, tenant_id, listing_id)
    link = svc.repo.get_link_by_listing(db, tenant_id, listing_id)
    now = utc_now()
    if link is None:
        link = ChannelListingLink(
            tenant_id=tenant_id,
            listing_id=listing_id,
            created_by=actor_id,
            created_at=now,
            updated_at=now,
        )
        db.add(link)
    link.product_id = None
    link.sku_id = None
    link.link_status = LINK_STATUS_PENDING
    link.mapping_source = MAPPING_SOURCE_MANUAL
    link.note = "人工解除映射"
    link.updated_by = actor_id
    link.updated_at = now
    svc.record_audit(
        db,
        tenant_id=tenant_id,
        action="listing.unlinked",
        resource_type="channel_listing",
        resource_id=listing_id,
        actor_id=actor_id,
        summary="解除平台商品与本地 SKU 的映射",
        payload={"listing_id": listing_id},
        request_id=request_id,
        ip=ip,
    )
    db.commit()
    return {
        "listing_id": listing.id,
        "product_id": None,
        "sku_id": None,
        "link_status": link.link_status,
        "mapping_source": link.mapping_source,
    }


def resolve_listing_sku(
    db: Session,
    tenant_id: int,
    store_id: int,
    external_item_id: str,
    external_sku_id: str,
) -> tuple[int | None, int | None]:
    """按平台商品键解析本地 SKU（供 sales 归一化订单明细使用）。"""
    mapping = _svc().resolve_listings_sku(
        db,
        tenant_id,
        store_id,
        [(normalize_external_id(external_item_id), normalize_external_id(external_sku_id))],
    )
    return mapping.get(
        (
            normalize_external_id(external_item_id),
            normalize_external_id(external_sku_id),
        ),
        (None, None),
    )


def resolve_listings_sku(
    db: Session,
    tenant_id: int,
    store_id: int,
    keys: Sequence[tuple[str, str]],
) -> dict[tuple[str, str], tuple[int | None, int | None]]:
    """批量解析平台商品键 → ``(sku_id, product_id)``；只返回已人工 / 自动映射的行。"""
    normalized = {
        (normalize_external_id(item), normalize_external_id(sku)) for item, sku in keys
    }
    if not normalized:
        return {}
    svc = _svc()
    listings = svc.repo.list_store_listings(db, tenant_id, store_id)
    links = svc.repo.list_links_by_listing_ids(db, tenant_id, [row.id for row in listings])
    result: dict[tuple[str, str], tuple[int | None, int | None]] = {}
    ambiguous: set[tuple[str, str]] = set()
    for listing in listings:
        link = links.get(listing.id)
        if link is not None and link.link_status == LINK_STATUS_MAPPED and link.sku_id:
            raw = listing.raw if isinstance(listing.raw, Mapping) else {}
            raw_sku = raw.get("sku") if isinstance(raw.get("sku"), Mapping) else {}
            identifiers = {listing.external_sku_id}
            if raw.get("channel") == CHANNEL_TIKTOK:
                identifiers.update(
                    str(raw_sku.get(name) or "") for name in ("id", "sku_id", "seller_sku")
                )
            for identifier in identifiers:
                key = (listing.external_item_id, identifier)
                if key not in normalized or key in ambiguous:
                    continue
                value = (int(link.sku_id), int(link.product_id) if link.product_id else None)
                if key in result and result[key] != value:
                    result.pop(key)
                    ambiguous.add(key)
                else:
                    result[key] = value
    return result
