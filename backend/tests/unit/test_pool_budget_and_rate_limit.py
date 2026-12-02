"""角色化数据库连接池预算与滑动窗口限流器单元测试。"""

from __future__ import annotations

import pytest

from app.core import rate_limit
from app.core.errors import AppError, ErrorCode
from app.db.session import resolve_pool_budget


class _FakeSortedSetRedis:
    def __init__(self) -> None:
        self.sets: dict[str, dict[str, float]] = {}

    def zremrangebyscore(self, key: str, _min: str, cutoff: float) -> int:
        bucket = self.sets.setdefault(key, {})
        drop = [m for m, score in bucket.items() if score <= float(cutoff)]
        for m in drop:
            bucket.pop(m, None)
        return len(drop)

    def zcard(self, key: str) -> int:
        return len(self.sets.get(key, {}))

    def zadd(self, key: str, mapping: dict[str, float]) -> int:
        bucket = self.sets.setdefault(key, {})
        bucket.update({str(k): float(v) for k, v in mapping.items()})
        return len(mapping)

    def expire(self, _key: str, _seconds: int) -> bool:
        return True


def test_resolve_pool_budget_for_roles() -> None:
    api_budget = resolve_pool_budget("api")
    worker_budget = resolve_pool_budget("worker")
    sched_budget = resolve_pool_budget("scheduler")

    assert api_budget["center_pool_size"] >= worker_budget["center_pool_size"]
    assert worker_budget["tenant_pool_size"] == 2
    assert worker_budget["tenant_engine_cache_size"] == 16
    assert sched_budget["tenant_max_overflow"] == 1
    assert sched_budget["tenant_engine_cache_size"] == 16


def test_sliding_window_rate_limit_enforces_limit_and_headers() -> None:
    rate_limit.reset_local_rate_limits()
    fake = _FakeSortedSetRedis()

    d1 = rate_limit.check_sliding_window_rate_limit(
        "webhook:tiktok", "1.2.3.4", limit=2, window_seconds=60, redis_client=fake
    )
    d2 = rate_limit.check_sliding_window_rate_limit(
        "webhook:tiktok", "1.2.3.4", limit=2, window_seconds=60, redis_client=fake
    )
    assert d1.allowed is True and d1.remaining == 1
    assert d2.allowed is True and d2.remaining == 0

    with pytest.raises(AppError) as exc_info:
        rate_limit.check_sliding_window_rate_limit(
            "webhook:tiktok", "1.2.3.4", limit=2, window_seconds=60, redis_client=fake
        )
    assert exc_info.value.code == ErrorCode.RATE_LIMITED
    assert exc_info.value.status_code == 429
    assert exc_info.value.headers["X-RateLimit-Limit"] == "2"
    assert exc_info.value.headers["X-RateLimit-Remaining"] == "0"
    assert int(exc_info.value.headers["Retry-After"]) >= 1

    # 不同主体互不影响
    other = rate_limit.check_sliding_window_rate_limit(
        "webhook:tiktok", "5.6.7.8", limit=2, window_seconds=60, redis_client=fake
    )
    assert other.allowed is True


def test_sliding_window_fallback_on_redis_failure(monkeypatch) -> None:
    rate_limit.reset_local_rate_limits()
    monkeypatch.setattr(rate_limit, "cache_redis", lambda: (_ for _ in ()).throw(RuntimeError("down")))

    res = rate_limit.check_sliding_window_rate_limit(
        "bulk:export", "1:9", limit=1, window_seconds=60, fail_open=True
    )
    assert res.allowed is True and res.degraded is True
    with pytest.raises(AppError) as exc_info:
        rate_limit.check_sliding_window_rate_limit(
            "bulk:export", "1:9", limit=1, window_seconds=60, fail_open=True
        )
    assert exc_info.value.code == ErrorCode.RATE_LIMITED
