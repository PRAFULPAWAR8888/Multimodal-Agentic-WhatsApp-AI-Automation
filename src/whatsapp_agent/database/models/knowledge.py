import enum
import uuid
from datetime import datetime
from typing import Optional, Dict, Any
from sqlalchemy import String, ForeignKey, JSON, Index
from sqlalchemy.orm import Mapped, mapped_column
from pgvector.sqlalchemy import Vector

from whatsapp_agent.database.base import Base, UUIDPrimaryKeyMixin, TimestampMixin, SoftDeleteMixin


class KnowledgeSourceType(str, enum.Enum):
    PDF = "PDF"
    WEBSITE = "WEBSITE"
    TEXT = "TEXT"
    FAQ = "FAQ"
    PRODUCT_CATALOG = "PRODUCT_CATALOG"
    POLICY = "POLICY"
    MANUAL = "MANUAL"
    CSV = "CSV"
    IMAGE = "IMAGE"


class KnowledgeSourceStatus(str, enum.Enum):
    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    ACTIVE = "ACTIVE"
    FAILED = "FAILED"
    OUTDATED = "OUTDATED"


class KnowledgeSource(Base, UUIDPrimaryKeyMixin, TimestampMixin, SoftDeleteMixin):
    """KnowledgeSource model."""
    __tablename__ = "knowledge_sources"
    __table_args__ = (
        Index("ix_knowledge_sources_workspace_status", "workspace_id", "status"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id"), index=True, nullable=False)
    source_type: Mapped[KnowledgeSourceType] = mapped_column(nullable=False)
    title: Mapped[str] = mapped_column(String, nullable=False)
    source_uri: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    version: Mapped[int] = mapped_column(default=1)
    status: Mapped[KnowledgeSourceStatus] = mapped_column(default=KnowledgeSourceStatus.PENDING)
    content_hash: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    processing_error: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    document_count: Mapped[int] = mapped_column(default=0)
    chunk_count: Mapped[int] = mapped_column(default=0)
    processed_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)


class DocumentChunk(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """DocumentChunk model."""
    __tablename__ = "document_chunks"
    __table_args__ = (
        Index("ix_document_chunks_workspace_source", "workspace_id", "source_id"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id"), index=True, nullable=False)
    source_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("knowledge_sources.id"), index=True, nullable=False)
    chunk_index: Mapped[int] = mapped_column(nullable=False)
    content: Mapped[str] = mapped_column(String, nullable=False)
    content_hash: Mapped[str] = mapped_column(String, nullable=False)
    metadata_json: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSON, nullable=True)
    embedding: Mapped[Optional[Any]] = mapped_column(Vector(384), nullable=True)
