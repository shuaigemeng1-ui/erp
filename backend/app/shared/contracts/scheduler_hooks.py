"""调度器运行时钩子端口（tasks -> scheduler_hooks，消除 tasks -> channels/ops 反向依赖）。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass
class _SchedulerHooks:
    tiktok_refresh_maintenance: Callable[[int], dict[str, Any]] | None = None
    compensate_tenant_webhook_events: Callable[[int], Any] | None = None
    run_center_maintenance: Callable[[Any], Any] | None = None
    register_channel_outbox_routes: Callable[[Callable[..., None]], None] | None = None


_hooks = _SchedulerHooks()


def register_scheduler_hooks(
    *,
    tiktok_refresh_maintenance: Callable[[int], dict[str, Any]] | None = None,
    compensate_tenant_webhook_events: Callable[[int], Any] | None = None,
    run_center_maintenance: Callable[[Any], Any] | None = None,
    register_channel_outbox_routes: Callable[[Callable[..., None]], None] | None = None,
) -> None:
    if tiktok_refresh_maintenance is not None:
        _hooks.tiktok_refresh_maintenance = tiktok_refresh_maintenance
    if compensate_tenant_webhook_events is not None:
        _hooks.compensate_tenant_webhook_events = compensate_tenant_webhook_events
    if run_center_maintenance is not None:
        _hooks.run_center_maintenance = run_center_maintenance
    if register_channel_outbox_routes is not None:
        _hooks.register_channel_outbox_routes = register_channel_outbox_routes


def get_tiktok_refresh_maintenance() -> Callable[[int], dict[str, Any]] | None:
    return _hooks.tiktok_refresh_maintenance


def get_compensate_tenant_webhook_events() -> Callable[[int], Any] | None:
    return _hooks.compensate_tenant_webhook_events


def get_run_center_maintenance() -> Callable[[Any], Any] | None:
    return _hooks.run_center_maintenance


def get_register_channel_outbox_routes() -> Callable[[Callable[..., None]], None] | None:
    return _hooks.register_channel_outbox_routes


def reset_scheduler_hooks() -> None:
    _hooks.tiktok_refresh_maintenance = None
    _hooks.compensate_tenant_webhook_events = None
    _hooks.run_center_maintenance = None
    _hooks.register_channel_outbox_routes = None


__all__ = [
    "get_compensate_tenant_webhook_events",
    "get_register_channel_outbox_routes",
    "get_run_center_maintenance",
    "get_tiktok_refresh_maintenance",
    "register_scheduler_hooks",
    "reset_scheduler_hooks",
]
