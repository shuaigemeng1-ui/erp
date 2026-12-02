"""平台商品与规格解析、SKU 编码匹配及库存推送构造（纯逻辑，无数据库依赖）。"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from app.modules.channels.constants import (
    CHANNEL_TIKTOK,
    LINK_STATUS_AMBIGUOUS,
    LINK_STATUS_MAPPED,
    LINK_STATUS_PENDING,
    LISTING_STATUS_ACTIVE,
    LISTING_STATUS_INACTIVE,
    NO_EXTERNAL_SKU,
    normalize_external_id,
)


@dataclass(frozen=True, slots=True)
class SkuCandidate:
    """自动匹配候选：本地启用 SKU。"""

    sku_id: int
    product_id: int
    sku_code: str
    specs: Mapping[str, str] = field(default_factory=dict)
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SkuMatch:
    """自动匹配结果：``mapped`` / ``pending`` / ``ambiguous``。"""

    status: str
    sku_id: int | None = None
    product_id: int | None = None
    reason: str = ""


@dataclass(frozen=True, slots=True)
class RemoteListing:
    """从平台读取到的一条平台商品（item 或 model）快照。"""

    external_item_id: str
    external_sku_id: str
    title: str
    price: Decimal | None
    currency: str
    remote_stock: int | None
    status: str
    specs: Mapping[str, str]
    raw: Mapping[str, Any]
    image_url: str = ""


def _decimal_price(value: Any) -> Decimal | None:
    try:
        price = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return price if price >= 0 else None


def _tiktok_listing_status(product: Mapping[str, Any]) -> str:
    status = str(product.get("status") or "").strip().upper()
    return LISTING_STATUS_ACTIVE if status in {"ACTIVATE", "ACTIVE", "LIVE"} else LISTING_STATUS_INACTIVE


def _tiktok_price(sku: Mapping[str, Any], product: Mapping[str, Any]) -> Decimal | None:
    price = sku.get("price")
    if isinstance(price, Mapping):
        for key in ("sale_price", "original_price", "tax_exclusive_price"):
            value = price.get(key)
            if value is not None:
                parsed = _decimal_price(value)
                if parsed is not None:
                    return parsed
    return _decimal_price(sku.get("price") or product.get("price"))


def _tiktok_currency(sku: Mapping[str, Any], product: Mapping[str, Any]) -> str:
    price = sku.get("price")
    if isinstance(price, Mapping):
        value = str(price.get("currency") or "").strip()
        if value:
            return value[:8]
    for source in (sku, product):
        value = str(source.get("currency") or "").strip()
        if value:
            return value[:8]
    return ""


def _tiktok_image_url(product: Mapping[str, Any]) -> str:
    """TikTok 详情接口的 main_images[].urls/thumb_urls；搜索接口不返回图片。"""
    for key in ("main_images", "images"):
        images = product.get(key)
        if not isinstance(images, Sequence):
            continue
        for image in images:
            if isinstance(image, Mapping):
                for url_key in ("urls", "thumb_urls"):
                    urls = image.get(url_key)
                    if isinstance(urls, Sequence):
                        value = next((str(item) for item in urls if item), "")
                        if value:
                            return value[:1000]
                value = image.get("url") or image.get("thumb_url")
                if value:
                    return str(value)[:1000]
            elif image:
                return str(image)[:1000]
    return ""


def _tiktok_stock(sku: Mapping[str, Any]) -> int | None:
    inventory = sku.get("inventory")
    if isinstance(inventory, Sequence):
        total = 0
        found = False
        for item in inventory:
            if isinstance(item, Mapping) and item.get("quantity") is not None:
                total += int(item.get("quantity") or 0)
                found = True
        if found:
            return total
    quantity = sku.get("quantity")
    if quantity is not None:
        try:
            return int(quantity)
        except (TypeError, ValueError):
            return None
    return None


def _tiktok_specs(sku: Mapping[str, Any]) -> dict[str, str]:
    specs: dict[str, str] = {}
    attributes = sku.get("sales_attributes") or sku.get("attributes")
    if isinstance(attributes, Sequence):
        for item in attributes:
            if not isinstance(item, Mapping):
                continue
            name = str(item.get("name") or item.get("attribute_name") or "").strip()
            value = str(
                item.get("value_name") or item.get("value") or item.get("attribute_value") or ""
            ).strip()
            if name and value:
                specs[name] = value
    return specs


def parse_tiktok_listings(products: Sequence[Mapping[str, Any]]) -> list[RemoteListing]:
    """把 TikTok 商品搜索响应解析为平台商品行（纯逻辑）。"""
    rows: list[RemoteListing] = []
    for product in products:
        if not isinstance(product, Mapping):
            continue
        product_id = normalize_external_id(product.get("id") or product.get("product_id"))
        if not product_id:
            continue
        title = str(product.get("title") or product.get("product_name") or "")[:255]
        status = _tiktok_listing_status(product)
        image_url = _tiktok_image_url(product)
        skus = product.get("skus") or product.get("skus_info") or []
        if not isinstance(skus, Sequence) or not skus:
            skus = [{}]
        for sku in skus:
            if not isinstance(sku, Mapping):
                continue
            # 映射键优先用 seller_sku（与本地 SKU 编码匹配）；API 调用仍使用原始 sku.id
            sku_id = normalize_external_id(
                sku.get("seller_sku") or sku.get("sku_id") or sku.get("id")
            )
            specs = _tiktok_specs(sku)
            rows.append(
                RemoteListing(
                    external_item_id=product_id,
                    external_sku_id=sku_id,
                    title=title,
                    price=_tiktok_price(sku, product),
                    currency=_tiktok_currency(sku, product),
                    remote_stock=_tiktok_stock(sku),
                    status=status,
                    specs=specs,
                    image_url=image_url,
                    raw={
                        "channel": CHANNEL_TIKTOK,
                        "product": dict(product),
                        "sku": dict(sku),
                        "specs": specs,
                    },
                )
            )
    return rows


def normalize_specs(raw_specs: Any) -> dict[str, str]:
    """把规格统一为 ``{规格名: 规格值}``（去空白、键值小写），便于精确比较。"""
    data: Mapping[str, Any]
    if raw_specs is None:
        return {}
    if isinstance(raw_specs, str):
        try:
            parsed = json.loads(raw_specs)
        except (TypeError, ValueError):
            return {}
        return normalize_specs(parsed)
    if isinstance(raw_specs, Mapping):
        data = raw_specs
    elif isinstance(raw_specs, Sequence) and not isinstance(raw_specs, (str, bytes)):
        result: dict[str, str] = {}
        for item in raw_specs:
            if isinstance(item, Mapping):
                name = str(item.get("name") or item.get("key") or "").strip().lower()
                value = str(item.get("value") or item.get("option") or "").strip().lower()
                if name and value:
                    result[name] = value
        return result
    else:
        return {}
    normalized: dict[str, str] = {}
    for key, value in data.items():
        name = str(key or "").strip().lower()
        option = str(value or "").strip().lower()
        if name and option:
            normalized[name] = option
    return normalized


def build_listing_specs(
    item_info: Mapping[str, Any] | None, model: Mapping[str, Any] | None = None
) -> dict[str, str]:
    """由平台 item 的 ``tier_variation`` + model 的 ``tier_index`` 推导规格键值。"""
    if not item_info or not model:
        return {}
    tier_variation = item_info.get("tier_variation") or []
    tier_index = model.get("tier_index") or []
    if not isinstance(tier_variation, Sequence) or not isinstance(tier_index, Sequence):
        return {}
    if not tier_variation or not tier_index:
        return {}
    specs: dict[str, str] = {}
    for position, index in enumerate(tier_index):
        if position >= len(tier_variation):
            return {}
        tier = tier_variation[position]
        if not isinstance(tier, Mapping):
            return {}
        options = tier.get("option_list") or []
        try:
            option = options[int(index)]
        except (IndexError, TypeError, ValueError):
            return {}
        if not isinstance(option, Mapping):
            return {}
        name = str(tier.get("name") or "").strip()
        value = str(option.get("option") or "").strip()
        if not name or not value:
            return {}
        specs[name] = value
    return specs


def match_listing_to_skus(
    *,
    external_sku_id: str | None,
    listing_specs: Mapping[str, str] | None,
    candidates: Sequence[SkuCandidate],
) -> SkuMatch:
    """商家编码精确匹配主编号或别名；规格不用于全租户自动猜测。"""
    from app.modules.catalog.identifiers import normalize_identifier

    code = normalize_identifier(external_sku_id)
    if code:
        code_matches = [
            item
            for item in candidates
            if code in {normalize_identifier(value) for value in (item.sku_code, *item.aliases)}
        ]
        if len(code_matches) == 1:
            return SkuMatch(
                status=LINK_STATUS_MAPPED,
                sku_id=code_matches[0].sku_id,
                product_id=code_matches[0].product_id,
                reason="SKU 编号或别名精确匹配",
            )
        if len(code_matches) > 1:
            return SkuMatch(
                status=LINK_STATUS_AMBIGUOUS,
                reason=f"SKU 编码 {code} 命中 {len(code_matches)} 条本地 SKU",
            )
    return SkuMatch(status=LINK_STATUS_PENDING, reason="未找到唯一编号或别名，需人工映射")


def listing_unique_key(
    store_id: int, external_item_id: str, external_sku_id: str | None
) -> tuple[int, str, str]:
    """平台商品唯一键：无规格商品的 ``external_sku_id`` 归一为空串。"""
    return (
        int(store_id),
        normalize_external_id(external_item_id),
        normalize_external_id(external_sku_id) or NO_EXTERNAL_SKU,
    )


def clamp_stock_quantity(value: Any) -> int:
    """推送平台的可售库存最低为 0（绝不下发负数）。"""
    try:
        quantity = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, quantity)


def extract_listing_model_id(raw: Mapping[str, Any] | None) -> int:
    """从平台原始数据提取 model_id（用于 update_stock）；无规格商品返回 0。"""
    if not raw:
        return 0
    model = raw.get("model")
    if isinstance(model, Mapping):
        return _to_positive_int(model.get("model_id"))
    return _to_positive_int(raw.get("model_id"))


def _to_positive_int(value: Any) -> int:
    try:
        result = int(value)
    except (TypeError, ValueError):
        return 0
    return result if result > 0 else 0


def build_stock_update_payload(
    item_id: int | str, model_id: int, stock: Any
) -> dict[str, Any]:
    """构造 Shopee ``update_stock`` 请求体；model_id 为 0 时不带规格维度。"""
    stock_item: dict[str, Any] = {
        "seller_stock": [{"stock": clamp_stock_quantity(stock)}],
    }
    if int(model_id) > 0:
        stock_item["model_id"] = int(model_id)
    return {"item_id": int(item_id), "stock_list": [stock_item]}


def _stock_from_payload(payload: Mapping[str, Any]) -> int | None:
    """读取平台商品 / 规格的可售库存快照（兼容 v1 / v2 结构）。"""
    stock_v2 = payload.get("stock_info_v2")
    if isinstance(stock_v2, Mapping):
        summary = stock_v2.get("summary_info")
        if isinstance(summary, Mapping) and summary.get("total_available_stock") is not None:
            return int(summary.get("total_available_stock") or 0)
        seller = stock_v2.get("seller_stock")
        if isinstance(seller, Sequence) and seller and isinstance(seller[0], Mapping):
            if seller[0].get("stock") is not None:
                return int(seller[0].get("stock") or 0)
    stock_v1 = payload.get("stock_info")
    if isinstance(stock_v1, Sequence) and stock_v1 and isinstance(stock_v1[0], Mapping):
        current = stock_v1[0].get("current_stock")
        if current is not None:
            return int(current or 0)
    return None


def _price_from_payload(payload: Mapping[str, Any]) -> Decimal | None:
    price_list = payload.get("price_info")
    if isinstance(price_list, Sequence) and price_list:
        first = price_list[0]
        if isinstance(first, Mapping):
            for key in ("current_price", "original_price"):
                if first.get(key) is not None:
                    return _decimal_price(first.get(key))
    for key in ("price", "price_amount"):
        if payload.get(key) is not None:
            return _decimal_price(payload.get(key))
    return None


def _item_status_value(item_status: Any) -> str:
    status = str(item_status or "NORMAL").strip().upper()
    return LISTING_STATUS_ACTIVE if status == "NORMAL" else LISTING_STATUS_INACTIVE


def parse_remote_listings(
    item_infos: Sequence[Mapping[str, Any]],
    models_by_item: Mapping[str, Sequence[Mapping[str, Any]]],
) -> list[RemoteListing]:
    """把平台 item / model 数据解析为平台商品行（纯逻辑，可单测）。"""
    rows: list[RemoteListing] = []
    for item in item_infos:
        item_id = normalize_external_id(item.get("item_id"))
        if not item_id:
            continue
        title = str(item.get("item_name") or "")[:255]
        status = _item_status_value(item.get("item_status"))
        currency = str(item.get("currency") or "")[:8]
        models = models_by_item.get(item_id) or []
        if models:
            for model in models:
                sku = normalize_external_id(model.get("model_sku"))
                rows.append(
                    RemoteListing(
                        external_item_id=item_id,
                        external_sku_id=sku,
                        title=title,
                        price=_price_from_payload(model) or _price_from_payload(item),
                        currency=currency,
                        remote_stock=_stock_from_payload(model),
                        status=status,
                        specs=build_listing_specs(item, model),
                        raw={"item": dict(item), "model": dict(model)},
                    )
                )
        else:
            rows.append(
                RemoteListing(
                    external_item_id=item_id,
                    external_sku_id=normalize_external_id(item.get("item_sku")),
                    title=title,
                    price=_price_from_payload(item),
                    currency=currency,
                    remote_stock=_stock_from_payload(item),
                    status=status,
                    specs={},
                    raw={"item": dict(item)},
                )
            )
    return rows


def attach_item_statuses(
    item_infos: Sequence[Mapping[str, Any]], statuses: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """把 ``get_item_list`` 的商品状态补到 ``get_item_base_info`` 结果里。"""
    result: list[dict[str, Any]] = []
    for item in item_infos:
        payload = dict(item)
        item_id = normalize_external_id(payload.get("item_id"))
        if item_id and statuses.get(item_id):
            payload.setdefault("item_status", statuses[item_id])
        result.append(payload)
    return result


def find_stale_listings(
    existing: Sequence[Any], remote_keys: set[tuple[int, str, str]]
) -> list[Any]:
    """找出本次同步未再从平台返回的历史平台商品（纯函数）。"""
    stale: list[Any] = []
    for row in existing:
        key = listing_unique_key(
            int(row.store_id),
            row.external_item_id,
            row.external_sku_id,
        )
        if key not in remote_keys:
            stale.append(row)
    return stale
