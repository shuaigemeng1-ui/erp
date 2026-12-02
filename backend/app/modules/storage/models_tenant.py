"""租户库模型：文件元数据记录（严格零外键）。

* 对象存储中的文件元数据，对象键必须包含 ``tenant_id`` 前缀，禁止跨租户复用。
"""

from __future__ import annotations

from sqlalchemy import BigInteger, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import IdMixin, TenantBase, TenantIdMixin, TimestampMixin, table_options


class FileRecord(IdMixin, TenantIdMixin, TimestampMixin, TenantBase):
    """文件记录：对象存储中的文件元数据；对象键必须包含 tenant_id。"""

    __tablename__ = "files"
    __table_args__ = (
        UniqueConstraint("tenant_id", "object_key", name="uq_files_tenant_id_object_key"),
        Index("ix_files_tenant_id_created_at", "tenant_id", "created_at"),
        table_options("文件记录表"),
    )

    object_key: Mapped[str] = mapped_column(
        String(512),
        nullable=False,
        comment="对象存储键（含 tenant_id 前缀，禁止跨租户复用）",
    )
    filename: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        comment="原始文件名",
    )
    content_type: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
        default="",
        comment="内容类型（如 image/png）",
    )
    size_bytes: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        default=0,
        comment="文件字节数",
    )
    uploaded_by: Mapped[int | None] = mapped_column(
        BigInteger,
        nullable=True,
        comment="上传人用户ID",
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="active",
        comment="文件状态：active=可用，deleted=已删除",
    )
    storage_profile_id: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True, comment="上传时使用的平台存储配置ID（无外键）"
    )
    storage_provider: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="local",
        server_default="local",
        comment="文件存储厂商（历史文件为本地）",
    )
    url: Mapped[str | None] = mapped_column(
        String(2048), nullable=True, comment="上传成功后保存的长期访问URL"
    )


__all__ = ["FileRecord"]
