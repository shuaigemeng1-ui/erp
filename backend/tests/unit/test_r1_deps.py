"""R1 租户上下文协程线程池下沉与异常/取消清理单测。"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock

import anyio
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import deps
from app.core.access import EffectivePermissions
from app.core.auth import AuthenticatedUser, TenantAccessInfo
from app.core.context import TenantDbRoute, get_tenant_context, require_tenant_context
from app.modules.access.service import AccessSnapshot


def _fake_fixtures() -> tuple[AuthenticatedUser, TenantDbRoute, TenantAccessInfo, AccessSnapshot]:
    fake_user = AuthenticatedUser(
        user_id=7,
        email="r1-tester@example.com",
        display_name="R1测试用户",
        status="active",
    )
    fake_route = TenantDbRoute(
        tenant_id=42,
        host="127.0.0.1",
        port=3306,
        database="vs_tenant_42",
        username="vs_t_42",
        password="secret",
        credentials_version=1,
    )
    fake_access = TenantAccessInfo(
        tenant_id=42,
        tenant_code="demo",
        tenant_name="演示租户",
        tenant_status="active",
        timezone="Asia/Shanghai",
        member_id=11,
        member_status="active",
    )
    fake_snapshot = AccessSnapshot(
        permission_version=3,
        effective=EffectivePermissions(),
        feature_flags=frozenset({"order.sync"}),
    )
    return fake_user, fake_route, fake_access, fake_snapshot


def test_tenant_context_offloads_blocking_calls_to_worker_thread(monkeypatch) -> None:
    fake_user, fake_route, fake_access, fake_snapshot = _fake_fixtures()
    recorded_threads: dict[str, int] = {}

    @contextmanager
    def fake_center_session():
        recorded_threads["center_enter"] = threading.get_ident()
        try:
            yield MagicMock(name="center_session")
        finally:
            recorded_threads["center_exit"] = threading.get_ident()

    @contextmanager
    def fake_tenant_session(route):  # noqa: ANN001
        recorded_threads["tenant_enter"] = threading.get_ident()
        try:
            yield MagicMock(name="tenant_session")
        finally:
            recorded_threads["tenant_exit"] = threading.get_ident()

    def fake_load_access(center, tenant_id, user_id):  # noqa: ANN001
        recorded_threads["load_access"] = threading.get_ident()
        return fake_access

    def fake_load_route(center, tenant_id):  # noqa: ANN001
        recorded_threads["load_route"] = threading.get_ident()
        return fake_route

    def fake_load_snapshot(db, tenant_id, member_id):  # noqa: ANN001
        recorded_threads["load_snapshot"] = threading.get_ident()
        return fake_snapshot

    monkeypatch.setattr(deps, "center_session", fake_center_session)
    monkeypatch.setattr(deps, "tenant_session", fake_tenant_session)
    monkeypatch.setattr(deps, "load_tenant_access", fake_load_access)
    monkeypatch.setattr(deps, "load_tenant_db_route", fake_load_route)
    monkeypatch.setattr(deps, "load_access_snapshot", fake_load_snapshot)

    test_app = FastAPI()

    @test_app.middleware("http")
    async def _attach_scope(request, call_next):
        request.state.session_payload = {"user_id": 7, "scope": "tenant"}
        return await call_next(request)

    test_app.dependency_overrides[deps.current_user] = lambda: fake_user

    @test_app.get("/tenants/{tenant_id}/async-check")
    async def async_check(ctx: deps.TenantCtx) -> dict[str, int | str]:
        recorded_threads["event_loop"] = threading.get_ident()
        current = require_tenant_context()
        return {
            "tenant_id": current.tenant_id,
            "dep_tenant_id": ctx.tenant_id,
        }

    with TestClient(test_app) as client:
        response = client.get("/tenants/42/async-check")

    assert response.status_code == 200, response.text
    assert response.json() == {"tenant_id": 42, "dep_tenant_id": 42}
    loop_tid = recorded_threads["event_loop"]
    for stage in (
        "center_enter",
        "center_exit",
        "load_access",
        "load_route",
        "tenant_enter",
        "load_snapshot",
        "tenant_exit",
    ):
        assert recorded_threads[stage] != loop_tid, f"{stage} ran on event loop thread"
    assert get_tenant_context(required=False) is None


def test_tenant_context_closes_tenant_session_when_snapshot_fails(monkeypatch) -> None:
    fake_user, fake_route, fake_access, _ = _fake_fixtures()
    exit_calls: list[type[BaseException] | None] = []

    @contextmanager
    def fake_center_session():
        yield MagicMock(name="center_session")

    class FakeTenantCM:
        def __enter__(self):
            return MagicMock(name="tenant_session")

        def __exit__(self, exc_type, exc_val, exc_tb):  # noqa: ANN001
            exit_calls.append(exc_type)
            return False

    monkeypatch.setattr(deps, "center_session", fake_center_session)
    monkeypatch.setattr(deps, "tenant_session", lambda route: FakeTenantCM())
    monkeypatch.setattr(deps, "load_tenant_access", lambda center, tenant_id, user_id: fake_access)
    monkeypatch.setattr(deps, "load_tenant_db_route", lambda center, tenant_id: fake_route)

    def broken_snapshot(db, tenant_id, member_id):  # noqa: ANN001
        raise RuntimeError("snapshot boom")

    monkeypatch.setattr(deps, "load_access_snapshot", broken_snapshot)

    async def _run() -> None:
        request = SimpleNamespace(
            state=SimpleNamespace(session_payload={"user_id": 7, "scope": "tenant"})
        )
        agen = deps.tenant_context(request=request, user=fake_user, tenant_id=42)
        with pytest.raises(RuntimeError, match="snapshot boom"):
            await agen.__anext__()

    anyio.run(_run)
    assert exit_calls == [RuntimeError]
    assert get_tenant_context(required=False) is None


def test_tenant_context_shields_session_exit_on_cancellation(monkeypatch) -> None:
    fake_user, fake_route, fake_access, fake_snapshot = _fake_fixtures()
    exit_threads: list[int] = []

    @contextmanager
    def fake_center_session():
        yield MagicMock(name="center_session")

    @contextmanager
    def fake_tenant_session(route):  # noqa: ANN001
        try:
            yield MagicMock(name="tenant_session")
        finally:
            exit_threads.append(threading.get_ident())

    monkeypatch.setattr(deps, "center_session", fake_center_session)
    monkeypatch.setattr(deps, "tenant_session", fake_tenant_session)
    monkeypatch.setattr(deps, "load_tenant_access", lambda center, tenant_id, user_id: fake_access)
    monkeypatch.setattr(deps, "load_tenant_db_route", lambda center, tenant_id: fake_route)
    monkeypatch.setattr(deps, "load_access_snapshot", lambda db, tenant_id, member_id: fake_snapshot)

    loop_thread_id: int | None = None

    async def _run() -> None:
        nonlocal loop_thread_id
        loop_thread_id = threading.get_ident()
        request = SimpleNamespace(
            state=SimpleNamespace(session_payload={"user_id": 7, "scope": "tenant"})
        )

        async with anyio.create_task_group() as tg:
            async def _task() -> None:
                agen = deps.tenant_context(request=request, user=fake_user, tenant_id=42)
                try:
                    ctx = await agen.__anext__()
                    assert ctx.tenant_id == 42
                    assert require_tenant_context().tenant_id == 42
                    tg.cancel_scope.cancel()
                    await anyio.sleep(10)
                except BaseException as exc:
                    with pytest.raises(anyio.get_cancelled_exc_class()):
                        await agen.athrow(exc)
                    raise
                else:
                    await agen.aclose()

            tg.start_soon(_task)

        assert request.state.tenant_db is None

    anyio.run(_run)
    assert len(exit_threads) == 1
    assert exit_threads[0] != loop_thread_id
    assert get_tenant_context(required=False) is None
