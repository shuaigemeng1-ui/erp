"""Redis 缓存与登录会话存储。

* 缓存 Redis 与队列 Redis 分开配置（``cache_redis_url`` / ``queue_redis_url``）。
* 会话只存 Redis，Cookie 中只放随机会话 ID；会话可被退出、账号停用、密码变更撤销。
* 所有键都带业务前缀；涉及租户的键必须包含 ``tenant_id``。
"""

from __future__ import annotations

import json
import logging
from functools import lru_cache
from typing import Any

from redis import Redis

from app.core.config import settings
from app.core.errors import AppError, ErrorCode
from app.core.security import new_csrf_token, new_session_id, sha256_hex, utc_now

logger = logging.getLogger(__name__)

SESSION_KEY_PREFIX = "vs:sess:"
USER_SESSIONS_KEY_PREFIX = "vs:user:sess:"
CSRF_KEY_PREFIX = "vs:csrf:"
CSRF_RATE_LIMIT_KEY_PREFIX = "vs:csrf:rl:"
STEP_UP_KEY_PREFIX = "vs:stepup:"
CACHE_KEY_PREFIX = "vs:cache:"
CSRF_RATE_LIMIT_MAX_REQUESTS = 30
CSRF_RATE_LIMIT_WINDOW_SECONDS = 60


@lru_cache(maxsize=1)
def cache_redis() -> Redis:
    """普通缓存/锁 Redis 客户端（惰性创建，导入本模块不会连接）。"""
    return Redis.from_url(settings.cache_redis_url, decode_responses=True)


@lru_cache(maxsize=4)
def _security_redis_for_url(url: str) -> Redis:
    return Redis.from_url(url, decode_responses=True)


def security_redis() -> Redis:
    """安全/会话 Redis 客户端：优先使用独立 ``SECURITY_REDIS_URL``，未配置时回退 ``cache_redis()``。"""
    url = (settings.security_redis_url or "").strip()
    if url:
        return _security_redis_for_url(url)
    return cache_redis()


def _session_key(session_id: str) -> str:
    return f"{SESSION_KEY_PREFIX}{session_id}"


def _user_sessions_key(user_id: int) -> str:
    return f"{USER_SESSIONS_KEY_PREFIX}{user_id}"


def create_session(
    user_id: int, *, scope: str = "tenant"
) -> tuple[str, dict[str, Any], str]:
    """创建登录会话，返回 ``(session_id, payload, csrf_token)``。

    ``scope`` 区分登录端：``tenant`` 只允许访问租户 ERP，``platform`` 只允许
    访问平台管理控制台；会话内保存后由平台/租户依赖分别校验。
    """
    session_id = new_session_id()
    csrf_token = new_csrf_token()
    now_ts = int(utc_now().timestamp())
    payload: dict[str, Any] = {
        "auth_version": 2,
        "user_id": user_id,
        "scope": scope,
        "csrf": csrf_token,
        "created_at": now_ts,
        "last_seen": now_ts,
    }
    client = security_redis()
    ttl = settings.session_ttl_seconds
    client.setex(_session_key(session_id), ttl, json.dumps(payload, ensure_ascii=False))
    client.sadd(_user_sessions_key(user_id), session_id)
    client.expire(_user_sessions_key(user_id), ttl)
    return session_id, payload, csrf_token


def read_session(session_id: str) -> dict[str, Any] | None:
    if not session_id:
        return None
    client = security_redis()
    raw = client.get(_session_key(session_id))
    if not raw:
        return None
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        client.delete(_session_key(session_id))
        return None
    if not isinstance(payload, dict) or "user_id" not in payload or payload.get("auth_version") != 2:
        # 邀请身份修复发布后旧会话不能继续使用；不清空缓存或队列。
        client.delete(_session_key(session_id))
        return None
    return payload


def touch_session(session_id: str, payload: dict[str, Any]) -> None:
    """滑动续期：仅在剩余 TTL 不足一半时写回，避免每个请求都写 Redis。"""
    if not session_id:
        return
    client = security_redis()
    ttl = client.ttl(_session_key(session_id))
    if ttl is None or ttl < 0:
        return
    if ttl > settings.session_ttl_seconds // 2:
        return
    payload = dict(payload)
    payload["last_seen"] = int(utc_now().timestamp())
    client.setex(_session_key(session_id), settings.session_ttl_seconds, json.dumps(payload, ensure_ascii=False))


def delete_session(session_id: str, user_id: int | None = None) -> None:
    if not session_id:
        return
    client = security_redis()
    payload = read_session(session_id)
    client.delete(_session_key(session_id))
    target_user = user_id or (int(payload["user_id"]) if payload else None)
    if target_user:
        client.srem(_user_sessions_key(target_user), session_id)


def revoke_user_sessions(user_id: int) -> int:
    """退出、停用、修改密码时撤销该用户全部会话。"""
    client = security_redis()
    ids = client.smembers(_user_sessions_key(user_id))
    count = 0
    if ids:
        keys = [_session_key(item) for item in ids]
        client.delete(*keys)
        count = len(keys)
    client.delete(_user_sessions_key(user_id))
    return count


def issue_anonymous_csrf(ttl_seconds: int = 7200) -> str:
    """登录前获取 CSRF 令牌：Redis 记录一次性存在性。"""
    token = new_csrf_token()
    security_redis().setex(f"{CSRF_KEY_PREFIX}{token}", ttl_seconds, "1")
    return token


def anonymous_csrf_exists(token: str) -> bool:
    if not token:
        return False
    return bool(security_redis().exists(f"{CSRF_KEY_PREFIX}{token}"))


def refresh_anonymous_csrf(token: str, ttl_seconds: int = 7200) -> bool:
    """若匿名 CSRF 令牌仍有效则续期并返回 True，否则返回 False。"""
    if not token:
        return False
    client = security_redis()
    key = f"{CSRF_KEY_PREFIX}{token}"
    if not client.exists(key):
        return False
    client.expire(key, ttl_seconds)
    return True


def check_csrf_rate_limit(
    ip: str,
    *,
    limit: int = CSRF_RATE_LIMIT_MAX_REQUESTS,
    window_seconds: int = CSRF_RATE_LIMIT_WINDOW_SECONDS,
) -> None:
    """按客户端 IP 限制匿名 CSRF 签发频率，防止 Redis 匿名键泛洪。"""
    normalized_ip = (ip or "").strip() or "unknown"
    key = f"{CSRF_RATE_LIMIT_KEY_PREFIX}{sha256_hex(normalized_ip)[:24]}"
    try:
        client = security_redis()
        count = int(client.incr(key))
        if count == 1:
            client.expire(key, window_seconds)
        if count <= limit:
            return
        ttl = client.ttl(key)
    except Exception as exc:  # noqa: BLE001
        if settings.is_production:
            logger.error("生产环境 CSRF 限流 Redis 不可用", exc_info=True)
            raise AppError(
                ErrorCode.SERVICE_UNAVAILABLE, "安全服务不可用，请稍后重试", status_code=503
            ) from exc
        logger.warning("CSRF 限流检查失败，非生产环境降级放行", exc_info=True)
        return
    retry_after = int(ttl) if ttl and ttl > 0 else window_seconds
    raise AppError(
        ErrorCode.RATE_LIMITED,
        "请求过于频繁，请稍后重试",
        headers={"Retry-After": str(retry_after)},
    )


def consume_anonymous_csrf(token: str) -> bool:
    if not token:
        return False
    client = security_redis()
    key = f"{CSRF_KEY_PREFIX}{token}"
    if not client.get(key):
        return False
    client.delete(key)
    return True


def _step_up_key(session_id: str, user_id: int) -> str:
    return f"{STEP_UP_KEY_PREFIX}{int(user_id)}:{sha256_hex(session_id)[:32]}"


def store_step_up_grant(session_id: str, user_id: int, *, ttl_seconds: int = 600) -> None:
    """在当前会话上写入高危运维二次密码验证授权（存安全 Redis）。"""
    if not session_id or not user_id:
        return
    try:
        security_redis().setex(
            _step_up_key(session_id, user_id), max(30, int(ttl_seconds)), "1"
        )
    except Exception as exc:  # noqa: BLE001
        logger.error("写入 SSH 二次认证授权失败", exc_info=True)
        raise AppError(
            ErrorCode.SERVICE_UNAVAILABLE, "安全服务不可用，请稍后重试", status_code=503
        ) from exc


def has_step_up_grant(session_id: str, user_id: int) -> bool:
    """校验当前会话是否处于二次认证有效期内（异常一律 fail-closed）。"""
    if not session_id or not user_id:
        return False
    try:
        return bool(security_redis().exists(_step_up_key(session_id, user_id)))
    except Exception:  # noqa: BLE001
        logger.warning("校验 SSH 二次认证授权失败", exc_info=True)
        return False


def cache_get_json(key: str) -> Any | None:
    raw = cache_redis().get(f"{CACHE_KEY_PREFIX}{key}")
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def cache_set_json(key: str, value: Any, ttl_seconds: int = 300) -> None:
    cache_redis().setex(f"{CACHE_KEY_PREFIX}{key}", ttl_seconds, json.dumps(value, ensure_ascii=False))


def cache_delete(key: str) -> None:
    cache_redis().delete(f"{CACHE_KEY_PREFIX}{key}")


def acquire_lock(name: str, ttl_seconds: int = 60) -> str | None:
    """Redis 分布式锁（只用于协调，最终防重依赖数据库唯一约束）。"""
    token = new_session_id()
    ok = cache_redis().set(f"vs:lock:{name}", token, nx=True, ex=ttl_seconds)
    return token if ok else None


def release_lock(name: str, token: str) -> None:
    client = cache_redis()
    key = f"vs:lock:{name}"
    if client.get(key) == token:
        client.delete(key)


def ensure_cache_available() -> None:
    try:
        cache_redis().ping()
    except Exception as exc:  # noqa: BLE001 - 连接类异常统一转 503
        raise AppError(ErrorCode.SERVICE_UNAVAILABLE, "缓存服务不可用") from exc
