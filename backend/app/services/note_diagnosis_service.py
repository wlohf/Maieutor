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
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.ai.base import close_provider_safely
from app.ai.factory import AIProviderFactory
from app.models.coach import CoachPreference
from app.models.material import Chapter, Material
from app.models.note import Note, NoteLink
from app.models.note_diagnosis import NoteDiagnosisRecord
from app.services.coach_redline_service import guard_generated_copy
from app.services.doc_role_service import is_authoritative_study_material
from app.utils.prompt_safety import wrap_untrusted_context
from app.utils.utc import to_utc, to_utc_iso, utc_now_db

logger = logging.getLogger(__name__)

MIN_NOTE_CHARS = 45
VALID_ISSUE_TYPES = frozenset({"deviation", "missing_boundary", "confusion", "none"})
NIGHTLY_START_HOUR = 22
NIGHTLY_END_HOUR = 6
SCHEDULER_POLL_SECONDS = 1800  # Check every 30 minutes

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
    for scenario in ("coach", "chat_main"):
        try:
            provider = await AIProviderFactory.create_provider(
                db=db,
                user_id=user_id,
                scenario=scenario,
            )
            if provider is not None:
                return provider
        except Exception:
            continue
    return None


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
    if len(content) < MIN_NOTE_CHARS:
        return None

    content_hash = compute_note_hash(note.title, content)
    existing = await db.scalar(
        select(NoteDiagnosisRecord).where(
            NoteDiagnosisRecord.user_id == user_id,
            NoteDiagnosisRecord.note_id == int(note.id),
            NoteDiagnosisRecord.note_content_hash == content_hash,
        )
    )
    if existing is not None and not force:
        return existing

    evidence = await find_authoritative_material_evidence(db, user_id, note)
    if evidence is None:
        # Zero-hallucination rule: never diagnose without authoritative material grounding
        return existing

    if not allow_llm:
        return existing

    provider = await _create_diagnosis_provider(db, user_id)
    if provider is None:
        return existing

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
        raw = await provider.chat(
            messages=[{"role": "user", "content": f"{note_block}\n\n{material_block}"}],
            system_prompt=system_prompt,
            temperature=0.15,
        )
        parsed = _extract_json_object(raw)
    except Exception as exc:
        logger.debug("Nightly note diagnosis failed for note #%s: %s", note.id, exc)
        return existing
    finally:
        await close_provider_safely(provider)

    has_issue = bool(parsed.get("has_issue"))
    issue_type = str(parsed.get("issue_type") or "none").strip().lower()
    if issue_type not in VALID_ISSUE_TYPES:
        issue_type = "none"

    probe = sanitize_socratic_probe(str(parsed.get("socratic_probe") or "")) if has_issue else None
    note_excerpt = str(parsed.get("note_excerpt") or "").strip()[:280] or None
    mat_evidence = str(parsed.get("material_evidence") or "").strip()[:360] or None
    gap_summary = str(parsed.get("internal_gap_summary") or "").strip()[:300] or None

    # Require both grounded material evidence and a clean Socratic probe to surface
    if not (has_issue and issue_type != "none" and probe and mat_evidence):
        status = "no_issue"
        issue_type = "none"
        probe = None
    else:
        status = "probe_ready"

    if existing is not None:
        existing.note_title = (note.title or "未命名笔记")[:200]
        existing.status = status
        existing.issue_type = issue_type
        existing.note_excerpt = note_excerpt
        existing.material_id = evidence["material_id"]
        existing.material_title = evidence["material_title"][:255]
        existing.material_evidence = mat_evidence
        existing.socratic_probe = probe
        existing.internal_gap_summary = gap_summary
        await db.flush()
        return existing

    record = NoteDiagnosisRecord(
        user_id=user_id,
        note_id=int(note.id),
        note_title=(note.title or "未命名笔记")[:200],
        note_content_hash=content_hash,
        status=status,
        issue_type=issue_type,
        note_excerpt=note_excerpt,
        material_id=evidence["material_id"],
        material_title=evidence["material_title"][:255],
        material_evidence=mat_evidence,
        socratic_probe=probe,
        internal_gap_summary=gap_summary,
    )
    try:
        async with db.begin_nested():
            db.add(record)
            await db.flush()
        return record
    except IntegrityError:
        return await db.scalar(
            select(NoteDiagnosisRecord).where(
                NoteDiagnosisRecord.user_id == user_id,
                NoteDiagnosisRecord.note_id == int(note.id),
                NoteDiagnosisRecord.note_content_hash == content_hash,
            )
        )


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
    notes = list(
        (
            await db.scalars(
                select(Note)
                .options(selectinload(Note.links))
                .where(
                    Note.user_id == user_id,
                    or_(Note.updated_at >= since, Note.created_at >= since),
                )
                .order_by(Note.updated_at.desc(), Note.id.desc())
                .limit(max(1, limit))
            )
        ).all()
    )
    scanned = 0
    probes_created = 0
    ready_records: list[NoteDiagnosisRecord] = []

    for note in notes:
        content = (note.content or "").strip()
        if len(content) < MIN_NOTE_CHARS:
            continue
        content_hash = compute_note_hash(note.title, content)
        already = await db.scalar(
            select(NoteDiagnosisRecord).where(
                NoteDiagnosisRecord.user_id == user_id,
                NoteDiagnosisRecord.note_id == int(note.id),
                NoteDiagnosisRecord.note_content_hash == content_hash,
            )
        )
        if already is not None:
            if already.status in ("probe_ready", "surfaced") and already.socratic_probe:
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
) -> list[NoteDiagnosisRecord]:
    """返回仍有效（未忽略、未解决、且笔记内容哈希仍一致）的次日笔记苏格拉底探针。"""
    cutoff = utc_now_db() - timedelta(days=max_age_days)
    rows = list(
        (
            await db.scalars(
                select(NoteDiagnosisRecord)
                .where(
                    NoteDiagnosisRecord.user_id == user_id,
                    NoteDiagnosisRecord.status.in_(("probe_ready", "surfaced")),
                    NoteDiagnosisRecord.socratic_probe.is_not(None),
                    NoteDiagnosisRecord.created_at >= cutoff,
                )
                .order_by(NoteDiagnosisRecord.created_at.desc(), NoteDiagnosisRecord.id.desc())
                .limit(limit * 3)
            )
        ).all()
    )
    if not rows:
        return []

    note_ids = list({int(r.note_id) for r in rows})
    notes_by_id = {
        int(n.id): n
        for n in (
            await db.scalars(
                select(Note).where(Note.user_id == user_id, Note.id.in_(note_ids))
            )
        ).all()
    }

    active: list[NoteDiagnosisRecord] = []
    seen_notes: set[int] = set()
    for row in rows:
        note = notes_by_id.get(int(row.note_id))
        if note is None:
            continue
        # Auto-retire stale probe if the user already revised the note!
        if compute_note_hash(note.title, note.content) != row.note_content_hash:
            continue
        if int(row.note_id) in seen_notes:
            continue
        seen_notes.add(int(row.note_id))
        active.append(row)
        if len(active) >= limit:
            break
    return active


async def update_note_probe_status(
    db: AsyncSession,
    user_id: int,
    probe_id: int,
    new_status: str,
) -> Optional[NoteDiagnosisRecord]:
    row = await db.scalar(
        select(NoteDiagnosisRecord).where(
            NoteDiagnosisRecord.id == probe_id,
            NoteDiagnosisRecord.user_id == user_id,
        )
    )
    if row is None:
        return None
    row.status = new_status
    now = utc_now_db()
    if new_status == "surfaced" and row.surfaced_at is None:
        row.surfaced_at = now
    elif new_status in ("resolved", "dismissed"):
        row.resolved_at = now
    await db.flush()
    return row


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
                pref = await db.get(CoachPreference, int(uid))
                if pref is not None and getattr(pref, "sleep_consolidation_enabled", True) is False:
                    continue
                tz_name = getattr(pref, "time_zone", None) if pref is not None else "Asia/Shanghai"
                if not ignore_window and not _in_nightly_window(moment, tz_name):
                    continue
                users_checked += 1
                res = await diagnose_recent_notes_for_user(db, int(uid), lookback_hours=48, limit=5)
                await db.commit()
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
