"""Evolving Anchor Case (Layer 2) models: persistent cross-chapter pedagogical sandbox / project blueprint.

Architectural invariants (see docs/superpowers/specs/2026-12-11-framework-driven-evolving-case-design.md):
1. Single ownership scope via unique (user_id, owner_type, owner_id) to prevent split-brain across
   Goal / ChatProject / Material (P0-a opens owner_type='goal'; P2 extends project/material).
2. Explicit sandbox isolation via `origin` ('pedagogical_sandbox' | 'user_real_project') so
   hypothetical study designs never pollute verified real-project claims.
3. Orthogonal state separation: `blueprint_json` holds ONLY Layer-2 case module states
   (unbuilt | assumed | in_progress | designed | needs_refactor), decisions, alternatives, and
   open tensions — NEVER user mastery scores (Layer-3 UserConceptState/LearnerEvidence is
   projected read-only at read time).
4. Optimistic locking via `revision` and per-revision idempotency keys to protect against
   concurrent chat/settlement writes and accidental overwrites of user-locked decisions.
"""
from __future__ import annotations

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.sql import func

from app.database import Base


class AnchorCase(Base):
    __tablename__ = "anchor_cases"
    __table_args__ = (
        UniqueConstraint("user_id", "owner_type", "owner_id", name="uq_anchor_cases_owner_scope"),
        CheckConstraint(
            "owner_type IN ('goal', 'project', 'material')",
            name="ck_anchor_cases_owner_type",
        ),
        CheckConstraint(
            "anchor_mode IN ('evolving_system', 'problem_chain', 'recurring_scenario', 'framework_only')",
            name="ck_anchor_cases_mode",
        ),
        CheckConstraint(
            "origin IN ('pedagogical_sandbox', 'user_real_project')",
            name="ck_anchor_cases_origin",
        ),
        CheckConstraint(
            "status IN ('active', 'paused', 'archived')",
            name="ck_anchor_cases_status",
        ),
        CheckConstraint("current_version >= 1", name="ck_anchor_cases_version"),
        CheckConstraint("revision >= 1", name="ck_anchor_cases_revision"),
        Index("ix_anchor_cases_user_status", "user_id", "status"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    owner_type = Column(String(20), nullable=False, default="goal", server_default="goal")
    owner_id = Column(Integer, nullable=False, index=True)
    anchor_mode = Column(String(30), nullable=False, default="evolving_system", server_default="evolving_system")
    origin = Column(String(30), nullable=False, default="pedagogical_sandbox", server_default="pedagogical_sandbox")
    title = Column(String(200), nullable=False)
    goal_summary = Column(Text, nullable=True)
    current_version = Column(Integer, nullable=False, default=1, server_default=text("1"))
    version_label = Column(String(32), nullable=False, default="V1.0", server_default="V1.0")
    blueprint_json = Column(JSON, nullable=False, default=dict)
    status = Column(String(20), nullable=False, default="active", server_default="active")
    revision = Column(Integer, nullable=False, default=1, server_default=text("1"))
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    updated_at = Column(DateTime, nullable=False, server_default=func.now(), onupdate=func.now())


class AnchorCaseRevision(Base):
    __tablename__ = "anchor_case_revisions"
    __table_args__ = (
        CheckConstraint(
            "change_kind IN ('init', 'evolve', 'refactor', 'no_case_change', 'manual_edit')",
            name="ck_anchor_case_revisions_kind",
        ),
        CheckConstraint(
            "status IN ('draft', 'confirmed', 'discarded')",
            name="ck_anchor_case_revisions_status",
        ),
        Index("ix_anchor_case_revisions_case_status", "case_id", "status"),
        Index(
            "uq_anchor_case_revisions_idempotency",
            "user_id",
            "case_id",
            "idempotency_key",
            unique=True,
            sqlite_where=text("idempotency_key IS NOT NULL"),
            postgresql_where=text("idempotency_key IS NOT NULL"),
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    case_id = Column(Integer, ForeignKey("anchor_cases.id", ondelete="CASCADE"), nullable=False, index=True)
    from_version = Column(Integer, nullable=False)
    to_version = Column(Integer, nullable=False)
    to_version_label = Column(String(32), nullable=False)
    change_kind = Column(String(24), nullable=False, default="evolve", server_default="evolve")
    status = Column(String(20), nullable=False, default="confirmed", server_default="confirmed")
    trigger_problem = Column(Text, nullable=True)
    changes_json = Column(JSON, nullable=False, default=dict)
    proposed_blueprint_json = Column(JSON, nullable=True)
    user_summary = Column(Text, nullable=True)
    source = Column(String(30), nullable=False, default="user", server_default="user")
    idempotency_key = Column(String(120), nullable=True)
    linked_chapter_id = Column(Integer, ForeignKey("chapters.id", ondelete="SET NULL"), nullable=True)
    linked_conversation_id = Column(Integer, ForeignKey("chat_conversations.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    confirmed_at = Column(DateTime, nullable=True)
