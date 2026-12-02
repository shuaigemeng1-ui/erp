"""中心库异步任务与跨库一致性操作记录（无外键）。

用于替代中心库与租户库之间的隐式嵌套提交：
1. 源库写入待办操作状态（pending）并提交；
2. 目标库执行幂等写入并提交；
3. 源库推进终态；若任一步骤异常，由调度器每 5 分钟幂等补偿重试。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, DateTime, Index, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import CenterBase, IdMixin, TimestampMixin, table_options


class CrossDbOperation(IdMixin, TimestampMixin, CenterBase):
    __tablename__ = "cross_db_operations"
    __table_args__ = (
        Index("ix_cross_db_ops_status_retry", "status", "next_retry_at"),
        Index("ix_cross_db_ops_tenant_status", "tenant_id", "status"),
        Index("ix_cross_db_ops_type_key", "op_type", "resource_key"),
        table_options("跨库一致性补偿操作表"),
    )

    op_type: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="操作类型（如 accept_invitation/transfer_owner）"
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="租户ID（逻辑关联）")
    resource_key: Mapped[str] = mapped_column(
        String(128), nullable=False, default="", server_default="", comment="幂等资源标识"
    )
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="pending",
        server_default="pending",
        comment="补偿状态：pending/processing/completed/failed",
    )
    payload_json: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, comment="补偿所需的非敏感业务载荷"
    )
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"), comment="已重试次数"
    )
    max_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=20, server_default=text("20"), comment="最大重试次数"
    )
    next_retry_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="下次可重试时间UTC"
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="完成时间UTC"
    )
    last_error: Mapped[str] = mapped_column(
        String(500), nullable=False, default="", server_default="", comment="最近一次失败原因"
    )
