"""Agent 2 协议常量与请求/状态模型。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.modules.ops.schemas import TelemetryPayload

PROTOCOL_VERSION = 2
# 领取变更任务所需的最低协议：旧 Agent（未上报或 <2）只能领取只读任务
MIN_MUTATION_PROTOCOL = 2
JOB_LEASE_SECONDS = 120
HEARTBEAT_INTERVAL_SECONDS = 30
TELEMETRY_INTERVAL_SECONDS = 30
JOB_POLL_INTERVAL_SECONDS = 5
MAX_TELEMETRY_BATCH = 20

READONLY_JOB_TYPES = frozenset({"logs"})
MUTATION_JOB_TYPES = frozenset({"deploy", "upgrade", "restart", "backup", "config"})
TERMINAL_STATUSES = frozenset({"succeeded", "failed"})
UNKNOWN_STATUS = "unknown"
STATUS_ACTIVE = frozenset({"leased", "running"})
STATUS_VALUES = frozenset(
    {"running", "leased", "succeeded", "failed", "unknown", "reporting"}
)

_PROTOCOL_STATE_KEY = "agent_protocol"
_ATTEMPT_PAYLOAD_KEY = "_agent_attempt"


class NodeHeartbeatIn(BaseModel):
    """节点心跳：兼容 Agent 2 字段，也兼容旧客户端多传/少传。"""

    model_config = ConfigDict(str_strip_whitespace=True, extra="allow")

    hostname: str = Field(default="", max_length=255)
    app_version: str = Field(default="", max_length=64)
    agent_version: str = Field(default="", max_length=32)
    executor_version: str = Field(default="", max_length=32)
    protocol_version: int = Field(default=0, ge=0, le=10000)
    capabilities: list[str] = Field(default_factory=list, max_length=64)
    boot_id: str = Field(default="", max_length=64)
    seq: int = Field(default=0, ge=0, le=2_000_000_000)
    role: str = Field(default="", max_length=32)
    db_version: str = Field(default="", max_length=64)
    uptime_seconds: int | None = Field(default=None, ge=0)
    sent_at: datetime | None = None
    state: dict[str, Any] | None = None


class JobPollIn(BaseModel):
    """任务轮询请求体（旧 Agent 发 ``{}`` 也合法）。"""

    model_config = ConfigDict(str_strip_whitespace=True, extra="allow")

    protocol_version: int = Field(default=0, ge=0, le=10000)
    agent_version: str = Field(default="", max_length=32)
    executor_version: str = Field(default="", max_length=32)
    app_version: str = Field(default="", max_length=64)
    boot_id: str = Field(default="", max_length=64)
    capabilities: list[str] = Field(default_factory=list, max_length=64)
    mutation_job_types: list[str] = Field(default_factory=list, max_length=32)


class JobHeartbeatIn(BaseModel):
    """任务执行心跳（续租）。"""

    model_config = ConfigDict(str_strip_whitespace=True, extra="allow")

    attempt_id: str = Field(default="", max_length=36)
    lease_token: str = Field(default="", max_length=128)
    phase: str = Field(default="running", max_length=32)
    lease_seconds: int = Field(default=JOB_LEASE_SECONDS, ge=1, le=3600)
    agent_version: str = Field(default="", max_length=32)
    protocol_version: int = Field(default=0, ge=0, le=10000)
    event_seq: int = Field(default=0, ge=0, le=1_000_000)
    sent_at: datetime | None = None


class JobEventIn(BaseModel):
    """任务事件：不沿用 ``schemas.AgentJobEvent``（其 ``extra=forbid`` 会 422 新字段）。"""

    model_config = ConfigDict(str_strip_whitespace=True, extra="allow")

    status: str = Field(default="running", max_length=16)
    step_no: int | None = Field(default=None, ge=1, le=100)
    step_name: str = Field(default="", max_length=64)
    step_status: str = Field(default="", max_length=16)
    message: str = Field(default="", max_length=1000)
    result: dict[str, Any] | None = None
    error: str = Field(default="", max_length=500)
    checks: dict[str, Any] | None = None
    attempt_id: str = Field(default="", max_length=36)
    lease_token: str = Field(default="", max_length=128)
    event_seq: int = Field(default=0, ge=0, le=1_000_000)
    agent_protocol_version: int = Field(default=0, ge=0, le=10000)


class JobReconcileIn(BaseModel):
    """节点本地执行批次 / 阶段 / 结果上报（unknown 核对，不重跑变更）。"""

    model_config = ConfigDict(str_strip_whitespace=True, extra="allow")

    attempt_id: str = Field(default="", max_length=36)
    lease_token: str = Field(default="", max_length=128)
    status: str = Field(default="", max_length=32)
    local_status: str = Field(default="", max_length=32)
    phase: str = Field(default="", max_length=64)
    batch: int | None = Field(default=None, ge=0)
    batches: Any | None = None
    step_no: int | None = Field(default=None, ge=0, le=100)
    step_name: str = Field(default="", max_length=64)
    result: dict[str, Any] | None = None
    error: str = Field(default="", max_length=500)
    checks: dict[str, Any] | None = None
    event_seq: int = Field(default=0, ge=0, le=1_000_000)
    phases: list[dict[str, Any]] = Field(default_factory=list, max_length=200)


class TelemetrySampleIn(TelemetryPayload):
    """单条指标样本：在旧 ``TelemetryPayload`` 上增加去重字段并容忍未知字段。"""

    model_config = ConfigDict(extra="allow")

    boot_id: str = Field(default="", max_length=64)
    sample_seq: int | None = Field(default=None, ge=0, le=2_000_000_000)


class AgentTelemetryPayload(BaseModel):
    """Agent Telemetry 上报包：兼容单条与批量 samples 结构，容忍协议扩展字段。"""

    model_config = ConfigDict(str_strip_whitespace=True, extra="allow")

    samples: list[dict[str, Any]] | None = Field(default=None, max_length=120)
    boot_id: str = Field(default="", max_length=64)
    protocol_version: int = Field(default=0, ge=0, le=10000)
    capabilities: list[str] | None = None
    agent_version: str | None = Field(default=None, max_length=32)
    executor_version: str | None = Field(default=None, max_length=32)
    app_version: str | None = Field(default=None, max_length=64)
    db_version: str | None = Field(default=None, max_length=64)


@dataclass(frozen=True, slots=True)
class AttemptState:
    attempt_id: str
    lease_token: str
    event_seq: int
    protocol_version: int
