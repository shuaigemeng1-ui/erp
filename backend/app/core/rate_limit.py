"""统一滑动窗口限流器（基于 cache Redis ZSET + Lua 原子操作，支持本地内存滑窗降级）。

用于公网 Webhook/OAuth 回调保护及租户级高成本导入/导出接口频控，
不占用安全会话/CSRF 专属 ``security_redis`` 实例内存。
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from app.core.config import settings
from app.core.errors import AppError, ErrorCode
from app.core.redis import cache_redis
from app.core.security import sha256_hex

logger = logging.getLogger("ventasync.rate_limit")

SLIDING_WINDOW_KEY_PREFIX = "vs:rl:sw:"

_SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local now_ms = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]
local cutoff = now_ms - window_ms

redis.call('ZREMRANGEBYSCORE', key, '-inf', cutoff)
local count = tonumber(redis.call('ZCARD', key) or 0)
if count >= limit then
    local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
    local reset_ms = window_ms
    if oldest[2] ~= nil then
        reset_ms = math.max(1000, window_ms - (now_ms - tonumber(oldest[2])))
    end
    return {0, count, reset_ms}
end
redis.call('ZADD', key, now_ms, member)
redis.call('PEXPIRE', key, window_ms + 1000)
return {1, count + 1, window_ms}
"""

_LOCAL_LOCK = threading.Lock()
_LOCAL_BUCKETS: dict[str, deque[float]] = {}


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    allowed: bool
    limit: int
    remaining: int
    reset_seconds: int
    degraded: bool = False


def reset_local_rate_limits() -> None:
    """清空进程内滑窗降级桶（用于单元测试隔离）。"""
    with _LOCAL_LOCK:
        _LOCAL_BUCKETS.clear()


def _local_sliding_window(
    bucket_key: str, *, limit: int, window_seconds: int, now_s: float
) -> RateLimitDecision:
    cutoff = now_s - window_seconds
    with _LOCAL_LOCK:
        q = _LOCAL_BUCKETS.setdefault(bucket_key, deque())
        while q and q[0] <= cutoff:
            q.popleft()
        if len(q) >= limit:
            reset_sec = max(1, int(window_seconds - (now_s - q[0]))) if q else window_seconds
            return RateLimitDecision(
                allowed=False,
                limit=limit,
                remaining=0,
                reset_seconds=reset_sec,
                degraded=True,
            )
        q.append(now_s)
        remaining = max(0, limit - len(q))
        return RateLimitDecision(
            allowed=True,
            limit=limit,
            remaining=remaining,
            reset_seconds=window_seconds,
            degraded=True,
        )


def _redis_sliding_window(
    client: Any,
    key: str,
    *,
    limit: int,
    window_seconds: int,
    now_ms: int,
) -> RateLimitDecision:
    window_ms = window_seconds * 1000
    eval_fn = getattr(client, "eval", None)
    if callable(eval_fn):
        member = f"{now_ms}:{uuid4().hex[:8]}"
        res = eval_fn(_SLIDING_WINDOW_LUA, 1, key, str(now_ms), str(window_ms), str(limit), member)
        allowed = bool(int(res[0]))
        count = int(res[1])
        reset_ms = max(1000, int(res[2]))
        reset_sec = max(1, (reset_ms + 999) // 1000)
        remaining = max(0, limit - count) if allowed else 0
        return RateLimitDecision(
            allowed=allowed,
            limit=limit,
            remaining=remaining,
            reset_seconds=reset_sec,
            degraded=False,
        )
    # 兼容不实现 eval() 的简易 FakeRedis：pipeline zremrangebyscore + zcard
    cutoff = now_ms - window_ms
    client.zremrangebyscore(key, "-inf", cutoff)
    count = int(client.zcard(key) or 0)
    if count >= limit:
        return RateLimitDecision(
            allowed=False,
            limit=limit,
            remaining=0,
            reset_seconds=window_seconds,
            degraded=False,
        )
    client.zadd(key, {f"{now_ms}:{uuid4().hex[:8]}": now_ms})
    client.expire(key, window_seconds + 1)
    return RateLimitDecision(
        allowed=True,
        limit=limit,
        remaining=max(0, limit - (count + 1)),
        reset_seconds=window_seconds,
        degraded=False,
    )


def check_sliding_window_rate_limit(
    scope: str,
    subject: str,
    *,
    limit: int,
    window_seconds: int = 60,
    fail_open: bool = True,
    redis_client: Any | None = None,
) -> RateLimitDecision:
    """校验滑动窗口限流；超限抛 ``RATE_LIMITED``（429）并附标准限流响应头。"""
    cap = max(1, int(limit))
    win = max(1, int(window_seconds))
    if not getattr(settings, "rate_limit_enabled", True):
        return RateLimitDecision(allowed=True, limit=cap, remaining=cap, reset_seconds=win)

    clean_scope = (scope or "default").strip() or "default"
    clean_subject = (subject or "anonymous").strip() or "anonymous"
    digest = sha256_hex(f"{clean_scope}|{clean_subject}")[:24]
    key = f"{SLIDING_WINDOW_KEY_PREFIX}{clean_scope}:{digest}"

    now_s = time.time()
    now_ms = int(now_s * 1000)

    try:
        client = redis_client if redis_client is not None else cache_redis()
        decision = _redis_sliding_window(client, key, limit=cap, window_seconds=win, now_ms=now_ms)
    except Exception as exc:  # noqa: BLE001 - Redis 异常时按 fail_open 与本地降级处理
        logger.warning("滑动窗口限流 Redis 异常 scope=%s fail_open=%s err=%s", clean_scope, fail_open, exc)
        if not fail_open and settings.is_production:
            raise AppError(
                ErrorCode.SERVICE_UNAVAILABLE,
                "限流服务暂不可用，请稍后重试",
                status_code=503,
            ) from exc
        decision = _local_sliding_window(key, limit=cap, window_seconds=win, now_s=now_s)

    if not decision.allowed:
        reset_at = int(now_s) + decision.reset_seconds
        raise AppError(
            ErrorCode.RATE_LIMITED,
            "请求过于频繁，请稍后重试",
            headers={
                "Retry-After": str(decision.reset_seconds),
                "X-RateLimit-Limit": str(decision.limit),
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Reset": str(reset_at),
            },
        )
    return decision


def client_ip_from_request(request: Any) -> str:
    """优先使用经 TrustedProxy 解析后的 request.client.host。"""
    client = getattr(request, "client", None)
    host = getattr(client, "host", None) if client is not None else None
    if host:
        return str(host).strip()
    forwarded = request.headers.get("x-forwarded-for", "") if hasattr(request, "headers") else ""
    if forwarded:
        return forwarded.split(",")[0].strip() or "unknown"
    return "unknown"


__all__ = [
    "SLIDING_WINDOW_KEY_PREFIX",
    "RateLimitDecision",
    "check_sliding_window_rate_limit",
    "client_ip_from_request",
    "reset_local_rate_limits",
]
