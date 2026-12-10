"""Transitions and owner-facing projection for tracked AI operations."""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select, update

from app.config import settings
from app.models.ai_issue import AIIssue
from app.models.ai_routing import AIRoutingSetting
from app.models.ai_settings import AIProviderSetting
from app.services.notification_service import mark_source_read, record_notification
from app.utils.ai_errors import AIFailure
from app.utils.utc import to_utc_iso, utc_now_db

DIGEST_OPERATION = "conversation_digest"
TITLE = "对话摘要生成失败"
NOTICE_SOURCE = "ai_issue"

INTERRUPTED = AIFailure(
    "digest_interrupted", "上一次对话摘要任务中断。",
    "请等待系统重试。若任务已暂停，可在 AI 设置中手动重试。", retryable=True,
)


def retry_limit(value: int | None = None) -> int:
    return max(1, min(10, settings.COACH_IDLE_DIGEST_MAX_ATTEMPTS if value is None else value))


def _serialize(
    issue: AIIssue,
    *,
    provider_display_name: str | None = None,
    model_name: str | None = None,
    model_source: str | None = None,
) -> dict:
    return {
        "id": issue.id, "operation": issue.operation, "title": TITLE, "code": issue.code,
        "message": issue.message, "action": issue.action,
        "status": "paused" if issue.status == "paused" else "retrying",
        "attempts": issue.attempts, "max_attempts": issue.max_attempts,
        "retryable": issue.retryable,
        "next_retry_at": to_utc_iso(issue.next_retry_at) if issue.next_retry_at else None,
        "upstream_status": issue.upstream_status, "provider_name": issue.provider_name,
        "provider_display_name": provider_display_name,
        "model_name": model_name,
        "model_source": model_source,
        "created_at": to_utc_iso(issue.created_at), "updated_at": to_utc_iso(issue.updated_at),
    }


def _resolve_issue_target(
    issue: AIIssue,
    routes: dict[str, AIRoutingSetting],
    providers: dict[str, AIProviderSetting],
    active_provider: AIProviderSetting | None,
) -> tuple[str | None, str | None, str | None]:
    if issue.code == "internal_storage_error":
        return None, None, None
    route = routes.get(issue.operation)
    issue_provider = (issue.provider_name or "").strip().lower() or None
    route_provider = (route.provider_name or "").strip().lower() if route and route.provider_name else None
    route_model = (route.model or "").strip() if route and route.model else None
    provider_key = issue_provider or route_provider
    provider = providers.get(provider_key) if provider_key else active_provider
    if provider is None and issue_provider is None:
        provider = active_provider
    provider_display_name: str | None = None
    if provider is not None:
        provider_display_name = (provider.display_name or "").strip() or (provider.provider_name or "").strip() or None
    elif issue.provider_name:
        provider_display_name = issue.provider_name.strip() or None
    if route_model and (not issue_provider or not route_provider or route_provider == issue_provider):
        return provider_display_name, route_model, "scenario_route"
    model = (provider.model or "").strip() if provider and provider.model else None
    return provider_display_name, (model or None), ("provider_default" if model else None)


def _resolve_issue_model(
    issue: AIIssue,
    routes: dict[str, AIRoutingSetting],
    providers: dict[str, AIProviderSetting],
    active_provider: AIProviderSetting | None,
) -> str | None:
    _, model_name, _ = _resolve_issue_target(issue, routes, providers, active_provider)
    return model_name


def _dedupe_visible_issues(rows: list[AIIssue]) -> list[AIIssue]:
    """Collapse sibling conversation_digest failures into one representative row per user."""
    digest_rows = [row for row in rows if row.operation == DIGEST_OPERATION]
    if len(digest_rows) <= 1:
        return rows
    # Prefer the most recent paused issue, otherwise the most recent retrying/running issue.
    preferred_digest = min(
        digest_rows,
        key=lambda row: (0 if row.status == "paused" else 1),
    )
    kept: list[AIIssue] = []
    for row in rows:
        if row.operation == DIGEST_OPERATION:
            if row.id == preferred_digest.id:
                kept.append(row)
        else:
            kept.append(row)
    return kept


async def list_ai_issues(db, user_id: int) -> dict:
    rows = (await db.scalars(select(AIIssue).where(
        AIIssue.user_id == user_id,
        AIIssue.status.in_(("retrying", "paused", "running")),
        AIIssue.code.is_not(None),
        AIIssue.dismissed_at.is_(None),
    ).order_by(AIIssue.updated_at.desc(), AIIssue.id.desc()))).all()
    rows = _dedupe_visible_issues(list(rows))
    if not rows:
        return {"items": [], "retry_limit": retry_limit()}
    route_rows = (await db.scalars(select(AIRoutingSetting).where(
        AIRoutingSetting.user_id == user_id,
    ))).all()
    provider_rows = (await db.scalars(select(AIProviderSetting).where(
        AIProviderSetting.user_id == user_id,
    ))).all()
    routes = {r.scenario: r for r in route_rows}
    providers = {p.provider_name.lower(): p for p in provider_rows if p.provider_name}
    active_provider = next((p for p in provider_rows if p.is_active), None)
    items = []
    for row in rows:
        provider_display_name, model_name, model_source = _resolve_issue_target(
            row, routes, providers, active_provider,
        )
        items.append(_serialize(
            row,
            provider_display_name=provider_display_name,
            model_name=model_name,
            model_source=model_source,
        ))
    return {
        "items": items,
        "retry_limit": retry_limit(),
    }


async def _read_notice(db, issue: AIIssue) -> None:
    await mark_source_read(db, issue.user_id, source_type=NOTICE_SOURCE, source_id=str(issue.id))


async def record_failure(db, issue: AIIssue, failure: AIFailure, now: datetime, *, provider_name=None) -> None:
    issue.code = failure.code
    issue.message = failure.message
    issue.action = failure.action
    issue.retryable = failure.retryable
    issue.upstream_status = failure.upstream_status
    issue.upstream_code = failure.upstream_code
    if failure.code == "internal_storage_error":
        issue.provider_name = None
    elif provider_name is not None:
        issue.provider_name = provider_name
    issue.updated_at = now
    issue.lease_expires_at = None
    issue.blocks_owner = issue.blocks_owner or failure.configuration
    if failure.retryable and issue.attempts < issue.max_attempts:
        issue.status = "retrying"
        issue.next_retry_at = now + timedelta(minutes=2 ** (issue.attempts - 1))
        return

    issue.status = "paused"
    issue.next_retry_at = None
    if failure.retryable:
        issue.action = "自动重试次数已用完。请在 AI 设置中测试连接，恢复后手动重试。"
    if issue.dismissed_at is None:
        await record_notification(
            db, issue.user_id, kind="coach", priority="high",
            title="对话摘要任务已暂停", body=f"{issue.message} {issue.action}",
            dedupe_key=f"ai_issue:{issue.id}", source_type=NOTICE_SOURCE,
            source_id=str(issue.id), refresh=True,
        )


async def resolve_issue(db, issue: AIIssue, now: datetime) -> None:
    had_notice = issue.code is not None
    issue.status = "resolved"
    issue.blocks_owner = False
    issue.next_retry_at = None
    issue.lease_expires_at = None
    issue.updated_at = now
    if had_notice:
        await _read_notice(db, issue)
    if issue.operation == DIGEST_OPERATION:
        siblings = (await db.scalars(select(AIIssue).where(
            AIIssue.user_id == issue.user_id,
            AIIssue.operation == DIGEST_OPERATION,
            AIIssue.id != issue.id,
            AIIssue.status.in_(("paused", "retrying")),
            AIIssue.code.is_not(None),
        ))).all()
        for sibling in siblings:
            _reset_recovered_issue(sibling, now)
            await _read_notice(db, sibling)


async def change_issue_notice(db, user_id: int, issue_id: int, *, retry: bool) -> bool:
    if db.get_bind().dialect.name == "sqlite":
        # Acquire SQLite's write reservation before reading the mutable row.
        await db.execute(update(AIIssue).where(
            AIIssue.id == issue_id, AIIssue.user_id == user_id,
        ).values(id=AIIssue.id))
    issue = await db.scalar(select(AIIssue).where(
        AIIssue.id == issue_id, AIIssue.user_id == user_id, AIIssue.code.is_not(None),
    ).with_for_update())
    if issue is None:
        return False
    now = utc_now_db()
    if not retry:
        if issue.dismissed_at is None:
            issue.dismissed_at = now
            issue.updated_at = now
        if issue.operation == DIGEST_OPERATION:
            siblings = (await db.scalars(select(AIIssue).where(
                AIIssue.user_id == user_id,
                AIIssue.operation == DIGEST_OPERATION,
                AIIssue.id != issue.id,
                AIIssue.code.is_not(None),
                AIIssue.dismissed_at.is_(None),
            ))).all()
            for sibling in siblings:
                sibling.dismissed_at = now
                sibling.updated_at = now
                await _read_notice(db, sibling)
    elif issue.status in ("paused", "retrying") and (issue.attempts > 0 or issue.dismissed_at):
        issue.status = "retrying"
        issue.attempts = 0
        issue.max_attempts = retry_limit()
        issue.next_retry_at = now
        issue.action = "已重新加入重试队列，系统将很快自动执行。"
        issue.dismissed_at = None
        issue.updated_at = now
        if issue.operation == DIGEST_OPERATION:
            siblings = (await db.scalars(select(AIIssue).where(
                AIIssue.user_id == user_id,
                AIIssue.operation == DIGEST_OPERATION,
                AIIssue.id != issue.id,
                AIIssue.status.in_(("paused", "retrying")),
                AIIssue.code.is_not(None),
            ))).all()
            for sibling in siblings:
                _reset_recovered_issue(sibling, now)
                await _read_notice(db, sibling)
    await _read_notice(db, issue)
    return True


def _reset_recovered_issue(issue: AIIssue, now: datetime) -> None:
    if issue.status in ("paused", "retrying", "running"):
        issue.status = "retrying"
        issue.attempts = 0
        issue.max_attempts = retry_limit()
        issue.next_retry_at = now
        # Invalidate any active worker lease fence so stale in-flight attempts
        # cannot write old timeout/provider errors back over the recovered state.
        issue.lease_expires_at = None
    issue.blocks_owner = False
    issue.code = None
    issue.message = None
    issue.action = None
    issue.upstream_status = None
    issue.upstream_code = None
    issue.dismissed_at = None
    issue.updated_at = now


async def recover_issue_after_check(db, user_id: int, issue_id: int) -> bool:
    """Clear a stale issue alert after connectivity/replacement verification and requeue silently."""
    if db.get_bind().dialect.name == "sqlite":
        await db.execute(update(AIIssue).where(
            AIIssue.id == issue_id, AIIssue.user_id == user_id,
        ).values(id=AIIssue.id))
    issue = await db.scalar(select(AIIssue).where(
        AIIssue.id == issue_id, AIIssue.user_id == user_id,
    ).with_for_update())
    if issue is None:
        return False
    now = utc_now_db()
    _reset_recovered_issue(issue, now)
    await _read_notice(db, issue)
    if issue.operation == DIGEST_OPERATION:
        siblings = (await db.scalars(select(AIIssue).where(
            AIIssue.user_id == user_id,
            AIIssue.operation == DIGEST_OPERATION,
            AIIssue.id != issue.id,
            AIIssue.status.in_(("paused", "retrying", "running")),
            AIIssue.code.is_not(None),
        ))).all()
        for sibling in siblings:
            _reset_recovered_issue(sibling, now)
            await _read_notice(db, sibling)
    return True


async def recover_user_issues(
    db,
    user_id: int,
    *,
    provider_name: str | None = None,
    operation: str | None = None,
) -> int:
    """Clear stale visible issue alerts for a user when their provider/routing is updated."""
    query = select(AIIssue).where(
        AIIssue.user_id == user_id,
        AIIssue.status.in_(("paused", "retrying", "running")),
        AIIssue.code.is_not(None),
    )
    if operation is not None:
        query = query.where(AIIssue.operation == operation)
    if provider_name is not None:
        normalized = provider_name.strip().lower()
        query = query.where(
            (AIIssue.provider_name == normalized) | AIIssue.provider_name.is_(None)
        )
    rows = (await db.scalars(query)).all()
    if not rows:
        return 0
    now = utc_now_db()
    for issue in rows:
        _reset_recovered_issue(issue, now)
        await _read_notice(db, issue)
    return len(rows)
