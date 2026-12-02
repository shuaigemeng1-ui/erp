"""分布式选主锁与周期性巡检去重槽位（Redis 协调）。

设计要点：
* ``LeaderElector`` 使用 ``SET key owner NX EX ttl`` 抢占主节点，使用 Lua 原子脚本
  续租（仅当持有者匹配时延长 TTL）与释放（仅当持有者匹配时删除），避免误删他节点锁；
* 生产环境 Redis 不可用默认 ``fail_open=False``（禁止双调度器同时写任务），非生产环境默认
  ``fail_open=True``（避免无 Redis 的单测/本地环境阻塞）；
* ``claim_periodic_slot`` 用于主备切换瞬间防抖，阻止两个相邻周期重复触发同一低频巡检。
"""

from __future__ import annotations

import logging
import os
import socket
import time
from collections.abc import Callable
from typing import Any
from uuid import uuid4

from app.core.config import settings
from app.core.redis import cache_redis

logger = logging.getLogger("ventasync.leader")

LEADER_KEY_PREFIX = "vs:leader:"
SLOT_KEY_PREFIX = "vs:slot:"

_RENEW_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('EXPIRE', KEYS[1], tonumber(ARGV[2]))
end
return 0
"""

_RELEASE_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""


def default_owner_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{uuid4().hex[:12]}"


class LeaderElector:
    """基于 Redis 租约锁的分布式选主器。"""

    def __init__(
        self,
        name: str,
        *,
        ttl_seconds: int = 45,
        owner_id: str | None = None,
        redis_provider: Callable[[], Any] | None = None,
        fail_open: bool | None = None,
    ) -> None:
        clean_name = (name or "scheduler").strip() or "scheduler"
        self.name = clean_name
        self.key = f"{LEADER_KEY_PREFIX}{clean_name}"
        self.ttl_seconds = max(10, int(ttl_seconds))
        self.owner_id = (owner_id or default_owner_id()).strip()
        self._redis_provider = redis_provider or cache_redis
        self._fail_open = (not settings.is_production) if fail_open is None else bool(fail_open)
        self._held = False

    @property
    def is_leader(self) -> bool:
        return self._held

    def _renew(self, client: Any) -> bool:
        eval_fn = getattr(client, "eval", None)
        if callable(eval_fn):
            res = eval_fn(_RENEW_LUA, 1, self.key, self.owner_id, str(self.ttl_seconds))
            return bool(int(res or 0))
        if client.get(self.key) == self.owner_id:
            return bool(client.expire(self.key, self.ttl_seconds))
        return False

    def try_acquire_or_renew(self) -> bool:
        """尝试抢占或续租主锁；返回当前进程是否拥有执行权。"""
        try:
            client = self._redis_provider()
            if self._held and self._renew(client):
                return True
            self._held = False
            acquired = bool(client.set(self.key, self.owner_id, nx=True, ex=self.ttl_seconds))
            self._held = acquired
            return acquired
        except Exception as exc:  # noqa: BLE001 - 协调异常按 fail_open 策略处置
            logger.warning("分布式选主协调失败 key=%s fail_open=%s err=%s", self.key, self._fail_open, exc)
            if self._fail_open:
                self._held = True
                return True
            self._held = False
            return False

    def release(self) -> bool:
        """仅当仍持有锁时释放（原子比较释放，避免误删他节点锁）。"""
        if not self._held:
            return False
        deleted = False
        try:
            client = self._redis_provider()
            eval_fn = getattr(client, "eval", None)
            if callable(eval_fn):
                res = eval_fn(_RELEASE_LUA, 1, self.key, self.owner_id)
                deleted = bool(int(res or 0))
            elif client.get(self.key) == self.owner_id:
                deleted = bool(client.delete(self.key))
        except Exception as exc:  # noqa: BLE001
            logger.warning("释放分布式主锁失败 key=%s err=%s", self.key, exc)
        finally:
            self._held = False
        return deleted


def claim_periodic_slot(
    slot_name: str,
    interval_seconds: int,
    *,
    redis_client: Any | None = None,
) -> bool:
    """跨副本周期任务防抖槽位；Redis 不可用时退回 True（由本地窗口兜底）。"""
    ttl = max(1, int(interval_seconds))
    key = f"{SLOT_KEY_PREFIX}{slot_name}"
    try:
        client = redis_client if redis_client is not None else cache_redis()
        return bool(client.set(key, str(int(time.time())), nx=True, ex=ttl))
    except Exception:  # noqa: BLE001
        logger.debug("claim_periodic_slot 回退放行 slot=%s", slot_name, exc_info=True)
        return True


__all__ = [
    "LEADER_KEY_PREFIX",
    "SLOT_KEY_PREFIX",
    "LeaderElector",
    "claim_periodic_slot",
    "default_owner_id",
]
