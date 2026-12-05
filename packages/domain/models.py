"""SQLAlchemy ORM models for the full ResearchOS domain (spec §5.1).

PostgreSQL is the system of record. JSONB is used for extensible attributes and
evidence conditions; high-frequency relations use real foreign keys / link tables.
"""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def new_id() -> uuid.UUID:
    return uuid.uuid4()


class Base(DeclarativeBase):
    pass


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class ScopedMixin:
    """Common scientific-entity fields (spec §5.2)."""

    origin_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    review_status: Mapped[str] = mapped_column(Text, nullable=False, default="machine_extracted")
    scope: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    limitations: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    source_refs: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)


# ================================================================ identity
class User(Base, TimestampMixin):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(Text, nullable=False, default="")
    password_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="active")


class ApiKey(Base, TimestampMixin):
    __tablename__ = "api_keys"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    key_hash: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    scopes: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    revoked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Workspace(Base, TimestampMixin):
    __tablename__ = "workspaces"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    settings: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)


class WorkspaceMember(Base, TimestampMixin):
    __tablename__ = "workspace_members"
    __table_args__ = (UniqueConstraint("workspace_id", "user_id", name="uq_member"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    role: Mapped[str] = mapped_column(Text, nullable=False, default="viewer")


# ================================================================ projects
class Project(Base, TimestampMixin):
    __tablename__ = "research_projects"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    research_types: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="active")
    settings: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)


class ResearchContract(Base, TimestampMixin):
    __tablename__ = "research_contracts"
    __table_args__ = (
        UniqueConstraint("project_id", "version", name="uq_contract_version"),
        Index("idx_contract_project_status", "project_id", "approval_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("research_projects.id", ondelete="CASCADE"), nullable=False
    )
    research_question_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    problem_statement: Mapped[str] = mapped_column(Text, nullable=False, default="")
    research_type: Mapped[str] = mapped_column(Text, nullable=False, default="phenomenon_explanation")
    body: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    # body holds: objectives, observations, hypotheses, constraints,
    # primary_success_criteria, secondary_success_criteria, stop_or_pivot_conditions
    approval_status: Mapped[str] = mapped_column(Text, nullable=False, default="draft")
    approved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("research_contracts.id"), nullable=True
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)


class ResearchBranch(Base, TimestampMixin):
    __tablename__ = "research_branches"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("research_projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("research_branches.id"), nullable=True
    )
    root_question_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    base_contract_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fork_event_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    name: Mapped[str] = mapped_column(Text, nullable=False, default="main")
    status: Mapped[str] = mapped_column(Text, nullable=False, default="active")
    status_reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    reopen_conditions: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)


class ResearchQuestion(Base, TimestampMixin):
    __tablename__ = "research_questions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("research_projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    branch_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("research_branches.id"), nullable=True
    )
    text: Mapped[str] = mapped_column(Text, nullable=False)
    research_type: Mapped[str] = mapped_column(Text, nullable=False, default="phenomenon_explanation")
    status: Mapped[str] = mapped_column(Text, nullable=False, default="open")
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)


class Observation(Base, ScopedMixin, TimestampMixin):
    __tablename__ = "observations"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("research_projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    branch_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("research_branches.id"), nullable=True
    )
    description: Mapped[str] = mapped_column(Text, nullable=False)
    conditions: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    measurement: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    quality: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)


# ============================================================== knowledge
class Hypothesis(Base, ScopedMixin, TimestampMixin):
    __tablename__ = "hypotheses"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("research_projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    branch_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("research_branches.id"), nullable=True
    )
    question_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("research_questions.id"), nullable=True
    )
    statement: Mapped[str] = mapped_column(Text, nullable=False)
    assumptions: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    predictions: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    falsification_criteria: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="proposed")
    epistemic_status: Mapped[str] = mapped_column(Text, nullable=False, default="proposed")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("hypotheses.id"), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)


class Assumption(Base, ScopedMixin, TimestampMixin):
    __tablename__ = "assumptions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("research_projects.id", ondelete="CASCADE"), nullable=True, index=True
    )
    text: Mapped[str] = mapped_column(Text, nullable=False)
    explicitness: Mapped[str] = mapped_column(Text, nullable=False, default="explicit")  # explicit|inferred
    support_status: Mapped[str] = mapped_column(Text, nullable=False, default="unverified")
    paper_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("papers.id"), nullable=True)
    hypothesis_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("hypotheses.id"), nullable=True)


class Method(Base, ScopedMixin, TimestampMixin):
    __tablename__ = "methods"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("research_projects.id", ondelete="CASCADE"), nullable=True, index=True
    )
    paper_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("papers.id"), nullable=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    mechanism: Mapped[str] = mapped_column(Text, nullable=False, default="")
    preconditions: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    inputs: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    operations: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    outputs: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    implementation_refs: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)


class Mechanism(Base, ScopedMixin, TimestampMixin):
    __tablename__ = "mechanisms"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("research_projects.id", ondelete="CASCADE"), nullable=True, index=True
    )
    definition: Mapped[str] = mapped_column(Text, nullable=False)
    formalization: Mapped[str] = mapped_column(Text, nullable=False, default="")  # math / latex
    variables: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    conditions: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    counterexamples: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)


class Claim(Base, ScopedMixin, TimestampMixin):
    __tablename__ = "scientific_claims"
    __table_args__ = (
        Index("idx_claim_status", "epistemic_status", "review_status"),
        Index("idx_claim_scope", "scope", postgresql_using="gin"),
        Index("idx_claim_project", "project_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("research_projects.id", ondelete="CASCADE"), nullable=True
    )
    statement: Mapped[str] = mapped_column(Text, nullable=False)
    claim_type: Mapped[str] = mapped_column(Text, nullable=False, default="empirical")
    epistemic_status: Mapped[str] = mapped_column(Text, nullable=False, default="unverified")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("scientific_claims.id"), nullable=True
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)


class Evidence(Base, TimestampMixin):
    __tablename__ = "scientific_evidence"
    __table_args__ = (Index("idx_evidence_locator", "locator", postgresql_using="gin"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    source_kind: Mapped[str] = mapped_column(Text, nullable=False)  # paper|run|derivation|web|note|code
    source_id: Mapped[str] = mapped_column(Text, nullable=False)
    locator: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    content_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    evidence_type: Mapped[str] = mapped_column(Text, nullable=False, default="paper_span")
    strength: Mapped[str] = mapped_column(Text, nullable=False, default="unrated")
    conditions: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    limitations: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    origin_type: Mapped[str] = mapped_column(Text, nullable=False, default="paper_explicit")
    review_status: Mapped[str] = mapped_column(Text, nullable=False, default="machine_extracted")
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")


class ClaimEvidenceLink(Base, TimestampMixin):
    __tablename__ = "claim_evidence_relations"
    __table_args__ = (
        UniqueConstraint("claim_id", "evidence_id", "relation", name="uq_claim_evidence_relation"),
        CheckConstraint(
            "relation IN ('supports','challenges','qualifies','mentions','requires','unknown')",
            name="ck_relation",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    claim_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("scientific_claims.id", ondelete="CASCADE"), nullable=False
    )
    evidence_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("scientific_evidence.id", ondelete="CASCADE"), nullable=False
    )
    relation: Mapped[str] = mapped_column(Text, nullable=False)
    rationale: Mapped[str] = mapped_column(Text, nullable=False, default="")
    scope: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    review_status: Mapped[str] = mapped_column(Text, nullable=False, default="machine_extracted")


class FailureMode(Base, TimestampMixin):
    __tablename__ = "failure_modes"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    method_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("methods.id"), nullable=True)
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("research_projects.id", ondelete="CASCADE"), nullable=True, index=True
    )
    preconditions: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    observed_failure: Mapped[str] = mapped_column(Text, nullable=False)
    confidence: Mapped[str] = mapped_column(Text, nullable=False, default="low")
    causes: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    origin_type: Mapped[str] = mapped_column(Text, nullable=False, default="paper_explicit")
    source_refs: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)


class FailureCase(Base, TimestampMixin):
    """Conditioned negative-result memory (spec §11.2)."""

    __tablename__ = "failure_cases"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("research_projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    method_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("methods.id"), nullable=True)
    hypothesis_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("hypotheses.id"), nullable=True)
    experiment_run_ids: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    conditions: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    observed_behavior: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="observed_negative_result")
    suspected_causes: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    ruled_out_causes: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    limitations: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    retry_if: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    evidence_refs: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    review_status: Mapped[str] = mapped_column(Text, nullable=False, default="pending_review")


class Decision(Base, TimestampMixin):
    __tablename__ = "decisions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("research_projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    branch_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("research_branches.id"), nullable=True
    )
    subject: Mapped[str] = mapped_column(Text, nullable=False)
    options: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    choice: Mapped[str] = mapped_column(Text, nullable=False)
    rationale: Mapped[str] = mapped_column(Text, nullable=False, default="")
    evidence_refs: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    rejected_option_notes: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    conditions_to_revisit: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="active")
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("decisions.id"), nullable=True)
    override_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    unresolved_risks: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)


class KnowledgeEntity(Base, TimestampMixin):
    __tablename__ = "knowledge_entities"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    kind: Mapped[str] = mapped_column(Text, nullable=False)  # method|mechanism|dataset|metric|concept
    canonical_name: Mapped[str] = mapped_column(Text, nullable=False)
    aliases: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    scope: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=True, index=True
    )


class KnowledgeEdge(Base, TimestampMixin):
    __tablename__ = "knowledge_edges"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    from_kind: Mapped[str] = mapped_column(Text, nullable=False)
    from_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    to_kind: Mapped[str] = mapped_column(Text, nullable=False)
    to_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    relation: Mapped[str] = mapped_column(Text, nullable=False)
    source_refs: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="machine_extracted")
    __table_args__ = (Index("idx_edge_from", "from_kind", "from_id"), Index("idx_edge_to", "to_kind", "to_id"))


# ============================================================== literature
class Paper(Base, TimestampMixin):
    __tablename__ = "papers"
    __table_args__ = (
        Index("idx_paper_doi", "workspace_id", "doi", unique=True,
              postgresql_where="doi IS NOT NULL"),
        Index("idx_paper_arxiv", "workspace_id", "arxiv_id", unique=True,
              postgresql_where="arxiv_id IS NOT NULL"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    doi: Mapped[str | None] = mapped_column(Text, nullable=True)
    arxiv_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    authors: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    venue: Mapped[str | None] = mapped_column(Text, nullable=True)
    abstract: Mapped[str] = mapped_column(Text, nullable=False, default="")
    metadata_source: Mapped[str] = mapped_column(Text, nullable=False, default="local")
    full_text_available: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    document_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    extraction: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)  # §6.3 card
    extraction_status: Mapped[str] = mapped_column(Text, nullable=False, default="pending_review")


class Document(Base, TimestampMixin):
    __tablename__ = "documents"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    storage_uri: Mapped[str] = mapped_column(Text, nullable=False)
    sha256: Mapped[str] = mapped_column(Text, nullable=False, index=True)
    mime: Mapped[str] = mapped_column(Text, nullable=False, default="application/pdf")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    parse_status: Mapped[str] = mapped_column(Text, nullable=False, default="pending")
    parse_quality: Mapped[str] = mapped_column(Text, nullable=False, default="medium")
    parser_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)


class DocumentSpan(Base):
    __tablename__ = "document_spans"
    __table_args__ = (
        Index("idx_span_doc_page", "document_id", "page"),
        Index("idx_span_fts", "text_tsv", postgresql_using="gin"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    page: Mapped[int] = mapped_column(Integer, nullable=False)
    section: Mapped[str] = mapped_column(Text, nullable=False, default="")
    span_kind: Mapped[str] = mapped_column(Text, nullable=False, default="paragraph")
    # paragraph|heading|formula|table|figure_caption|reference
    start_offset: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    end_offset: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    bbox: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    parse_quality: Mapped[str] = mapped_column(Text, nullable=False, default="medium")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # full-text search vector maintained by trigger (see migration)
    text_tsv: Mapped[str | None] = mapped_column(TSVECTOR, nullable=True)


class IngestionJob(Base, TimestampMixin):
    __tablename__ = "ingestion_jobs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    source: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    pipeline_stage: Mapped[str] = mapped_column(Text, nullable=False, default="source_discovery")
    stage_status: Mapped[str] = mapped_column(Text, nullable=False, default="pending")
    progress: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    error: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    document_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("documents.id"), nullable=True)
    paper_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("papers.id"), nullable=True)
    stage_history: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)


# ============================================================= experiments
class ExperimentProtocol(Base, TimestampMixin):
    __tablename__ = "experiment_protocols"
    __table_args__ = (UniqueConstraint("protocol_key", "version", name="uq_protocol_version"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    protocol_key: Mapped[str] = mapped_column(Text, nullable=False, index=True)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("research_projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    branch_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("research_branches.id"), nullable=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    research_contract_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    hypothesis_ids: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    research_purpose: Mapped[str] = mapped_column(Text, nullable=False, default="")
    experiment_mode: Mapped[str] = mapped_column(Text, nullable=False, default="exploratory")
    body: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    # body: predictions, variables, datasets, baselines, metrics, reproducibility,
    #       resource_limits, analysis_plan, prohibited_changes (spec §10.1)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="draft")
    approved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("experiment_protocols.id"), nullable=True
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)


class ExperimentRun(Base, TimestampMixin):
    __tablename__ = "experiment_runs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    protocol_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("experiment_protocols.id"), nullable=False, index=True
    )
    protocol_version: Mapped[int] = mapped_column(Integer, nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("research_projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    code_ref: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    # {repository_id, commit_sha, diff_hash}
    data_ref: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    environment: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    backend: Mapped[str] = mapped_column(Text, nullable=False, default="local")
    command: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    seed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    state: Mapped[str] = mapped_column(Text, nullable=False, default="queued")
    external_job_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    exit_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    log_uri: Mapped[str | None] = mapped_column(Text, nullable=True)
    sandbox_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(Text, unique=True, nullable=True)
    budget_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    resource_usage: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)


class RunMetric(Base):
    __tablename__ = "run_metrics"
    __table_args__ = (Index("idx_metric_run", "run_id", "metric_name"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("experiment_runs.id", ondelete="CASCADE"), nullable=False
    )
    metric_name: Mapped[str] = mapped_column(Text, nullable=False)
    value: Mapped[float] = mapped_column(Float, nullable=False)
    step: Mapped[int | None] = mapped_column(Integer, nullable=True)
    split: Mapped[str] = mapped_column(Text, nullable=False, default="other")
    is_primary: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class RunArtifact(Base):
    __tablename__ = "run_artifacts"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("experiment_runs.id", ondelete="CASCADE"), nullable=False
    )
    artifact_type: Mapped[str] = mapped_column(Text, nullable=False, default="file")
    uri: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(Text, nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class IntegrityReport(Base, TimestampMixin):
    __tablename__ = "integrity_reports"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("research_projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    run_group_id: Mapped[str] = mapped_column(Text, nullable=False, default="")
    run_ids: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    protocol_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("experiment_protocols.id"), nullable=True
    )
    verdict: Mapped[str] = mapped_column(Text, nullable=False, default="requires_review")
    checks: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    # [{check, status, detail, evidence_refs}]
    created_by: Mapped[str] = mapped_column(Text, nullable=False, default="results_integrity")


class ExperimentInterpretation(Base, ScopedMixin, TimestampMixin):
    __tablename__ = "experiment_interpretations"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("research_projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    run_group_id: Mapped[str] = mapped_column(Text, nullable=False, default="")
    run_ids: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    hypothesis_ids: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    protocol_ref: Mapped[str] = mapped_column(Text, nullable=False, default="")
    observed_results: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    supported_conclusions: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    unsupported_conclusions: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    alternative_explanations: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    integrity_report_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("integrity_reports.id"), nullable=True
    )
    recommended_next_steps: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    epistemic_update_proposal: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    review_status: Mapped[str] = mapped_column(Text, nullable=False, default="pending_review")
    created_by: Mapped[str] = mapped_column(Text, nullable=False, default="results_integrity")


# ================================================================ workflow
class WorkflowInstance(Base, TimestampMixin):
    __tablename__ = "workflow_instances"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("research_projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    branch_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("research_branches.id"), nullable=True
    )
    workflow_type: Mapped[str] = mapped_column(Text, nullable=False)
    research_state: Mapped[str] = mapped_column(Text, nullable=False, default="observation")
    status: Mapped[str] = mapped_column(Text, nullable=False, default="queued")
    current_node: Mapped[str | None] = mapped_column(Text, nullable=True)
    context: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    checkpoint: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    idempotency_key: Mapped[str | None] = mapped_column(Text, unique=True, nullable=True)
    error: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)


class WorkflowEvent(Base):
    __tablename__ = "workflow_events"
    __table_args__ = (UniqueConstraint("workflow_id", "sequence_no", name="uq_wf_seq"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    workflow_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workflow_instances.id", ondelete="CASCADE"), nullable=False, index=True
    )
    sequence_no: Mapped[int] = mapped_column(BigInteger, nullable=False)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    actor_id: Mapped[str] = mapped_column(Text, nullable=False, default="system")
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class AgentInvocation(Base, TimestampMixin):
    __tablename__ = "agent_invocations"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    workflow_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workflow_instances.id"), nullable=True, index=True
    )
    task_id: Mapped[str] = mapped_column(Text, nullable=False)
    agent_type: Mapped[str] = mapped_column(Text, nullable=False)
    phase: Mapped[str] = mapped_column(Text, nullable=False, default="")
    input_refs: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    output_refs: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    model_provider: Mapped[str] = mapped_column(Text, nullable=False, default="")
    model_name: Mapped[str] = mapped_column(Text, nullable=False, default="")
    prompt_version: Mapped[str] = mapped_column(Text, nullable=False, default="1.0")
    context_visibility: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    usage: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="running")
    error: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)


class AgentOutput(Base, TimestampMixin):
    """Persisted structured outputs of agent invocations (auditability, §7.2)."""

    __tablename__ = "agent_outputs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    invocation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agent_invocations.id", ondelete="CASCADE"), nullable=False
    )
    schema_name: Mapped[str] = mapped_column(Text, nullable=False)
    schema_version: Mapped[str] = mapped_column(Text, nullable=False, default="1.0")
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    validation: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)


# ================================================================ approval
class ApprovalRequest(Base, TimestampMixin):
    __tablename__ = "approval_requests"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("research_projects.id", ondelete="CASCADE"), nullable=True, index=True
    )
    action_type: Mapped[str] = mapped_column(Text, nullable=False)
    risk_level: Mapped[str] = mapped_column(Text, nullable=False, default="R1")
    context: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    resource_scope: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    cost_estimate: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    requested_by: Mapped[str] = mapped_column(Text, nullable=False, default="system")
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    decision: Mapped[str] = mapped_column(Text, nullable=False, default="pending")
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    workflow_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workflow_instances.id"), nullable=True
    )


class AuditLog(Base):
    __tablename__ = "audit_logs"
    __table_args__ = (Index("idx_audit_resource", "resource_kind", "resource_id"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True, index=True)
    actor_id: Mapped[str] = mapped_column(Text, nullable=False, default="system")
    action: Mapped[str] = mapped_column(Text, nullable=False)
    resource_kind: Mapped[str] = mapped_column(Text, nullable=False, default="")
    resource_id: Mapped[str] = mapped_column(Text, nullable=False, default="")
    old_refs: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    new_refs: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    request_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


# ================================================================ platform
class IdempotencyKey(Base):
    __tablename__ = "idempotency_keys"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    scope: Mapped[str] = mapped_column(Text, nullable=False, default="")
    response_ref: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ModelProfile(Base, TimestampMixin):
    __tablename__ = "model_profiles"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=True
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    provider: Mapped[str] = mapped_column(Text, nullable=False, default="openai_compatible")
    model_name: Mapped[str] = mapped_column(Text, nullable=False, default="")
    api_base_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    capabilities: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    # {tool_use, json_schema, vision, context_window, cost_limits, timeout, data_policy}
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class ExecutionProfile(Base, TimestampMixin):
    __tablename__ = "execution_profiles"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=True
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    backend: Mapped[str] = mapped_column(Text, nullable=False, default="local")
    config: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    # ssh: {host_alias, workdir, command_template, key_ref, timeout, output_dir}
    # slurm: {partition, account, gpus, cpus, mem, walltime}
    # docker: {image, network, memory, cpus}
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class EmbeddingRecord(Base):
    """Vector index rows; index backend `pg_numpy` reads these (ADR-02)."""

    __tablename__ = "embedding_records"
    __table_args__ = (Index("idx_embedding_owner", "owner_kind", "owner_id"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    owner_kind: Mapped[str] = mapped_column(Text, nullable=False)  # span|paper|claim|run|failure
    owner_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    workspace_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    model: Mapped[str] = mapped_column(Text, nullable=False, default="hashing-v1")
    dim: Mapped[int] = mapped_column(Integer, nullable=False)
    vector: Mapped[list] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class SecretRecord(Base, TimestampMixin):
    """Encrypted-at-rest secrets (Fernet). Never exposed to prompts or the frontend."""

    __tablename__ = "secret_records"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    __table_args__ = (UniqueConstraint("workspace_id", "name", name="uq_secret_name"),)
