"""Scheduler 分布式选主、续租切换、SIGTERM 优雅退出与心跳探针单测。"""

from __future__ import annotations

import threading
import time
from pathlib import Path

from app.core import leader
from app.modules.tasks import instance, scheduler


class _FakeLeaderRedis:
    """线程安全的内存 Redis 子集，模拟 TTL 过期与 SET NX EX / GET / EXPIRE / DEL。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._data: dict[str, tuple[str, float | None]] = {}
        self._now = 1000.0

    def advance(self, seconds: float) -> None:
        with self._lock:
            self._now += seconds

    def _purge_expired(self, key: str) -> None:
        entry = self._data.get(key)
        if entry is not None and entry[1] is not None and entry[1] <= self._now:
            self._data.pop(key, None)

    def get(self, key: str) -> str | None:
        with self._lock:
            self._purge_expired(key)
            entry = self._data.get(key)
            return entry[0] if entry is not None else None

    def set(self, key: str, value: str, *, nx: bool = False, ex: int | None = None) -> bool:
        with self._lock:
            self._purge_expired(key)
            if nx and key in self._data:
                return False
            exp = (self._now + ex) if ex is not None else None
            self._data[key] = (str(value), exp)
            return True

    def expire(self, key: str, seconds: int) -> bool:
        with self._lock:
            self._purge_expired(key)
            entry = self._data.get(key)
            if entry is None:
                return False
            self._data[key] = (entry[0], self._now + seconds)
            return True

    def delete(self, key: str) -> int:
        with self._lock:
            return 1 if self._data.pop(key, None) is not None else 0


def test_leader_elector_mutual_exclusion_renew_and_failover() -> None:
    redis_fake = _FakeLeaderRedis()
    n1 = leader.LeaderElector("scheduler:center", ttl_seconds=30, owner_id="node-a", redis_provider=lambda: redis_fake, fail_open=False)
    n2 = leader.LeaderElector("scheduler:center", ttl_seconds=30, owner_id="node-b", redis_provider=lambda: redis_fake, fail_open=False)

    assert n1.try_acquire_or_renew() is True
    assert n2.try_acquire_or_renew() is False
    # 推进时间 20s，n1 续租成功后 n2 依然无法抢占
    redis_fake.advance(20)
    assert n1.try_acquire_or_renew() is True
    assert n2.try_acquire_or_renew() is False
    redis_fake.advance(20)
    assert redis_fake.get(n1.key) == "node-a"

    # n1 主动释放后，n2 立即接管；n2 未持有时 n1.release 不能误删 n2 锁
    assert n1.release() is True
    assert n2.try_acquire_or_renew() is True
    assert n1.release() is False
    assert redis_fake.get(n2.key) == "node-b"


def test_leader_elector_redis_down_policy_and_slot_dedup() -> None:
    def _boom():
        raise ConnectionError("redis unreachable")

    closed_elector = leader.LeaderElector("k", redis_provider=_boom, fail_open=False)
    open_elector = leader.LeaderElector("k", redis_provider=_boom, fail_open=True)
    assert closed_elector.try_acquire_or_renew() is False
    assert open_elector.try_acquire_or_renew() is True

    redis_fake = _FakeLeaderRedis()
    assert leader.claim_periodic_slot("ops:probe", 60, redis_client=redis_fake) is True
    assert leader.claim_periodic_slot("ops:probe", 60, redis_client=redis_fake) is False
    redis_fake.advance(61)
    assert leader.claim_periodic_slot("ops:probe", 60, redis_client=redis_fake) is True


def test_scheduler_main_runs_only_leader_writes_heartbeat_and_graceful_exit(
    tmp_path: Path, monkeypatch
) -> None:
    hb = tmp_path / "sched.hb"
    monkeypatch.setattr(scheduler.settings, "scheduler_heartbeat_file", str(hb))
    monkeypatch.setattr(scheduler.settings, "scheduler_leader_election_enabled", True)
    monkeypatch.setattr(scheduler.settings, "outbox_dispatch_interval_seconds", 5)

    redis_fake = _FakeLeaderRedis()
    calls: list[str] = []
    monkeypatch.setattr(scheduler, "run_once", lambda: calls.append("run_once") or {})
    monkeypatch.setattr(scheduler, "run_cross_db_maintenance", lambda: calls.append("cross_db") or {})
    monkeypatch.setattr(scheduler, "run_lifecycle_retention_maintenance", lambda: calls.append("retention") or {})
    monkeypatch.setattr(
        instance,
        "current_binding",
        lambda: instance.WorkerBinding(
            deployment_mode="center", instance_id=None, tenant_id=None, strict=False
        ),
    )

    # 备节点（已有他节点占锁）：写心跳但不执行任务
    redis_fake.set("vs:leader:scheduler:center:0:0", "other-node", nx=True, ex=60)
    standby = leader.LeaderElector(
        "scheduler:center:0:0", ttl_seconds=30, owner_id="standby", redis_provider=lambda: redis_fake, fail_open=False
    )
    rc = scheduler.main(dispatch_outbox=False, max_ticks=1, stop_event=threading.Event(), elector=standby)
    assert rc == 0
    assert hb.is_file()
    assert (time.time() - hb.stat().st_mtime) < 10
    assert calls == []

    # 主节点（锁空闲）：抢锁执行 1 轮，并在退出时释放锁
    active = leader.LeaderElector(
        "scheduler:center:0:0", ttl_seconds=30, owner_id="primary", redis_provider=lambda: redis_fake, fail_open=False
    )
    redis_fake.delete("vs:leader:scheduler:center:0:0")
    rc2 = scheduler.main(dispatch_outbox=False, max_ticks=1, stop_event=threading.Event(), elector=active)
    assert rc2 == 0
    assert calls == ["run_once", "cross_db", "retention"]
    assert redis_fake.get("vs:leader:scheduler:center:0:0") is None
