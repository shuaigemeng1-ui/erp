"""租户侧网关客户端兼容重导出（真实实现已迁至 :mod:`app.shared.gateway_client`）。"""

from __future__ import annotations

from app.shared.gateway_client import GatewayCallError, GatewayClient

__all__ = ["GatewayCallError", "GatewayClient"]
