from __future__ import annotations

import secrets
from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import db
from app.utils import utcnow

KIND_SOURCE = "source"  # 管理员上传的原文件，永不对外提供
KIND_IMAGE = "image"  # 正文图片，经校验并重编码
KIND_ATTACHMENT = "attachment"  # Markdown 导入时附带、等待转换的原始图片；转换成功后删除


def new_file_id() -> str:
    """不可猜测的 128 位随机标识（32 位十六进制）。"""
    return secrets.token_hex(16)


class StoredFile(db.Model):
    __tablename__ = "stored_files"
    __table_args__ = (
        CheckConstraint("kind in ('source','image','attachment')", name="kind_valid"),
        Index("ix_stored_files_article_id_kind", "article_id", "kind"),
        {"mysql_charset": "utf8mb4"},
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_file_id)
    article_id: Mapped[int] = mapped_column(ForeignKey("articles.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    # 相对 STORAGE_ROOT 的随机键，不含用户可控内容。
    storage_key: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    original_name: Mapped[str] = mapped_column(String(255), nullable=False)  # 仅用于显示
    mime_type: Mapped[str] = mapped_column(String(100), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)

    article = relationship("Article", back_populates="files")
