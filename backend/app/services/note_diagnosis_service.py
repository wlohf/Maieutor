"""夜间后台个人笔记复盘诊断 → 次日苏格拉底反例引导服务。

核心设计纪律：
1. 严格双源对照（零幻觉）：只将个人笔记与用户资料库里的权威学习资料（doc_role != 'notes'）
   进行对照；找不到相关权威资料原文依据时静默跳过，绝不凭空编造问题。
2. 按内容哈希幂等（零重复扫描）：以 (user_id, note_id, sha256(title+content)) 作为唯一键，
   未修改的笔记绝不重复扫描；如果用户后续修改了笔记，旧哈希的探针会自动失效退出。
3. 温和苏格拉底反例式提问（绝不说教纠错）：严禁出现“你写错了”“理解不对”等生硬指责，
   必须转化为具象反例或情景小实验，引导学习者在次日开场自己悟出边界与偏差。
4. 夜间静默调度：按用户本地时区在夜间静默窗口（22:00 - 06:00）后台扫描近 48h 新增/编辑笔记，
   同时提供按需触发接口便于即时验证。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from datetime import datetime, timedelta
from typing import Any, Optional
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.ai.base import close_provider_safely
from app.ai.factory import AIProviderFactory
from app.config import settings
from app.models.agent import AgentJob
from app.models.coach import CoachPreference
from app.models.goal import Goal
from app.models.material import Chapter, Material
from app.models.note import Note, NoteLink
from app.models.note_diagnosis import NoteDiagnosisRecord
from app.models.user import User
from app.services.agent_budget_service import get_agent_kernel_daily_budget
from app.services.coach_intervention_service import intervention_blocks, note_intents
from app.services.coach_redline_service import guard_generated_copy
from app.services.coach_time_service import is_quiet_time, local_day_utc_bounds
from app.services.doc_role_service import is_authoritative_study_material
from app.utils.prompt_safety import wrap_untrusted_context
from app.utils.mutation_lock import lock_user_mutation
from app.utils.utc import to_db_utc, to_utc, to_utc_iso, utc_now_db

logger = logging.getLogger(__name__)

MIN_NOTE_CHARS = 45
VALID_ISSUE_TYPES = frozenset({"deviation", "missing_boundary", "confusion", "none"})
NIGHTLY_START_HOUR = 22
NIGHTLY_END_HOUR = 6
SCHEDULER_POLL_SECONDS = 1800  # Check every 30 minutes
DIAGNOSIS_TIMEOUT_SECONDS = 20

_CJK_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]{2,6}")
_ASCII_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_\-]{1,24}")
_BLUNT_CRITICISM_RE = re.compile(
    r"(你写错了|你记错了|你理解错了|你弄错了|你的笔记有错|笔记里的错误|明显错误|完全错误|不对的地方|写得不对|有误区)"
)


def compute_note_hash(title: Optional[str], content: Optional[str]) -> str:
    normalized = f"{(title or '').strip()}\n---\n{(content or '').strip()}"
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _extract_search_tokens(text: str, *, limit: int = 24) -> list[str]:
    clean = (text or "").strip()
    if not clean:
        return []
    tokens: list[str] = []
    seen: set[str] = set()
    for match in _ASCII_TOKEN_RE.findall(clean):
        key = match.lower()
        if len(key) < 2 or key in seen:
            continue
        seen.add(key)
        tokens.append(match)
    for chunk in _CJK_TOKEN_RE.findall(clean):
        for size in (4, 3, 2):
            if len(chunk) >= size:
                sub = chunk[:size]
                if sub not in seen:
                    seen.add(sub)
                    tokens.append(sub)
                    if len(tokens) >= limit:
                        return tokens
        if len(tokens) >= limit:
            break
    return tokens[:limit]


def _extract_relevant_excerpt(text: str, tokens: list[str], *, max_chars: int = 1800) -> str:
    raw = (text or "").strip()
    if not raw:
        return ""
    if len(raw) <= max_chars:
        return raw
    lowered = raw.lower()
    best_pos = 0
    best_hits = 0
    step = 400
    for start in range(0, max(1, len(raw) - max_chars + 1), step):
        window = lowered[start : start + max_chars]
        hits = sum(1 for tok in tokens if tok.lower() in window)
        if hits > best_hits:
            best_hits = hits
            best_pos = start
    snippet = raw[best_pos : best_pos + max_chars].strip()
    return snippet


def _score_material_overlap(text: str, tokens: list[str]) -> int:
    if not text or not tokens:
        return 0
    lowered = text.lower()
    return sum(1 for tok in tokens if tok.lower() in lowered)


async def find_authoritative_material_evidence(
    db: AsyncSession,
    user_id: int,
    note: Note,
) -> Optional[dict[str, Any]]:
    """严格仅从权威学习资料（doc_role != 'notes'）中为该笔记寻找可对照的原文证据。"""
    note_text = f"{note.title or ''}\n{note.content or ''}"
    tokens = _extract_search_tokens(note_text, limit=24)

    candidate_ids: list[int] = []
    if note.material_id is not None:
        candidate_ids.append(int(note.material_id))
    for link in (note.__dict__.get("links") or []):
        if link.link_type == "material" and int(link.link_id) not in candidate_ids:
            candidate_ids.append(int(link.link_id))

    # 1. Direct linked authoritative materials first
    if candidate_ids:
        linked_rows = list(
            (
                await db.scalars(
                    select(Material).where(
                        Material.user_id == user_id,
                        Material.id.in_(candidate_ids),
                    )
                )
            ).all()
        )
        for mat in linked_rows:
            if not is_authoritative_study_material(getattr(mat, "doc_role", None)):
                continue
            body = await _load_material_body(db, mat)
            if len(body) >= 40:
                return {
                    "material_id": int(mat.id),
                    "material_title": str(mat.title or ""),
                    "excerpt": _extract_relevant_excerpt(body, tokens, max_chars=2200),
                }

    # 2. Search across user's authoritative materials (prioritizing same folder_path)
    all_materials = list(
        (
            await db.scalars(
                select(Material)
                .where(Material.user_id == user_id)
                .order_by(Material.updated_at.desc(), Material.id.desc())
                .limit(40)
            )
        ).all()
    )
    folder_prefix = (getattr(note, "folder_path", None) or "").strip().lower()
    best_mat: Optional[Material] = None
    best_body = ""
    best_score = 0

    for mat in all_materials:
        if not is_authoritative_study_material(getattr(mat, "doc_role", None)):
            continue
        body = await _load_material_body(db, mat)
        if len(body) < 40:
            continue
        score = _score_material_overlap(f"{mat.title or ''}\n{body[:8000]}", tokens)
        if folder_prefix and (mat.title or "").lower().startswith(folder_prefix):
            score += 2
        if score > best_score:
            best_score = score
            best_mat = mat
            best_body = body

    if best_mat is None or best_score < 2:
        return None

    return {
        "material_id": int(best_mat.id),
        "material_title": str(best_mat.title or ""),
        "excerpt": _extract_relevant_excerpt(best_body, tokens, max_chars=2200),
    }


async def _load_material_body(db: AsyncSession, mat: Material) -> str:
    content = (mat.content or "").strip()
    if len(content) >= 120:
        return content
    chapters = list(
        (
            await db.scalars(
                select(Chapter)
                .where(Chapter.material_id == mat.id)
                .order_by(Chapter.order_index.asc(), Chapter.id.asc())
                .limit(12)
            )
        ).all()
    )
    parts = [content] if content else []
    for ch in chapters:
        ch_text = (ch.content or "").strip()
        if ch_text:
            parts.append(f"## {ch.title}\n{ch_text[:1500]}")
    return "\n\n".join(parts).strip()


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    raw = (raw_text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
    start = raw.find("{")
    end = raw.rfind("}")
    if start >= 0 and end > start:
        raw = raw[start : end + 1]
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("诊断结果不是 JSON 对象")
    return parsed


def sanitize_socratic_probe(probe_text: str) -> Optional[str]:
    """确保次日引导提问温和、反例/情景化，不含生硬指责或红线措辞。"""
    clean = re.sub(r"\s+", " ", (probe_text or "")).strip()[:160]
    if len(clean) < 12:
        return None
    if _BLUNT_CRITICISM_RE.search(clean):
        return None
    guarded, blocked = guard_generated_copy(clean, "")
    if blocked or not guarded:
        return None
    return guarded


async def _create_diagnosis_provider(db: AsyncSession, user_id: int):
    try:
        return await AIProviderFactory.create_provider(db=db, user_id=user_id, scenario="coach")
    except Exception as exc:
        logger.info("Note diagnosis provider unavailable user=%s reason=%s", user_id, type(exc).__name__)
        return None


async def _diagnosis_zone(db, user_id):
    pref = await db.get(CoachPreference, user_id)
    if pref and not (pref.enabled and pref.sleep_consolidation_enabled and pref.ai_judgement_enabled):
        return None
    if not await db.scalar(select(User.is_active).where(User.id == user_id)):
        return None
    return (pref.time_zone if pref else None) or "Asia/Shanghai"


async def _claim_diagnosis(db, user_id, note_id, digest, estimate):
    """Use the existing study prep ledger: one bounded attempt per revision and local day."""
    await lock_user_mutation(db, user_id)
    now = utc_now_db()
    zone = await _diagnosis_zone(db, user_id)
    if not zone:
        return None
    day, _, _ = local_day_utc_bounds(now, time_zone=zone)
    key = f"note-probe:{note_id}:{digest}:{day}"
    prior = await db.scalar(select(AgentJob).where(AgentJob.user_id == user_id, AgentJob.run_key == key))
    if prior:
        if prior.status == "running" and prior.lease_expires_at and prior.lease_expires_at <= now:
            prior.status, prior.finished_at, prior.lease_expires_at = "failed", now, None
            prior.result = {**prior.result, "error": "lease_expired"}
        return None
    from app.services.study_brief_prep_service import DAILY_PREP_MODEL_CAP
    utc_day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    used = await db.scalar(select(func.count()).select_from(AgentJob).where(
        AgentJob.user_id == user_id, AgentJob.agent == "study_brief_gen", AgentJob.started_at >= utc_day,
        func.coalesce(AgentJob.result["usage"]["run_model_calls"].as_integer(), 1) > 0,
        AgentJob.started_at < utc_day + timedelta(days=1)))
    if used >= DAILY_PREP_MODEL_CAP:
        logger.info("Note diagnosis skipped: prep_cap user=%s", user_id)
        return None
    budget = await get_agent_kernel_daily_budget(db, user_id, now=now,
        model_call_limit=settings.AGENT_KERNEL_DAILY_MODEL_CALLS_PER_USER,
        estimated_token_limit=settings.AGENT_KERNEL_DAILY_ESTIMATED_TOKENS_PER_USER)
    if budget["remaining_model_calls"] < 1 or budget["remaining_estimated_tokens"] < estimate:
        logger.info("Note diagnosis skipped: daily_budget user=%s", user_id)
        return None
    job = AgentJob(id=uuid4().hex, user_id=user_id, agent="study_brief_gen", task="note_probe",
        scenario="note_diagnosis_v1", run_key=key, status="running", started_at=now,
        lease_expires_at=now + timedelta(seconds=90), payload={"day": str(day)},
        result={"usage": {"run_model_calls": 1, "run_estimated_total_tokens": estimate}})
    db.add(job)
    return job.id


async def diagnose_note(
    db: AsyncSession,
    user_id: int,
    note: Note,
    *,
    force: bool = False,
    allow_llm: bool = True,
) -> Optional[NoteDiagnosisRecord]:
    """对照权威资料静默诊断单条笔记；无实质偏差时静默记录 no_issue。"""
    content = (note.content or "").strip()
    if note.user_id != user_id or len(content) < MIN_NOTE_CHARS or note.source_sync_state in {"missing", "conflict"}:
        return None

    content_hash = compute_note_hash(note.title, content)
    sessions = async_sessionmaker(db.bind, expire_on_commit=False)
    identity = select(NoteDiagnosisRecord).where(NoteDiagnosisRecord.user_id == user_id,
        NoteDiagnosisRecord.note_id == int(note.id), NoteDiagnosisRecord.note_content_hash == content_hash)
    async with sessions() as reader:
        existing = await reader.scalar(identity)
        if existing is not None and (not force or existing.status != "no_issue"):
            return existing
        if not allow_llm or not await _diagnosis_zone(reader, user_id):
            return existing
        live = await reader.scalar(select(Note).options(selectinload(Note.links)).where(
            Note.user_id == user_id, Note.id == note.id))
        if not live or compute_note_hash(live.title, live.content) != content_hash:
            return existing
        evidence = await find_authoritative_material_evidence(reader, user_id, live)
        if evidence is None:
            return existing
        provider = await _create_diagnosis_provider(reader, user_id)
    if provider is None:
        logger.info("Note diagnosis skipped: no_provider user=%s", user_id)
        return existing

    job_id = error = None
    actual_tokens, cost = 0, 0.0
    try:
        note_block = wrap_untrusted_context(
            "用户个人笔记（学习者输出）",
            f"标题：{note.title or '未命名笔记'}\n\n{content[:2200]}",
            source=f"note:{note.id}",
        )
        material_block = wrap_untrusted_context(
            "权威学习资料原文（真值基准）",
            f"资料：《{evidence['material_title']}》\n\n{evidence['excerpt']}",
            source=f"material:{evidence['material_id']}",
        )
        system_prompt = (
            "你是温和严谨的苏格拉底式学习教练，正在夜间静默复盘学习者刚写的个人笔记。\n"
            "你的任务是：严格以【权威学习资料原文】为真值基准，对照【用户个人笔记】检查是否存在明确且有原文依据的：\n"
            "  - deviation（机制/事实偏差）\n"
            "  - missing_boundary（遗漏关键前提条件或适用边界）\n"
            "  - confusion（把两个易混概念混为一谈）\n\n"
            "严格规则：\n"
            "1. 宁缺毋滥（零幻觉）：如果笔记整体准确，或差异只是表述简略/风格不同，必须输出 has_issue=false。\n"
            "2. 禁止直接说“你写错了”“不对”“有误区”等指责语！\n"
            "3. 如果确实存在有资料原文支撑的偏差或边界遗漏，请把 socratic_probe 写成一个具象的反例、边界假设或小场景问题（40~110字），"
            "让学习者明天一看到就能自己思考并悟出问题所在。\n"
            "4. 必须严格输出 JSON 对象，不要附加任何解释或 Markdown。\n"
            '输出格式：{"has_issue": true/false, "issue_type": "deviation|missing_boundary|confusion|none", '
            '"note_excerpt": "笔记中的关键原句（<=140字）", "material_evidence": "权威资料中对应的关键原文（<=180字）", '
            '"socratic_probe": "反例/情景式引导提问", "internal_gap_summary": "一句话内部缺口说明"}'
        )
        from app.services.context_builder import estimate_tokens
        estimate = estimate_tokens(system_prompt + note_block + material_block) + 900
        async with sessions.begin() as claim:
            job_id = await _claim_diagnosis(claim, user_id, note.id, content_hash, estimate)
        if not job_id:
            return existing
        provider.max_output_tokens = min(int(getattr(provider, "max_output_tokens", 800) or 800), 800)
        raw = await asyncio.wait_for(provider.chat(
            messages=[{"role": "user", "content": f"{note_block}\n\n{material_block}"}],
            system_prompt=system_prompt,
            temperature=0.15,
        ), timeout=DIAGNOSIS_TIMEOUT_SECONDS)
        parsed = _extract_json_object(raw)
        if not isinstance(parsed.get("has_issue"), bool):
            raise ValueError("invalid_diagnosis")
    except Exception as exc:
        error = type(exc).__name__
        logger.warning("Note diagnosis failed note=%s reason=%s", note.id, error)
        if not job_id:
            return existing
    finally:
        if job_id:
            try:
                usage = provider.get_last_usage()
                if isinstance(usage, dict):
                    actual_tokens = max(0, int(usage.get("total_tokens") or 0))
                    cost = max(0.0, float(usage.get("configured_cost_usd") or 0))
            except Exception:
                pass
        await close_provider_safely(provider)

    async with sessions.begin() as writer:
        await lock_user_mutation(writer, user_id)
        job = await writer.get(AgentJob, job_id)
        if job is None or job.status != "running":
            return existing
        now = utc_now_db()
        zone = await _diagnosis_zone(writer, user_id)
        if (not zone or now >= job.lease_expires_at or
                str(local_day_utc_bounds(now, time_zone=zone)[0]) != job.payload["day"]):
            error = error or "stale_or_revoked"
        job.finished_at, job.lease_expires_at = now, None
        latest = await writer.scalar(select(Note).options(selectinload(Note.links)).where(
            Note.user_id == user_id, Note.id == note.id))
        if not error and (not latest or latest.source_sync_state in {"missing", "conflict"}
                or compute_note_hash(latest.title, latest.content) != content_hash
                or await find_authoritative_material_evidence(writer, user_id, latest) != evidence):
            error = "source_changed"
        job.status = "failed" if error else "completed"
        job.result = {"usage": {"run_model_calls": 1, "run_estimated_total_tokens": max(estimate, actual_tokens),
            "run_actual_usage_calls": int(actual_tokens > 0), "run_actual_total_tokens": actual_tokens,
            "run_configured_cost_usd": cost}, "error": error}
        if error:
            return existing
        current = await writer.scalar(identity)
        if current and (not force or current.status != "no_issue"):
            return current
        record = current or NoteDiagnosisRecord(user_id=user_id, note_id=note.id,
                                                 note_content_hash=content_hash, created_at=now)
        _apply_diagnosis(record, latest, evidence, parsed)
        writer.add(record)
        await writer.flush()
        return record


def _apply_diagnosis(record, note, evidence, parsed):
    has_issue = parsed["has_issue"]
    issue_type = str(parsed.get("issue_type") or "none").strip().lower()
    if issue_type not in VALID_ISSUE_TYPES:
        issue_type = "none"

    probe = sanitize_socratic_probe(str(parsed.get("socratic_probe") or "")) if has_issue else None
    note_excerpt = str(parsed.get("note_excerpt") or "").strip()[:280] or None
    mat_evidence = str(parsed.get("material_evidence") or "").strip()[:360] or None
    if mat_evidence and mat_evidence not in evidence["excerpt"]:
        mat_evidence = mat_evidence.rstrip("。.!！")
    gap_summary = str(parsed.get("internal_gap_summary") or "").strip()[:300] or None

    # Require both grounded material evidence and a clean Socratic probe to surface
    if not (has_issue and issue_type != "none" and probe and mat_evidence and mat_evidence in evidence["excerpt"]):
        status = "no_issue"
        issue_type = "none"
        probe = None
        mat_evidence = None
    else:
        status = "probe_ready"

    record.note_title = (note.title or "未命名笔记")[:200]
    record.status = status
    record.issue_type = issue_type
    record.note_excerpt = note_excerpt if note_excerpt and note_excerpt in note.content else None
    record.material_id = evidence["material_id"]
    record.material_title = evidence["material_title"][:255]
    record.material_evidence = mat_evidence
    record.socratic_probe = probe
    record.internal_gap_summary = gap_summary


async def diagnose_recent_notes_for_user(
    db: AsyncSession,
    user_id: int,
    *,
    lookback_hours: int = 48,
    limit: int = 5,
    allow_llm: bool = True,
) -> dict[str, Any]:
    """扫描用户近期新建/修改的个人笔记并生成次日苏格拉底探针（幂等去重）。"""
    since = utc_now_db() - timedelta(hours=max(1, lookback_hours))
    sessions = async_sessionmaker(db.bind, expire_on_commit=False)
    async with sessions() as reader:
        if not await _diagnosis_zone(reader, user_id):
            return {"scanned": 0, "probes_created": 0, "probes": []}
        notes = list(await reader.scalars(select(Note).where(Note.user_id == user_id,
            or_(Note.updated_at >= since, Note.created_at >= since),
            or_(Note.source_sync_state.is_(None), Note.source_sync_state == "active"))
            .order_by(Note.updated_at.desc(), Note.id.desc()).limit(max(1, limit))))
        prior = {(row.note_id, row.note_content_hash): row for row in await reader.scalars(
            select(NoteDiagnosisRecord).where(NoteDiagnosisRecord.user_id == user_id,
                NoteDiagnosisRecord.note_id.in_([n.id for n in notes])))}
    scanned = 0
    probes_created = 0
    ready_records: list[NoteDiagnosisRecord] = []

    for note in notes:
        content = (note.content or "").strip()
        if len(content) < MIN_NOTE_CHARS:
            continue
        content_hash = compute_note_hash(note.title, content)
        already = prior.get((note.id, content_hash))
        if already is not None:
            if already.status == "probe_ready" and already.socratic_probe:
                ready_records.append(already)
            continue

        scanned += 1
        rec = await diagnose_note(db, user_id, note, force=False, allow_llm=allow_llm)
        if rec is not None and rec.status == "probe_ready" and rec.socratic_probe:
            probes_created += 1
            ready_records.append(rec)

    return {
        "scanned": scanned,
        "probes_created": probes_created,
        "probes": [serialize_diagnosis_probe(r) for r in ready_records],
    }


async def list_active_note_probes(
    db: AsyncSession,
    user_id: int,
    *,
    limit: int = 3,
    max_age_days: int = 7,
    now: datetime | None = None,
    primary: dict | None = None,
) -> list[NoteDiagnosisRecord]:
    """Read-only prep candidates, never a second intervention or evidence of failure."""
    moment = to_db_utc(now) if now else utc_now_db()
    primary = primary or {}
    if limit <= 0 or primary.get("priority_tier") == "P1" or primary.get("kind") == "review_due":
        return []
    pref = await db.get(CoachPreference, user_id)
    zone = (pref.time_zone if pref else None) or "UTC"
    if pref and (not pref.enabled or not pref.sleep_consolidation_enabled or not pref.ai_judgement_enabled
                 or is_quiet_time(moment, time_zone=zone, start=pref.quiet_hours_start, end=pref.quiet_hours_end)):
        return []
    stmt = _valid_probe_query(user_id, moment, max_age_days).where(NoteDiagnosisRecord.status == "probe_ready")
    if primary.get("material_id"):
        stmt = stmt.where(NoteDiagnosisRecord.material_id == primary["material_id"])
    if primary.get("chapter_id"):
        stmt = stmt.where(or_(Note.chapter_id == primary["chapter_id"], Note.id.in_(select(NoteLink.note_id).where(
            NoteLink.link_type == "chapter", NoteLink.link_id == primary["chapter_id"]))))
    if primary.get("goal_id"):
        goal = await db.scalar(select(Goal).where(Goal.user_id == user_id, Goal.id == primary["goal_id"],
                                                  Goal.status == "active"))
        if goal is None:
            return []
        linked = select(NoteLink.note_id).where(NoteLink.link_type == "goal", NoteLink.link_id == goal.id)
        unbound = ~select(NoteLink.id).where(NoteLink.note_id == Note.id, NoteLink.link_type == "goal").exists()
        stmt = stmt.where(or_(Note.id.in_(linked), unbound & (Note.material_id == goal.material_id)
                             & (NoteDiagnosisRecord.material_id == goal.material_id)))
    if primary.get("conversation_id") and not primary.get("material_id") and not primary.get("goal_id"):
        stmt = stmt.where(Note.id.in_(select(NoteLink.note_id).where(
            NoteLink.link_type == "conversation", NoteLink.link_id == primary["conversation_id"])))
    rows = (await db.execute(stmt.order_by(NoteDiagnosisRecord.created_at.desc(), NoteDiagnosisRecord.id.desc()))).all()
    if not rows:
        return []
    blocked = await intervention_blocks(db, user_id, moment, time_zone=zone, primary=primary)
    if "note_diag" in blocked:
        return []
    identities = await note_intents(db, user_id, {row.note_id for row, *_ in rows})
    active: list[NoteDiagnosisRecord] = []
    seen = set(blocked)
    for row, title, content, doc_role in rows:
        keys = identities[row.note_id]
        if not keys.isdisjoint(seen) or not _valid_probe(row, title, content, doc_role):
            continue
        seen.update(keys)
        active.append(row)
        if len(active) >= limit:
            break
    return active


def _valid_probe_query(user_id: int, moment: datetime, max_age_days: int = 7):
    return (select(NoteDiagnosisRecord, Note.title, Note.content, Material.doc_role)
            .join(Note, Note.id == NoteDiagnosisRecord.note_id)
            .join(Material, Material.id == NoteDiagnosisRecord.material_id)
            .where(NoteDiagnosisRecord.user_id == user_id, Note.user_id == user_id, Material.user_id == user_id,
                   or_(Note.source_sync_state.is_(None), Note.source_sync_state == "active"),
                   or_(Material.updated_at.is_(None), Material.updated_at <= NoteDiagnosisRecord.created_at),
                   NoteDiagnosisRecord.socratic_probe.is_not(None), NoteDiagnosisRecord.material_evidence.is_not(None),
                   NoteDiagnosisRecord.created_at.between(moment - timedelta(days=max_age_days), moment)))


def _valid_probe(row, title, content, doc_role) -> bool:
    return bool(is_authoritative_study_material(doc_role) and row.material_evidence.strip()
                and compute_note_hash(title, content) == row.note_content_hash
                and sanitize_socratic_probe(row.socratic_probe))


async def _locked_probe(db, user_id, probe_id, now):
    await lock_user_mutation(db, user_id)
    result = (await db.execute(_valid_probe_query(user_id, now).where(NoteDiagnosisRecord.id == probe_id)
                               .execution_options(populate_existing=True))).one_or_none()
    return result[0] if result and _valid_probe(*result) else None


async def update_note_probe_status(
    db: AsyncSession,
    user_id: int,
    probe_id: int,
    new_status: str,
) -> Optional[NoteDiagnosisRecord]:
    """Navigation is never an answer, including the legacy /resolve request."""
    if new_status not in {"surfaced", "dismissed"}:
        raise ValueError("invalid_note_probe_transition")
    now = utc_now_db()
    row = await _locked_probe(db, user_id, probe_id, now)
    if row is None or row.status not in {"probe_ready", "surfaced", new_status}:
        return None
    if new_status == "surfaced" and not await _diagnosis_zone(db, user_id):
        return None
    row.status = new_status
    row.surfaced_at = row.surfaced_at or now
    await db.flush()
    return row


async def answer_note_probe(db: AsyncSession, user_id: int, *, hook_id: str, conversation_id: int,
                            turn_id: str, user_answer: str, prompt_question: str | None) -> dict:
    """Verify the persisted, quoted opening turn before consuming a note candidate."""
    from app.models.chat import ChatConversation, ChatMessage
    from app.models.learning_event import LearningEvent
    from app.services.coach_action_attempt_service import record_opening_probe_answer
    from app.services.learning_event_service import CanonicalEventType

    match = re.fullmatch(r"chk:note_diag:([1-9][0-9]{0,17})", hook_id)
    if not match or not user_answer.strip() or not prompt_question:
        raise ValueError("invalid_note_probe_answer")
    now = utc_now_db()
    row = await _locked_probe(db, user_id, int(match[1]), now)
    if (row is None or row.status not in {"probe_ready", "surfaced", "resolved"}
            or prompt_question not in {row.socratic_probe, row.socratic_probe[:140]}):
        raise ValueError("stale_note_probe")
    message = await db.scalar(select(ChatMessage.content).join(ChatConversation).where(
        ChatConversation.user_id == user_id, ChatConversation.is_archived.is_(False),
        ChatConversation.id == conversation_id, ChatMessage.turn_id == turn_id,
        ChatMessage.role == "user", ChatMessage.status == "completed", ChatMessage.created_at >= row.created_at))
    heading, _, response = (message or "").partition("\n\n")
    answer = user_answer.strip()
    prefix = response.strip().removesuffix(answer)
    # The composer can insert quoted excerpts and an optional context label
    # before the user's text. A suffix of an unrelated message isn't a reply.
    bound_answer = not prefix or prefix.endswith("\n\n") or re.search(r"(?:^|\n\n)关于「[^\n]+」：$", prefix)
    if (heading not in {f"> 教练开场问题：{prompt_question}", f"> Coach opening prompt：{prompt_question}"}
            or not response.strip().endswith(answer) or not bound_answer or answer == prompt_question
            or answer.casefold().strip("。.!！") in {"skip", "pass", "later", "跳过", "略过", "先略过", "稍后", "暂不探讨"}
            or not any(line.strip() and not line.lstrip().startswith(">") for line in answer.splitlines())):
        raise ValueError("unverified_note_probe_answer")
    previous = await db.scalar(select(LearningEvent).where(
        LearningEvent.user_id == user_id, LearningEvent.event_type == CanonicalEventType.COACH_PROBE_ANSWERED,
        LearningEvent.event_data["turn_id"].as_string() == turn_id))
    if previous is not None and (previous.event_data.get("hook_id") != hook_id
                                 or previous.event_data.get("conversation_id") != conversation_id):
        raise ValueError("probe_turn_already_used")
    if row.status == "resolved" and previous is None:
        raise ValueError("note_probe_already_answered")
    result = await record_opening_probe_answer(db, user_id, hook_id=hook_id, conversation_id=conversation_id,
                                               turn_id=turn_id, user_answer=user_answer, now=now)
    # The note comparison can be expanded before submission. It is a response,
    # not evidence that the learner answered independently or passed a test.
    if not result["idempotent"]:
        event = await db.get(LearningEvent, result["event_id"])
        event.event_data = {**event.event_data, "hint_exposure": "unknown"}
    result["hint_exposure"] = "unknown"
    row.surfaced_at = row.surfaced_at or now
    row.resolved_at = row.resolved_at or now
    row.status = "resolved"
    await db.flush()
    return result


def serialize_diagnosis_probe(row: NoteDiagnosisRecord) -> dict[str, Any]:
    return {
        "id": int(row.id),
        "note_id": int(row.note_id),
        "note_title": row.note_title,
        "issue_type": row.issue_type,
        "status": row.status,
        "note_excerpt": row.note_excerpt,
        "material_id": row.material_id,
        "material_title": row.material_title,
        "material_evidence": row.material_evidence,
        "socratic_probe": row.socratic_probe,
        "created_at": to_utc_iso(row.created_at) if row.created_at else None,
        "surfaced_at": to_utc_iso(row.surfaced_at) if row.surfaced_at else None,
        "resolved_at": to_utc_iso(row.resolved_at) if row.resolved_at else None,
    }


def _in_nightly_window(now_utc: datetime, tz_name: Optional[str]) -> bool:
    try:
        zone = ZoneInfo((tz_name or "Asia/Shanghai").strip() or "Asia/Shanghai")
    except Exception:
        zone = ZoneInfo("Asia/Shanghai")
    local_hour = to_utc(now_utc).astimezone(zone).hour
    return local_hour >= NIGHTLY_START_HOUR or local_hour < NIGHTLY_END_HOUR


async def run_nightly_note_diagnosis_cycle(
    session_maker,
    *,
    now_utc: Optional[datetime] = None,
    ignore_window: bool = False,
) -> dict[str, int]:
    """扫描所有近期编辑过笔记的用户，在其本地夜间静默窗口执行后台复盘诊断。"""
    moment = now_utc or utc_now_db()
    since = moment - timedelta(hours=48)
    users_checked = 0
    total_scanned = 0
    total_probes = 0

    async with session_maker() as db:
        user_ids = list(
            (
                await db.scalars(
                    select(Note.user_id)
                    .where(or_(Note.updated_at >= since, Note.created_at >= since))
                    .distinct()
                    .limit(50)
                )
            ).all()
        )

    for uid in user_ids:
        try:
            async with session_maker() as db:
                tz_name = await _diagnosis_zone(db, int(uid))
                if not tz_name:
                    continue
                if not ignore_window and not _in_nightly_window(moment, tz_name):
                    continue
                users_checked += 1
                await db.commit()
                res = await diagnose_recent_notes_for_user(db, int(uid), lookback_hours=48, limit=5)
                total_scanned += res["scanned"]
                total_probes += res["probes_created"]
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Nightly note diagnosis failed for user #%s: %s", uid, exc)

    return {
        "users_checked": users_checked,
        "notes_scanned": total_scanned,
        "probes_created": total_probes,
    }


async def run_note_diagnosis_scheduler(session_maker) -> None:
    """应用生命周期内的夜间笔记诊断后台循环。"""
    await asyncio.sleep(30)
    while True:
        try:
            result = await run_nightly_note_diagnosis_cycle(session_maker)
            if result["notes_scanned"] > 0:
                logger.info(
                    "Nightly note diagnosis cycle finished: users=%d scanned=%d probes=%d",
                    result["users_checked"],
                    result["notes_scanned"],
                    result["probes_created"],
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Nightly note diagnosis scheduler loop error: %s", exc)
        await asyncio.sleep(SCHEDULER_POLL_SECONDS)
