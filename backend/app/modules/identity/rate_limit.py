"""登录失败限流：同一邮箱 + IP 连续失败 5 次 / 15 分钟，或同邮箱跨 IP 连续失败 15 次 / 15 分钟返回 429。

实现约定（见 plan.txt §3「登录与接口约定」）：

* 使用 ``app/core/redis.py`` 的 ``security_redis()``，键含业务前缀与摘要，不在键中暴露明文邮箱；
* 成功登录清零；失败计数只统计「账号或密码错误」，账号停用不计数；
* 生产环境安全 Redis 不可用时 fail-closed 返回 503，非生产环境降级放行并记录 warning；
* 达到阈值抛 ``AUTH_RATE_LIMITED``（429），并带 ``Retry-After`` 响应头。
"""

from __future__ import annotations

import logging

from app.core.config import settings
from app.core.errors import AppError, ErrorCode
from app.core.redis import security_redis
from app.core.security import sha256_hex

logger = logging.getLogger(__name__)

LOGIN_MAX_FAILURES = 5
LOGIN_EMAIL_MAX_FAILURES = 15
LOGIN_WINDOW_SECONDS = 15 * 60
LOGIN_KEY_PREFIX = "vs:login:fail:"
LOGIN_EMAIL_KEY_PREFIX = "vs:login:fail:email:"


def login_failure_key(email: str, ip: str = "") -> str:
    """失败计数键：邮箱 + IP 的摘要，避免明文邮箱进入 Redis 键。"""
    normalized = (email or "").strip().lower()
    digest = sha256_hex(f"{normalized}|{(ip or '').strip()}")[:32]
    return f"{LOGIN_KEY_PREFIX}{digest}"


def login_email_failure_key(email: str) -> str:
    """纯邮箱维度失败计数键：防止分布式 IP 撞库绕过单 IP 限流。"""
    normalized = (email or "").strip().lower()
    digest = sha256_hex(normalized)[:32]
    return f"{LOGIN_EMAIL_KEY_PREFIX}{digest}"


def is_limited(count: int) -> bool:
    """连续失败次数是否达到限流阈值（纯函数）。"""
    return int(count) >= LOGIN_MAX_FAILURES


def is_email_limited(count: int) -> bool:
    """纯邮箱连续失败次数是否达到限流阈值（纯函数）。"""
    return int(count) >= LOGIN_EMAIL_MAX_FAILURES


def retry_after_seconds(ttl_seconds: int | None) -> int:
    """把剩余 TTL 规范化为 ``Retry-After`` 秒数（无 TTL 时退回窗口长度）。"""
    if not ttl_seconds or ttl_seconds <= 0:
        return LOGIN_WINDOW_SECONDS
    return int(ttl_seconds)


def ensure_login_allowed(email: str, ip: str = "") -> None:
    """登录前检查是否已被限流（邮箱+IP 与纯邮箱双维度）；生产环境 Redis 异常 fail-closed。"""
    key = login_failure_key(email, ip)
    email_key = login_email_failure_key(email)
    try:
        client = security_redis()
        raw_ip = client.get(key)
        if raw_ip is not None and is_limited(int(raw_ip)):
            ttl = client.ttl(key)
            wait_seconds = retry_after_seconds(ttl)
            raise AppError(
                ErrorCode.AUTH_RATE_LIMITED,
                f"登录失败次数过多，请 {wait_seconds // 60 or 1} 分钟后再试",
                headers={"Retry-After": str(wait_seconds)},
            )
        raw_email = client.get(email_key)
        if raw_email is not None and is_email_limited(int(raw_email)):
            ttl = client.ttl(email_key)
            wait_seconds = retry_after_seconds(ttl)
            raise AppError(
                ErrorCode.AUTH_RATE_LIMITED,
                f"该账号登录失败次数过多，请 {wait_seconds // 60 or 1} 分钟后再试",
                headers={"Retry-After": str(wait_seconds)},
            )
    except AppError:
        raise
    except Exception as exc:  # noqa: BLE001
        if settings.is_production:
            logger.error(
                "生产环境登录限流检查失败，拒绝放行 email_mask=%s",
                _mask_email(email),
                exc_info=True,
            )
            raise AppError(
                ErrorCode.SERVICE_UNAVAILABLE,
                "认证安全服务不可用，请稍后重试",
                status_code=503,
            ) from exc
        logger.warning(
            "登录限流检查失败，已降级放行 email_mask=%s",
            _mask_email(email),
            exc_info=True,
        )


def record_login_failure(email: str, ip: str = "") -> int | None:
    """记录一次登录失败（同时累加邮箱+IP与纯邮箱维度，INCR + 首次/刷新过期时间）。"""
    key = login_failure_key(email, ip)
    email_key = login_email_failure_key(email)
    try:
        client = security_redis()
        pipe = client.pipeline()
        pipe.incr(key)
        pipe.expire(key, LOGIN_WINDOW_SECONDS)
        pipe.incr(email_key)
        pipe.expire(email_key, LOGIN_WINDOW_SECONDS)
        results = pipe.execute()
        count = int(results[0])
        email_count = int(results[2])
        if is_limited(count) or is_email_limited(email_count):
            logger.warning("登录失败次数达到阈值 email_mask=%s", _mask_email(email))
        return count
    except Exception:  # noqa: BLE001 - 计数失败不影响登录错误返回
        logger.warning("登录失败计数失败 email_mask=%s", _mask_email(email), exc_info=True)
        return None


def clear_login_failures(email: str, ip: str = "") -> None:
    """登录成功后清零失败计数。"""
    try:
        client = security_redis()
        client.delete(login_failure_key(email, ip))
        client.delete(login_email_failure_key(email))
    except Exception:  # noqa: BLE001 - 清理失败不影响登录成功
        logger.warning("登录失败计数清理失败 email_mask=%s", _mask_email(email), exc_info=True)


def _mask_email(email: str) -> str:
    """日志脱敏：保留首字符与域名。"""
    normalized = (email or "").strip().lower()
    if "@" not in normalized:
        return "***"
    local, _, domain = normalized.partition("@")
    return f"{local[:1]}***@{domain}"
