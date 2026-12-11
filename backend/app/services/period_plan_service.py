"""Period plan (month / week) validation, CRUD, optimistic locking, and overview aggregation."""
from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, timedelta
import re
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.daily_plan import DailyPlan
from app.models.period_plan import PeriodPlan, PeriodPlanRevision
from app.models.user import User
from app.services.plan_integrity_service import render_plan
from app.services.user_today import user_today
from app.utils.mutation_lock import lock_user_mutation
from app.utils.utc import to_utc_iso, utc_now_db

MONTH_KEY_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
WEEK_KEY_RE = re.compile(r"^\d{4}-W(0[1-9]|[1-4]\d|5[0-3])$")
_CHECKLIST_RE = re.compile(r"^\s*[-*]\s+\[([ xX])\]\s*(.*)$")
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->")


@dataclass(frozen=True)
class PeriodWindow:
    period_type: str
    period_key: str
    start_date: date
    end_date: date
    label: str
    week_number: int | None = None


def validate_month_key(month_key: str) -> PeriodWindow:
    key = (month_key or "").strip()
    if not MONTH_KEY_RE.match(key):
        raise HTTPException(
            status_code=422,
            detail="月计划周期格式错误，请使用 YYYY-MM（例如 2026-12）",
        )
    year_str, month_str = key.split("-")
    year, month = int(year_str), int(month_str)
    last_day = calendar.monthrange(year, month)[1]
    return PeriodWindow(
        period_type="month",
        period_key=key,
        start_date=date(year, month, 1),
        end_date=date(year, month, last_day),
        label=f"{year}年{month}月",
        week_number=None,
    )


def validate_week_key(week_key: str) -> PeriodWindow:
    key = (week_key or "").strip()
    if not WEEK_KEY_RE.match(key):
        raise HTTPException(
            status_code=422,
            detail="周计划周期格式错误，请使用 ISO 周格式 YYYY-Www（例如 2026-W50）",
        )
    year_str, week_str = key.split("-W")
    year, week = int(year_str), int(week_str)
    try:
        start = date.fromisocalendar(year, week, 1)
        end = date.fromisocalendar(year, week, 7)
    except ValueError:
        raise HTTPException(
            status_code=422,
            detail=f"无效的 ISO 周：{key}",
        )
    return PeriodWindow(
        period_type="week",
        period_key=key,
        start_date=start,
        end_date=end,
        label=f"{year}年第{week}周 ({start.strftime('%m/%d')}-{end.strftime('%m/%d')})",
        week_number=week,
    )


def validate_period(period_type: str, period_key: str) -> PeriodWindow:
    ptype = (period_type or "").strip().lower()
    if ptype == "month":
        return validate_month_key(period_key)
    if ptype == "week":
        return validate_week_key(period_key)
    raise HTTPException(
        status_code=422,
        detail="period_type 仅支持 'month' 或 'week'",
    )


def month_key_for_date(target: date) -> str:
    return f"{target.year:04d}-{target.month:02d}"


def week_key_for_date(target: date) -> str:
    iso = target.isocalendar()
    return f"{iso.year:04d}-W{iso.week:02d}"


def previous_month_key(month_key: str) -> str:
    win = validate_month_key(month_key)
    prev_last = win.start_date - timedelta(days=1)
    return month_key_for_date(prev_last)


def previous_week_key(week_key: str) -> str:
    win = validate_week_key(week_key)
    return week_key_for_date(win.start_date - timedelta(days=7))


def primary_month_key_for_week(week_key: str) -> str:
    """Return the ISO-8601 owning month (Thursday's month) for an ISO week."""
    win = validate_week_key(week_key)
    thursday = win.start_date + timedelta(days=3)
    return month_key_for_date(thursday)


def recent_month_keys(month_key: str, count: int = 6) -> list[str]:
    """Return `count` consecutive month keys ending at `month_key`, newest first."""
    win = validate_month_key(month_key)
    year, month = win.start_date.year, win.start_date.month
    keys: list[str] = []
    for _ in range(max(1, count)):
        keys.append(f"{year:04d}-{month:02d}")
        month -= 1
        if month == 0:
            month = 12
            year -= 1
    return keys


def weeks_overlapping_month(month_key: str) -> list[PeriodWindow]:
    """Return all ISO weeks whose [Mon, Sun] overlaps the calendar month, ordered chronologically."""
    win = validate_month_key(month_key)
    monday = win.start_date - timedelta(days=win.start_date.weekday())
    weeks: list[PeriodWindow] = []
    while monday <= win.end_date:
        key = week_key_for_date(monday)
        weeks.append(validate_week_key(key))
        monday += timedelta(days=7)
    return weeks


def parse_checklist_stats(content: str | None) -> tuple[int, int]:
    total = 0
    done = 0
    for line in (content or "").splitlines():
        match = _CHECKLIST_RE.match(line)
        if not match:
            continue
        total += 1
        if match.group(1).lower() == "x":
            done += 1
    return total, done


def extract_unfinished_checklist_items(content: str | None, *, limit: int = 12) -> list[str]:
    items: list[str] = []
    seen: set[str] = set()
    for line in (content or "").splitlines():
        match = _CHECKLIST_RE.match(line)
        if not match or match.group(1).lower() == "x":
            continue
        cleaned = _HTML_COMMENT_RE.sub("", match.group(2) or "").strip()
        if not cleaned:
            continue
        norm = cleaned.lower()
        if norm in seen:
            continue
        seen.add(norm)
        items.append(cleaned)
        if len(items) >= limit:
            break
    return items


def build_plan_preview(content: str | None, *, max_chars: int = 120) -> str:
    text = (content or "").strip()
    if not text:
        return ""
    body_lines: list[str] = []
    heading_fallback: str = ""
    for raw in text.splitlines():
        line = _HTML_COMMENT_RE.sub("", raw).strip()
        if not line:
            continue
        if line.startswith("#"):
            title = line.lstrip("#").strip()
            if title and not heading_fallback:
                heading_fallback = title
            continue
        if line.startswith(">"):
            quote = line.lstrip(">").strip()
            if quote:
                body_lines.append(quote)
            continue
        match = _CHECKLIST_RE.match(line)
        if match:
            item_text = match.group(2).strip()
            if item_text:
                body_lines.append(item_text)
            continue
        cleaned = re.sub(r"^[-*•]\s+", "", line).strip()
        if cleaned:
            body_lines.append(cleaned)
        if len(" / ".join(body_lines)) >= max_chars:
            break
    joined = " · ".join(body_lines) if body_lines else heading_fallback
    joined = " ".join(joined.split())
    if len(joined) > max_chars:
        return joined[: max_chars - 1].rstrip() + "…"
    return joined


def serialize_period_plan(window: PeriodWindow, row: PeriodPlan | None) -> dict[str, Any]:
    return {
        "period_type": window.period_type,
        "period_key": window.period_key,
        "label": window.label,
        "start_date": window.start_date.isoformat(),
        "end_date": window.end_date.isoformat(),
        "content": (row.content or "") if row else "",
        "version": int(row.version) if row else 0,
        "updated_at": to_utc_iso(row.updated_at) if row and row.updated_at else None,
    }


def serialize_period_summary(
    window: PeriodWindow,
    row: PeriodPlan | None,
    *,
    is_current_week: bool | None = None,
) -> dict[str, Any]:
    content = (row.content or "") if row else ""
    total, done = parse_checklist_stats(content)
    payload: dict[str, Any] = {
        "period_type": window.period_type,
        "period_key": window.period_key,
        "label": window.label,
        "start_date": window.start_date.isoformat(),
        "end_date": window.end_date.isoformat(),
        "content": content,
        "preview": build_plan_preview(content),
        "checklist_total": total,
        "checklist_done": done,
        "version": int(row.version) if row else 0,
        "updated_at": to_utc_iso(row.updated_at) if row and row.updated_at else None,
    }
    if window.period_type == "week":
        payload["week_number"] = int(window.week_number or 0)
        payload["is_current_week"] = bool(is_current_week)
    return payload


async def get_period_plan(
    db: AsyncSession,
    user_id: int,
    period_type: str,
    period_key: str,
) -> dict[str, Any]:
    window = validate_period(period_type, period_key)
    row = await db.scalar(
        select(PeriodPlan).where(
            PeriodPlan.user_id == user_id,
            PeriodPlan.period_type == window.period_type,
            PeriodPlan.period_key == window.period_key,
        )
    )
    return serialize_period_plan(window, row)


async def save_period_plan(
    db: AsyncSession,
    user: User,
    period_type: str,
    period_key: str,
    content: str,
    expected_version: int | None,
    *,
    source: str = "manual",
) -> dict[str, Any]:
    """Save a month/week period plan with optimistic locking and revision history.

    Participates in the caller's transaction (flushes only; caller owns commit).
    """
    window = validate_period(period_type, period_key)
    await lock_user_mutation(db, user.id)
    row = await db.scalar(
        select(PeriodPlan).where(
            PeriodPlan.user_id == user.id,
            PeriodPlan.period_type == window.period_type,
            PeriodPlan.period_key == window.period_key,
        )
    )
    current_version = int(row.version) if row else 0
    if expected_version is None or expected_version != current_version:
        raise HTTPException(
            status_code=409,
            detail={
                "message": "计划已变化，请保留草稿并重新读取后合并",
                "version": current_version,
                "current": serialize_period_plan(window, row),
            },
        )

    clean_source = (source or "manual").strip()[:32] or "manual"
    now = utc_now_db()

    if row is not None:
        if (row.content or "") == content:
            return serialize_period_plan(window, row)
        old_rev = await db.scalar(
            select(PeriodPlanRevision.id).where(
                PeriodPlanRevision.plan_id == row.id,
                PeriodPlanRevision.version == row.version,
            )
        )
        if old_rev is None:
            db.add(
                PeriodPlanRevision(
                    plan_id=row.id,
                    user_id=user.id,
                    period_type=window.period_type,
                    period_key=window.period_key,
                    version=row.version,
                    content=row.content or "",
                    source="manual",
                )
            )
        row.content = content
        row.updated_at = now
        await db.flush()
    else:
        row = PeriodPlan(
            user_id=user.id,
            period_type=window.period_type,
            period_key=window.period_key,
            content=content,
            created_at=now,
            updated_at=now,
        )
        db.add(row)
        await db.flush()

    db.add(
        PeriodPlanRevision(
            plan_id=row.id,
            user_id=user.id,
            period_type=window.period_type,
            period_key=window.period_key,
            version=row.version,
            content=row.content or "",
            source=clean_source,
        )
    )
    await db.flush()
    return serialize_period_plan(window, row)


async def get_period_overview(
    db: AsyncSession,
    user_id: int,
    month_key: str,
) -> dict[str, Any]:
    """Aggregate monthly plan, recent 6 months, overlapping ISO weeks, and daily plans for the month."""
    month_window = validate_month_key(month_key)
    today = await user_today(db, user_id)
    current_week_key = week_key_for_date(today)

    # 1. Recent 6 months (including current month)
    recent_keys = recent_month_keys(month_window.period_key, count=6)
    month_rows = (
        await db.scalars(
            select(PeriodPlan).where(
                PeriodPlan.user_id == user_id,
                PeriodPlan.period_type == "month",
                PeriodPlan.period_key.in_(recent_keys),
            )
        )
    ).all()
    month_map = {row.period_key: row for row in month_rows}
    current_month_summary = serialize_period_summary(
        month_window,
        month_map.get(month_window.period_key),
    )

    recent_months: list[dict[str, Any]] = []
    for key in recent_keys:
        row = month_map.get(key)
        if key == month_window.period_key:
            recent_months.append(current_month_summary)
        elif row is not None and (row.content or "").strip():
            recent_months.append(serialize_period_summary(validate_month_key(key), row))

    # 2. All ISO weeks overlapping this month (chronological)
    week_windows = weeks_overlapping_month(month_window.period_key)
    week_keys = [w.period_key for w in week_windows]
    week_rows = (
        await db.scalars(
            select(PeriodPlan).where(
                PeriodPlan.user_id == user_id,
                PeriodPlan.period_type == "week",
                PeriodPlan.period_key.in_(week_keys),
            )
        )
    ).all()
    week_map = {row.period_key: row for row in week_rows}
    weeks = [
        serialize_period_summary(
            w,
            week_map.get(w.period_key),
            is_current_week=(w.period_key == current_week_key),
        )
        for w in week_windows
    ]

    # 3. Daily plans within this month (reusing existing DailyPlan + render_plan logic)
    day_rows = (
        await db.scalars(
            select(DailyPlan)
            .where(
                DailyPlan.user_id == user_id,
                DailyPlan.date >= month_window.start_date.isoformat(),
                DailyPlan.date <= month_window.end_date.isoformat(),
            )
            .order_by(DailyPlan.date.asc())
        )
    ).all()
    days: list[dict[str, Any]] = []
    for row in day_rows:
        rendered = await render_plan(db, row)
        total, done = parse_checklist_stats(rendered)
        days.append(
            {
                "date": row.date,
                "content": rendered,
                "version": int(row.version),
                "preview": build_plan_preview(rendered),
                "checklist_total": total,
                "checklist_done": done,
                "updated_at": to_utc_iso(row.updated_at) if row.updated_at else None,
            }
        )

    return {
        "month": month_window.period_key,
        "month_plan": current_month_summary,
        "recent_months": recent_months,
        "weeks": weeks,
        "days": days,
    }
