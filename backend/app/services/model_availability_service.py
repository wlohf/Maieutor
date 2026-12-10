"""Per-user, per-provider model availability tracking.

Tracks whether a specific model on a user's saved provider connection is
currently known to be unavailable (e.g., upstream removed or rejected the
model) without storing any raw upstream prose or credentials.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Iterable

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ai_model_preference import AIModelPreference
from app.utils.utc import utc_now_db

logger = logging.getLogger(__name__)

STATUS_AVAILABLE = "available"
STATUS_UNAVAILABLE = "unavailable"
REASON_UPSTREAM_MISSING = "upstream_missing"
PREFLIGHT_TTL = timedelta(minutes=30)

RUNTIME_UNAVAILABLE_CODES = frozenset({
    "model_not_found",
    "empty_response",
    "provider_forbidden",
})
TEST_UNAVAILABLE_CODES = RUNTIME_UNAVAILABLE_CODES | frozenset({
    "invalid_provider_response",
    "provider_request_failed",
})
ALLOWED_UNAVAILABLE_REASONS = TEST_UNAVAILABLE_CODES | frozenset({
    REASON_UPSTREAM_MISSING,
})


def should_mark_model_unavailable(code: str | None, *, explicit_test: bool = False) -> bool:
    """Return True when the classified failure indicates this model is unavailable."""
    normalized = (code or "").strip().lower()
    if not normalized:
        return False
    allowed = TEST_UNAVAILABLE_CODES if explicit_test else RUNTIME_UNAVAILABLE_CODES
    return normalized in allowed


def _normalize_target(provider_name: str | None, model: str | None) -> tuple[str, str]:
    return (provider_name or "").strip().lower(), (model or "").strip()


async def get_model_availability(
    db: AsyncSession,
    user_id: int,
    provider_name: str | None,
    model: str | None,
) -> tuple[str | None, datetime | None]:
    """Return (availability_status, availability_checked_at) for a user's model."""
    prov, mod = _normalize_target(provider_name, model)
    if not prov or not mod or len(mod) > 255:
        return None, None
    row = await db.scalar(select(AIModelPreference).where(
        AIModelPreference.user_id == user_id,
        AIModelPreference.provider_name == prov,
        AIModelPreference.model == mod,
    ))
    if row is None:
        return None, None
    return row.availability_status, row.availability_checked_at


def needs_preflight_probe(
    status: str | None,
    checked_at: datetime | None,
    *,
    now: datetime | None = None,
    ttl: timedelta = PREFLIGHT_TTL,
) -> bool:
    """Return True when the target model has no fresh healthy verification."""
    if status == STATUS_UNAVAILABLE or status != STATUS_AVAILABLE or checked_at is None:
        return True
    current = now or utc_now_db()
    if checked_at.tzinfo is not None and current.tzinfo is None:
        checked_at = checked_at.replace(tzinfo=None)
    elif checked_at.tzinfo is None and current.tzinfo is not None:
        current = current.replace(tzinfo=None)
    return (current - checked_at) > ttl


async def record_model_availability(
    db: AsyncSession,
    user_id: int,
    provider_name: str | None,
    model: str | None,
    *,
    available: bool,
    reason: str | None = None,
) -> None:
    """Upsert availability state inside the caller's transaction."""
    prov, mod = _normalize_target(provider_name, model)
    if not prov or not mod or len(mod) > 255:
        return
    now = utc_now_db()
    safe_reason = None if available else (
        reason if reason in ALLOWED_UNAVAILABLE_REASONS else "model_not_found"
    )
    status = STATUS_AVAILABLE if available else STATUS_UNAVAILABLE

    row = await db.scalar(select(AIModelPreference).where(
        AIModelPreference.user_id == user_id,
        AIModelPreference.provider_name == prov,
        AIModelPreference.model == mod,
    ))
    if row is None:
        try:
            async with db.begin_nested():
                row = AIModelPreference(
                    user_id=user_id,
                    provider_name=prov,
                    model=mod,
                    availability_status=status,
                    availability_reason=safe_reason,
                    availability_checked_at=now,
                )
                db.add(row)
                await db.flush()
            return
        except IntegrityError:
            row = await db.scalar(select(AIModelPreference).where(
                AIModelPreference.user_id == user_id,
                AIModelPreference.provider_name == prov,
                AIModelPreference.model == mod,
            ))
            if row is None:
                return

    row.availability_status = status
    row.availability_reason = safe_reason
    row.availability_checked_at = now


async def record_model_unavailable_isolated(
    user_id: int,
    provider_name: str | None,
    model: str | None,
    *,
    reason: str | None = None,
    sessionmaker=None,
) -> None:
    """Persist an unavailable observation in an independent short transaction."""
    prov, mod = _normalize_target(provider_name, model)
    if not prov or not mod:
        return
    if sessionmaker is None:
        from app.database import async_session_maker
        sessionmaker = async_session_maker
    try:
        async with sessionmaker() as db:
            await record_model_availability(
                db, user_id, prov, mod, available=False, reason=reason,
            )
            await db.commit()
    except Exception as exc:
        logger.debug("Skipping model unavailable observation (%s)", type(exc).__name__)


async def record_model_available_isolated(
    user_id: int,
    provider_name: str | None,
    model: str | None,
    *,
    sessionmaker=None,
) -> None:
    """Persist an available observation with a fresh timestamp in an independent short transaction."""
    prov, mod = _normalize_target(provider_name, model)
    if not prov or not mod or len(mod) > 255:
        return
    if sessionmaker is None:
        from app.database import async_session_maker
        sessionmaker = async_session_maker
    try:
        async with sessionmaker() as db:
            await record_model_availability(
                db, user_id, prov, mod, available=True,
            )
            await db.commit()
    except Exception as exc:
        logger.debug("Skipping model available observation (%s)", type(exc).__name__)


async def clear_unavailable_model_isolated(
    user_id: int,
    provider_name: str | None,
    model: str | None,
    *,
    sessionmaker=None,
) -> None:
    """Recover a previously unavailable model on successful chat without hot-path inserts."""
    prov, mod = _normalize_target(provider_name, model)
    if not prov or not mod:
        return
    if sessionmaker is None:
        from app.database import async_session_maker
        sessionmaker = async_session_maker
    try:
        async with sessionmaker() as db:
            res = await db.execute(
                update(AIModelPreference)
                .where(
                    AIModelPreference.user_id == user_id,
                    AIModelPreference.provider_name == prov,
                    AIModelPreference.model == mod,
                    AIModelPreference.availability_status == STATUS_UNAVAILABLE,
                )
                .values(
                    availability_status=STATUS_AVAILABLE,
                    availability_reason=None,
                    availability_checked_at=utc_now_db(),
                )
            )
            if res.rowcount:
                await db.commit()
    except Exception as exc:
        logger.debug("Skipping model availability recovery (%s)", type(exc).__name__)


async def reconcile_provider_catalog_availability(
    db: AsyncSession,
    user_id: int,
    provider_name: str | None,
    saved_models: Iterable[str],
    discovered_models: Iterable[str],
) -> None:
    """Reconcile saved models against an authoritative upstream catalog fetch."""
    prov = (provider_name or "").strip().lower()
    discovered_set = {str(m).strip() for m in discovered_models if str(m).strip()}
    saved_list = list(dict.fromkeys(str(m).strip() for m in saved_models if str(m).strip()))
    if not prov or not discovered_set or not saved_list:
        return

    existing_rows = (await db.scalars(select(AIModelPreference).where(
        AIModelPreference.user_id == user_id,
        AIModelPreference.provider_name == prov,
        AIModelPreference.model.in_(saved_list),
    ))).all()
    by_model = {row.model: row for row in existing_rows}
    now = utc_now_db()

    for model_id in saved_list:
        if len(model_id) > 255:
            continue
        row = by_model.get(model_id)
        if model_id not in discovered_set:
            if row is None:
                db.add(AIModelPreference(
                    user_id=user_id,
                    provider_name=prov,
                    model=model_id,
                    availability_status=STATUS_UNAVAILABLE,
                    availability_reason=REASON_UPSTREAM_MISSING,
                    availability_checked_at=now,
                ))
            elif row.availability_status != STATUS_UNAVAILABLE:
                row.availability_status = STATUS_UNAVAILABLE
                row.availability_reason = REASON_UPSTREAM_MISSING
                row.availability_checked_at = now
        else:
            # Only auto-clear models that were flagged solely for missing from the catalog;
            # keep explicit runtime/test failures until verified by a real call or test.
            if (
                row is not None
                and row.availability_status == STATUS_UNAVAILABLE
                and row.availability_reason == REASON_UPSTREAM_MISSING
            ):
                row.availability_status = None
                row.availability_reason = None
                row.availability_checked_at = now


async def clear_provider_availability(
    db: AsyncSession,
    user_id: int,
    provider_name: str | None,
) -> None:
    """Clear stale availability flags when a connection's endpoint, key, or protocol changes."""
    prov = (provider_name or "").strip().lower()
    if not prov:
        return
    await db.execute(
        update(AIModelPreference)
        .where(
            AIModelPreference.user_id == user_id,
            AIModelPreference.provider_name == prov,
        )
        .values(
            availability_status=None,
            availability_reason=None,
            availability_checked_at=None,
        )
    )
