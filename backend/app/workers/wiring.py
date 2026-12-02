"""运行时跨模块回调接线层（位于 app.workers，打破双向模块环）。

业务模块之间只依赖 ``app.shared.contracts`` 的抽象端口/注册表；
由应用启动入口（FastAPI ``create_app``、Celery Worker、Scheduler 及测试 ``conftest``）
统一调用 :func:`wire_runtime_hooks` 完成具体实现绑定。

所有包装函数按模块属性动态转发（如 ``sales_service.ingest_platform_orders``），
确保测试环境下的 ``monkeypatch.setattr`` 仍完全有效。
"""

from __future__ import annotations

import threading
from typing import Any

from app.shared.contracts.sales_port import register_sales_hooks
from app.shared.contracts.scheduler_hooks import register_scheduler_hooks

_WIRE_LOCK = threading.RLock()
_WIRED = False


def wire_runtime_hooks(*, force: bool = False) -> None:
    """幂等注册 sales 与 scheduler 的运行时钩子。"""
    global _WIRED
    with _WIRE_LOCK:
        if _WIRED and not force:
            return
        from app.modules.channels import tasks as channel_tasks
        from app.modules.ops import service as ops_service
        from app.modules.sales import service as sales_service
        from app.modules.sales import tasks as sales_tasks

        def _ingest_platform_orders(*args: Any, **kwargs: Any) -> dict[str, Any]:
            return sales_service.ingest_platform_orders(*args, **kwargs)

        def _run_order_sync(*args: Any, **kwargs: Any) -> dict[str, Any]:
            return sales_tasks.run_order_sync(*args, **kwargs)

        def _enqueue_order_sync(*args: Any, **kwargs: Any) -> int | None:
            return sales_service.enqueue_order_sync(*args, **kwargs)

        def _build_stock_push_items(*args: Any, **kwargs: Any):
            return sales_service.build_stock_push_items(*args, **kwargs)

        def _export_orders_rows(*args: Any, **kwargs: Any):
            return sales_service.export_orders_rows(*args, **kwargs)

        def _tiktok_refresh_maintenance(tenant_id: int) -> dict[str, Any]:
            return channel_tasks.tiktok_refresh_maintenance(tenant_id)

        def _compensate_tenant_webhook_events(tenant_id: int) -> Any:
            return channel_tasks.compensate_tenant_webhook_events(tenant_id)

        def _register_channel_outbox_routes(register_fn: Any) -> None:
            channel_tasks.register_outbox_routes(register_fn)

        def _run_center_maintenance(center: Any) -> Any:
            return ops_service.run_center_maintenance(center)

        register_sales_hooks(
            ingest_platform_orders=_ingest_platform_orders,
            run_order_sync=_run_order_sync,
            enqueue_order_sync=_enqueue_order_sync,
            build_stock_push_items=_build_stock_push_items,
            export_orders_rows=_export_orders_rows,
        )
        register_scheduler_hooks(
            tiktok_refresh_maintenance=_tiktok_refresh_maintenance,
            compensate_tenant_webhook_events=_compensate_tenant_webhook_events,
            register_channel_outbox_routes=_register_channel_outbox_routes,
            run_center_maintenance=_run_center_maintenance,
        )
        _WIRED = True


__all__ = ["wire_runtime_hooks"]
