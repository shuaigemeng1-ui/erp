"""Phase 3 可观测性测试：Prometheus /metrics、连接池指标、JSON 日志与网关隔离。"""

from __future__ import annotations

import ast
import json
import logging
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.logging import JsonFormatter
from app.core.prometheus import reset_metrics
from app.main import create_app
from app.modules.gateway.app import create_app as create_gateway_app
from app.modules.gateway.config import GatewayConfig


def test_main_metrics_exposition_and_pool_gauges(monkeypatch) -> None:
    reset_metrics()
    monkeypatch.setattr(settings, "prometheus_metrics_enabled", True)
    monkeypatch.setattr(settings, "prometheus_metrics_token", "")
    app = create_app()
    client = TestClient(app)

    assert client.get("/healthz").status_code == 200
    assert client.get("/api/v1/does-not-exist-route").status_code == 404

    resp = client.get("/metrics")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/plain; version=0.0.4")
    body = resp.text
    assert "# TYPE erp_http_requests_total counter" in body
    assert "# TYPE erp_http_request_duration_seconds histogram" in body
    assert 'erp_http_requests_total{method="GET"' in body
    assert 'erp_db_pool_checkedout{pool="center"}' in body
    assert 'erp_db_pool_checkedout{pool="tenant"}' in body
    assert "erp_tenant_engines_cached " in body
    assert "erp_process_uptime_seconds " in body


def test_main_metrics_token_and_disable_switch(monkeypatch) -> None:
    reset_metrics()
    monkeypatch.setattr(settings, "prometheus_metrics_enabled", True)
    monkeypatch.setattr(settings, "prometheus_metrics_token", "prom-secret-token")
    client = TestClient(create_app())

    assert client.get("/metrics").status_code == 401
    assert client.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/metrics", headers={"Authorization": "Bearer prom-secret-token"}).status_code == 200
    assert client.get("/metrics", headers={"X-Metrics-Token": "prom-secret-token"}).status_code == 200

    monkeypatch.setattr(settings, "prometheus_metrics_enabled", False)
    assert client.get("/metrics", headers={"X-Metrics-Token": "prom-secret-token"}).status_code == 404


def test_main_metrics_rejects_public_client_ip_without_token(monkeypatch) -> None:
    from starlette.requests import Request as StarletteRequest

    from app.core.prometheus import verify_metrics_access

    monkeypatch.setattr(settings, "prometheus_metrics_enabled", True)
    monkeypatch.setattr(settings, "prometheus_metrics_token", "")
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/metrics",
        "headers": [],
        "client": ("8.8.8.8", 44321),
    }
    req = StarletteRequest(scope)
    try:
        verify_metrics_access(req)
        raise AssertionError("expected 403 for public client IP")
    except Exception as exc:  # noqa: BLE001
        assert getattr(exc, "status_code", None) == 403


def test_json_formatter_includes_enriched_observability_fields(monkeypatch) -> None:
    monkeypatch.setattr(settings, "deployment_mode", "all")
    monkeypatch.setattr(settings, "app_version", "v3.0.0-test")
    formatter = JsonFormatter()
    record = logging.LogRecord(
        name="ventasync.http",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="http request completed",
        args=(),
        exc_info=None,
    )
    payload = json.loads(formatter.format(record))
    assert payload["service"] == "erp-api"
    assert payload["mode"] == "all"
    assert payload["version"] == "v3.0.0-test"
    assert "trace_id" in payload


def test_gateway_metrics_standalone_and_isolated(tmp_path: Path) -> None:
    metrics_src = (
        Path(__file__).resolve().parents[2] / "app" / "modules" / "gateway" / "metrics.py"
    ).read_text(encoding="utf-8")
    tree = ast.parse(metrics_src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("app.core")
                assert not alias.name.startswith("app.shared")
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("app.core")
            assert not node.module.startswith("app.shared")

    cfg = GatewayConfig(
        db_path=str(tmp_path / "gw.db"),
        secret_key="gw-secret-key-for-test",
        admin_token="gw-admin-token",
        metrics_enabled=True,
        metrics_token="gw-metrics-token",
    )
    gw_app = create_gateway_app(cfg)
    client = TestClient(gw_app)

    assert client.get("/healthz").status_code == 200
    assert client.get("/metrics").status_code == 401
    resp = client.get("/metrics", headers={"Authorization": "Bearer gw-metrics-token"})
    assert resp.status_code == 200
    assert "erp_gateway_info" in resp.text
    assert 'erp_gateway_http_requests_total{method="GET",route="/healthz",status_class="2xx"} 1' in resp.text
    assert 'erp_gateway_instances{state="total"} 0' in resp.text
    assert 'erp_gateway_webhook_events{status="dead"} 0' in resp.text
