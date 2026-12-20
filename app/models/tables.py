"""Database tables. Every row carries tenant_id; every query filters on it."""

from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


def _tenant_fk() -> Mapped[str]:
    return mapped_column(
        String(64), ForeignKey("tenants.id"), nullable=False, index=True
    )


class Tenant(Base):
    __tablename__ = "tenants"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    api_key_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    # Demo tenants hold synthetic data only and get a stricter rate limit.
    is_demo: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class IngestRun(Base):
    __tablename__ = "ingest_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = _tenant_fk()
    status: Mapped[str] = mapped_column(String(20), nullable=False)  # running/succeeded/failed
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    files: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    counts: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    # Per-batch breakdown: one entry per page/file/phase with its own counts.
    steps: Mapped[list] = mapped_column(JSONB, nullable=False, server_default="[]")
    error: Mapped[str | None] = mapped_column(Text)


class SourceRecord(Base):
    """Immutable copy of every distinct record received (raw payload + provenance)."""

    __tablename__ = "source_records"
    __table_args__ = (
        UniqueConstraint("tenant_id", "source", "payload_hash", name="uq_source_record"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = _tenant_fk()
    source: Mapped[str] = mapped_column(String(50), nullable=False)
    source_member_id: Mapped[str] = mapped_column(String(64), nullable=False)
    event_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    first_run_id: Mapped[str] = mapped_column(String(36), nullable=False)
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Member(Base):
    """Golden record: one row per (tenant, member_id)."""

    __tablename__ = "members"

    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.id"), primary_key=True
    )
    member_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    first_name: Mapped[str | None] = mapped_column(String(100))
    last_name: Mapped[str | None] = mapped_column(String(100))
    sex: Mapped[str | None] = mapped_column(String(10))
    birth_year: Mapped[int | None] = mapped_column(Integer)
    preferred_language: Mapped[str | None] = mapped_column(String(10))
    phone: Mapped[str | None] = mapped_column(String(30))
    care_manager: Mapped[str | None] = mapped_column(String(100), index=True)
    risk_level: Mapped[str | None] = mapped_column(String(20))
    reported_open_gaps: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    open_gaps: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    last_contact_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_contact_outcome: Mapped[str | None] = mapped_column(String(30))
    phone_ok: Mapped[bool | None] = mapped_column(Boolean)
    sms_ok: Mapped[bool | None] = mapped_column(Boolean)
    # None = unknown -> treated as "do not contact" (fail closed).
    do_not_contact: Mapped[bool | None] = mapped_column(Boolean)
    deceased_date: Mapped[date | None] = mapped_column(Date)
    event_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source_record_id: Mapped[int | None] = mapped_column(BigInteger)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Claim(Base):
    __tablename__ = "claims"
    __table_args__ = (
        UniqueConstraint("tenant_id", "payload_hash", name="uq_claim"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = _tenant_fk()
    member_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    code: Mapped[str] = mapped_column(String(30), nullable=False)
    service_date: Mapped[date] = mapped_column(Date, nullable=False)
    received_date: Mapped[date | None] = mapped_column(Date)
    note: Mapped[str | None] = mapped_column(String(50))
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    first_run_id: Mapped[str] = mapped_column(String(36), nullable=False)


class DuplicateCandidate(Base):
    """Possible same-person pairs under different IDs. Never auto-merged."""

    __tablename__ = "duplicate_candidates"
    __table_args__ = (
        UniqueConstraint("tenant_id", "member_id_a", "member_id_b", name="uq_dup_pair"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = _tenant_fk()
    member_id_a: Mapped[str] = mapped_column(String(64), nullable=False)
    member_id_b: Mapped[str] = mapped_column(String(64), nullable=False)
    reason: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class IngestReject(Base):
    """Dead-letter rows: records that failed validation, kept for replay."""

    __tablename__ = "ingest_rejects"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = _tenant_fk()
    run_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    source: Mapped[str] = mapped_column(String(50), nullable=False)
    position: Mapped[str] = mapped_column(String(100), nullable=False)
    reason: Mapped[str] = mapped_column(String(300), nullable=False)
    payload: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class MergeDecision(Base):
    """Audit trail of merge decisions. Holds field names, never field values."""

    __tablename__ = "merge_decisions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = _tenant_fk()
    run_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    member_id: Mapped[str] = mapped_column(String(64), nullable=False)
    decision: Mapped[str] = mapped_column(String(30), nullable=False)
    detail: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class ContactOutcome(Base):
    __tablename__ = "contact_outcomes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_outcome_idem"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = _tenant_fk()
    member_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    outcome: Mapped[str] = mapped_column(String(30), nullable=False)
    contacted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    care_manager: Mapped[str | None] = mapped_column(String(100))
    idempotency_key: Mapped[str] = mapped_column(String(100), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
