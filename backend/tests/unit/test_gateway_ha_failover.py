"""集成网关 HA 双实例协同与故障切换语义测试（共享存储下租约互斥、租约过期接管与一次性 state）。"""

from __future__ import annotations

import hashlib
import time
from pathlib import Path

from app.modules.gateway.config import GatewayConfig
from app.modules.gateway.store import GatewayStore


def _new_store(db_path: Path) -> GatewayStore:
    cfg = GatewayConfig(
        db_path=str(db_path),
        secret_key="gateway-ha-secret-key-at-least-32-bytes-ok",
        admin_token="gateway-ha-admin-token-test",
        webhook_relay_secret="relay-secret",
    )
    store = GatewayStore(cfg)
    store.init()
    return store


def test_gateway_dual_instances_lease_exclusion_and_failover(tmp_path: Path) -> None:
    shared_db = tmp_path / "shared-gateway.db"
    node_a = _new_store(shared_db)
    node_b = _new_store(shared_db)

    created = node_a.create_instance(
        instance_uuid="inst-ha-uuid-3",
        tenant_id=3,
        name="t3",
        channels=["tiktok"],
        environments=["production"],
        store_ids=[1],
        callback_url="https://zuhu.example.com/callback",
        token_hash=hashlib.sha256(b"tok").hexdigest(),
    )
    inst_id = int(created["id"])

    ev_id, dup = node_a.create_webhook_event(
        channel="tiktok",
        notification_id="notif-ha-1",
        event_type_code=1,
        event_type_name="ORDER_STATUS_CHANGE",
        platform_shop_id="shop-1",
        instance_id=inst_id,
        tenant_id=3,
        store_id=1,
        payload_cipher="enc",
        payload_sha256="sha",
        next_attempt_at=0,
    )
    assert dup is False

    # 实例 A 领取租约后，实例 B 不可重复领取，也不能用伪造/空租约完成回写
    claimed_a = node_a.claim_webhook_events(limit=10, lease_seconds=60)
    assert len(claimed_a) == 1
    lease_a = claimed_a[0]["lease_token"]
    assert node_b.claim_webhook_events(limit=10, lease_seconds=60) == []

    # 模拟实例 A 宕机导致租约过期：实例 B 无损接管同一事件，且实例 A 延迟恢复后的旧租约被拒绝
    past = int(time.time()) - 10
    with node_b._write() as conn:
        conn.execute(
            "UPDATE gateway_webhook_events SET lease_expires_at = ? WHERE id = ?",
            (past, ev_id),
        )

    claimed_b = node_b.claim_webhook_events(limit=10, lease_seconds=60)
    assert len(claimed_b) == 1
    lease_b = claimed_b[0]["lease_token"]
    assert lease_b != lease_a

    # 实例 A 用过期 lease_a 回写必须失败，实例 B 用新 lease_b 回写成功
    assert node_a.complete_webhook_event(
        ev_id, lease_a, status="delivered", status_code=200, latency_ms=10, delivered=True
    ) is False
    assert node_b.complete_webhook_event(
        ev_id, lease_b, status="delivered", status_code=200, latency_ms=12, delivered=True
    ) is True


def test_gateway_dual_instances_oauth_state_single_consume_and_refresh_lock(tmp_path: Path) -> None:
    shared_db = tmp_path / "shared-gateway-runtime.db"
    node_a = _new_store(shared_db)
    node_b = _new_store(shared_db)

    node_a.create_oauth_state(
        state_hash="st-ha-1",
        instance_id=1,
        tenant_id=3,
        store_id=1,
        channel="tiktok",
        environment="production",
        redirect_path="/stores",
        ttl_seconds=300,
    )
    # 实例 B 消费后，实例 A 重放消费必须被拒绝
    consumed, reason = node_b.consume_oauth_state("st-ha-1", channel="tiktok")
    assert consumed is not None and reason == ""
    again, reason2 = node_a.consume_oauth_state("st-ha-1", channel="tiktok")
    assert again is None and reason2 == "used"

    # 跨实例刷新互斥锁
    lock_a, existing = node_a.acquire_refresh_lock(lock_key="tiktok:1", instance_id=1, owner="node-a", ttl_seconds=120)
    assert lock_a is not None and existing is None
    lock_b, existing_b = node_b.acquire_refresh_lock(lock_key="tiktok:1", instance_id=1, owner="node-b", ttl_seconds=120)
    assert lock_b is None and existing_b is not None and existing_b["owner"] == "node-a"
