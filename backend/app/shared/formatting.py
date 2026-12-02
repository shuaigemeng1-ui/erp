"""通用格式化与归一化纯函数（无模块依赖）。"""

from __future__ import annotations

from datetime import UTC, datetime


def normalize_email(value: str) -> str:
    """规范化邮箱地址。"""
    return (value or "").strip().lower()


def iso_utc(value: datetime | None) -> str | None:
    """时间统一按 UTC ISO 返回（数据库存 naive UTC）。"""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()


__all__ = ["iso_utc", "normalize_email"]
