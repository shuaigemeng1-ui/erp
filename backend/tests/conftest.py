"""pytest 全局测试夹具：自动注入运行时跨模块回调接线。"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True, scope="session")
def _wire_app_runtime_hooks() -> None:
    from app.workers.wiring import wire_runtime_hooks

    wire_runtime_hooks()
