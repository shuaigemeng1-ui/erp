"""销售域跨模块回调端口（channels -> sales_port，无反向导入 sales 模块）。"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import BigInteger, String, column, select, table
from sqlalchemy.orm import Session

_ORDERS = table(
    "orders",
    column("id", BigInteger),
    column("tenant_id", BigInteger),
    column("store_id", BigInteger),
    column("external_order_no", String(128)),
)


@dataclass
class _SalesHooks:
    ingest_platform_orders: Callable[..., dict[str, Any]] | None = None
    run_order_sync: Callable[..., dict[str, Any]] | None = None
    enqueue_order_sync: Callable[..., int | None] | None = None
    build_stock_push_items: Callable[..., Sequence[Any]] | None = None
    export_orders_rows: Callable[..., Sequence[dict[str, Any]]] | None = None


_hooks = _SalesHooks()


def register_sales_hooks(
    *,
    ingest_platform_orders: Callable[..., dict[str, Any]] | None = None,
    run_order_sync: Callable[..., dict[str, Any]] | None = None,
    enqueue_order_sync: Callable[..., int | None] | None = None,
    build_stock_push_items: Callable[..., Sequence[Any]] | None = None,
    export_orders_rows: Callable[..., Sequence[dict[str, Any]]] | None = None,
) -> None:
    """由启动接线层（workers.wiring / app.main）注入 sales 实现。"""
    if ingest_platform_orders is not None:
        _hooks.ingest_platform_orders = ingest_platform_orders
    if run_order_sync is not None:
        _hooks.run_order_sync = run_order_sync
    if enqueue_order_sync is not None:
        _hooks.enqueue_order_sync = enqueue_order_sync
    if build_stock_push_items is not None:
        _hooks.build_stock_push_items = build_stock_push_items
    if export_orders_rows is not None:
        _hooks.export_orders_rows = export_orders_rows


def reset_sales_hooks() -> None:
    _hooks.ingest_platform_orders = None
    _hooks.run_order_sync = None
    _hooks.enqueue_order_sync = None
    _hooks.build_stock_push_items = None
    _hooks.export_orders_rows = None


def list_existing_external_order_nos(
    db: Session,
    *,
    tenant_id: int,
    store_id: int,
    external_order_nos: Sequence[str],
) -> set[str]:
    """只读查询指定店铺下已存在的外部订单号（Core 查询，不导入 sales.models_tenant）。"""
    nos = [str(item).strip() for item in external_order_nos if str(item or "").strip()]
    if not nos:
        return set()
    rows = db.execute(
        select(_ORDERS.c.external_order_no).where(
            _ORDERS.c.tenant_id == int(tenant_id),
            _ORDERS.c.store_id == int(store_id),
            _ORDERS.c.external_order_no.in_(nos),
        )
    ).scalars()
    return {str(item) for item in rows}


def call_ingest_platform_orders(*args: Any, **kwargs: Any) -> dict[str, Any] | None:
    fn = _hooks.ingest_platform_orders
    if fn is None:
        raise ImportError("sales.ingest_platform_orders hook 尚未注册")
    return fn(*args, **kwargs)


def call_run_order_sync(*args: Any, **kwargs: Any) -> dict[str, Any]:
    fn = _hooks.run_order_sync
    if fn is None:
        raise ImportError("sales.run_order_sync hook 尚未注册")
    return fn(*args, **kwargs)


def call_enqueue_order_sync(*args: Any, **kwargs: Any) -> int | None:
    fn = _hooks.enqueue_order_sync
    if fn is None:
        raise ImportError("sales.enqueue_order_sync hook 尚未注册")
    return fn(*args, **kwargs)


def call_build_stock_push_items(*args: Any, **kwargs: Any) -> Sequence[Any]:
    fn = _hooks.build_stock_push_items
    if fn is None:
        raise ImportError("sales.build_stock_push_items hook 尚未注册")
    return fn(*args, **kwargs)


def call_export_orders_rows(*args: Any, **kwargs: Any) -> Sequence[dict[str, Any]]:
    fn = _hooks.export_orders_rows
    if fn is None:
        raise ImportError("sales.export_orders_rows hook 尚未注册")
    return fn(*args, **kwargs)


__all__ = [
    "call_build_stock_push_items",
    "call_enqueue_order_sync",
    "call_export_orders_rows",
    "call_ingest_platform_orders",
    "call_run_order_sync",
    "list_existing_external_order_nos",
    "register_sales_hooks",
    "reset_sales_hooks",
]
