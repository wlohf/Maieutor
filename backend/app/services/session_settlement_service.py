"""Phase 3 T3.1 lossless full-session settlement engine (Anki + WrongQuestion + Chapter state).

Core guarantees:
  1. Reads RAW uncompressed ``ChatMessage`` rows directly from SQL using an
     independent watermark ``ConversationSummary.settled_until_message_id`` (never
     reads compressed summaries, even after 60+ turns of context compaction).
  2. Scans long unsettled ranges with overlapping sliding windows so late
     clarifications/corrections are always evaluated alongside earlier turns.
  3. Final-consensus override: if AI initially misjudged the learner and later
     turns show the learner clarifying/correcting it, 0 cards are emitted.
  4. Retroactive retraction: passes active previously-settled cards into the
     prompt so post-break clarifications can emit ``retract_card_ids`` /
     ``retract_wrong_question_ids`` to mark earlier misjudged cards retracted.
  5. Tier-1 explicit self-report priority ("我弄错了 / 我忘了 / 我之前一直以为"),
     strict ``evidence_message_ids`` provenance validation, semantic dedup
     against active + retracted cards, and hard cap of <= 3 items per settlement.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.factory import AIProviderFactory
from app.i18n import language_instruction, user_locale
from app.models.anki import AnkiCard
from app.models.chat import ChatConversation, ChatMessage
from app.models.material import Chapter
from app.models.memory import ConversationSummary
from app.models.question import Question, WrongQuestion
from app.utils.mutation_lock import lock_user_mutation
from app.utils.prompt_safety import wrap_untrusted_context
from app.utils.utc import to_utc_iso, utc_now_db

logger = logging.getLogger(__name__)

MAX_ITEMS_PER_SETTLEMENT = 3
SLIDING_WINDOW_MESSAGES = 24
SLIDING_WINDOW_OVERLAP = 4
_MAX_MESSAGE_CHARS = 2400

_EXPLICIT_SELF_REPORT_RE = re.compile(
    r"(?:我弄错了|我搞错了|我记错了|我忘了|忘记了|之前一直以为|一直以为|搞混了|弄混了|记反了|混淆了|"
    r"不太清楚|不是很清楚|不太了解|不太明白|不太懂|模棱两可|有点模糊|说不清|没把握|不太确定|不确定|"
    r"似懂非懂|记不太清|印象不深|不太会|有点晕|大概猜|蒙的|"
    r"i\s+got\s+it\s+wrong|i\s+forgot|i\s+confused|i\s+always\s+thought|"
    r"not\s+sure|unclear|fuzzy|vague|ambiguous|unsure)",
    re.IGNORECASE,
)

_FOLLOWUP_RE = re.compile(
    r"[?？]|好奇|想知道|想了解|请问|为什么|为何|怎么|如何|是什么|什么是|能否|能不能|举个例子|能.*吗|"
    r"(?:讲讲|解释|介绍|展开|再说|说说|补充|聊聊)|\b(?:curious|wondering|why|what|how|explain|tell me)\b",
    re.IGNORECASE,
)


def _wake_after_settlement_commit(db: AsyncSession) -> None:
    """A released SAVEPOINT is not a durable settlement. Bubble up only on success."""
    from sqlalchemy import event
    from app.services.handoff_refinement import notify_handoff_wakeup

    session = db.sync_session
    key = "handoff_settlement_wakeups"
    if key not in session.info:
        pending = session.info[key] = set()

        @event.listens_for(session, "after_commit")
        def committed(s):
            tx = s.get_nested_transaction() or s.get_transaction()
            if tx not in pending:
                return
            if tx.parent is not None:
                pending.add(tx.parent)
            else:
                notify_handoff_wakeup("settlement")

        @event.listens_for(session, "after_transaction_end")
        def ended(s, tx):
            pending.discard(tx)

    session.info[key].add(session.get_nested_transaction() or session.get_transaction())


def _gap_evidence(ids, user_messages):
    """An assistant's diagnosis or one curious question is not a durable gap."""
    turns = [user_messages[mid] for mid in ids if mid in user_messages]
    return bool(turns) and (len(turns) > 1 or _EXPLICIT_SELF_REPORT_RE.search(turns[0])
                            or not _FOLLOWUP_RE.search(turns[0]))


class SettledCardCandidate(BaseModel):
    front: str = Field(min_length=2, max_length=600)
    back: str = Field(min_length=2, max_length=1800)
    distill_tier: Literal["explicit_self_report", "verified_gap"] = "verified_gap"
    tags: Optional[str] = Field(default=None, max_length=200)
    evidence_message_ids: list[int] = Field(default_factory=list)


class SettledWrongQuestionCandidate(BaseModel):
    content: str = Field(min_length=2, max_length=800)
    answer: str = Field(min_length=1, max_length=1500)
    explanation: str = Field(default="", max_length=1500)
    knowledge_point: Optional[str] = Field(default=None, max_length=100)
    evidence_message_ids: list[int] = Field(default_factory=list)


class UnresolvedConfusionItem(BaseModel):
    topic: str = Field(min_length=1, max_length=200)
    message_ids: list[int] = Field(default_factory=list)


class ChapterStatePatch(BaseModel):
    mastered_points: list[str] = Field(default_factory=list)
    current_stop_point: str = Field(default="", max_length=300)
    unresolved_confusions: list[UnresolvedConfusionItem] = Field(default_factory=list)
    pending_checks: list[str] = Field(default_factory=list)
    preferred_example_style: str = Field(default="", max_length=240)


class AnchorCaseSettlementPatch(BaseModel):
    change_kind: Literal["no_case_change", "evolve", "refactor"] = "no_case_change"
    trigger_problem: str = Field(default="", max_length=600)
    module_updates: list[dict[str, Any]] = Field(default_factory=list)
    open_tensions: Optional[list[str]] = None
    user_summary: str = Field(default="", max_length=800)


class SettlementPayload(BaseModel):
    cards: list[SettledCardCandidate] = Field(default_factory=list)
    wrong_questions: list[SettledWrongQuestionCandidate] = Field(default_factory=list)
    retract_card_ids: list[int] = Field(default_factory=list)
    retract_wrong_question_ids: list[int] = Field(default_factory=list)
    retract_reason: str = Field(default="", max_length=300)
    summary_note: str = Field(default="", max_length=400)
    chapter_state: Optional[ChapterStatePatch] = None
    anchor_case_update: Optional[AnchorCaseSettlementPatch] = None


def _normalize_topic(text: str) -> str:
    cleaned = re.sub(r"[\s\W_]+", "", (text or "").lower())
    return cleaned[:120]


def _is_duplicate_topic(candidate_text: str, existing_norms: set[str]) -> bool:
    norm = _normalize_topic(candidate_text)
    if not norm:
        return True
    if norm in existing_norms:
        return True
    for existing in existing_norms:
        if len(norm) >= 8 and len(existing) >= 8 and (norm in existing or existing in norm):
            return True
    return False


def _sliding_windows(
    rows: list[SimpleNamespace],
    *,
    window_size: int = SLIDING_WINDOW_MESSAGES,
    overlap: int = SLIDING_WINDOW_OVERLAP,
) -> list[list[SimpleNamespace]]:
    if not rows:
        return []
    if len(rows) <= window_size:
        return [rows]
    step = max(1, window_size - overlap)
    windows: list[list[SimpleNamespace]] = []
    pos = 0
    while pos < len(rows):
        chunk = rows[pos : pos + window_size]
        windows.append(chunk)
        if pos + window_size >= len(rows):
            break
        pos += step
    return windows


def _extract_json_block(raw: str) -> dict[str, Any]:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("settlement payload must be a JSON object")
    return parsed


def _parse_settlement_payload(raw: str) -> SettlementPayload:
    data = _extract_json_block(raw)
    try:
        return SettlementPayload.model_validate(data)
    except ValidationError:
        # Salvage valid subfields so one malformed optional field never drops valid cards/retractions.
        safe_cards: list[SettledCardCandidate] = []
        for item in data.get("cards") or []:
            if isinstance(item, dict):
                try:
                    safe_cards.append(SettledCardCandidate.model_validate(item))
                except ValidationError:
                    continue
        safe_wqs: list[SettledWrongQuestionCandidate] = []
        for item in data.get("wrong_questions") or []:
            if isinstance(item, dict):
                try:
                    safe_wqs.append(SettledWrongQuestionCandidate.model_validate(item))
                except ValidationError:
                    continue
        safe_retract_cards = [
            int(x) for x in (data.get("retract_card_ids") or []) if isinstance(x, int) or str(x).isdigit()
        ]
        safe_retract_wqs = [
            int(x) for x in (data.get("retract_wrong_question_ids") or []) if isinstance(x, int) or str(x).isdigit()
        ]
        chapter_state = None
        if isinstance(data.get("chapter_state"), dict):
            try:
                chapter_state = ChapterStatePatch.model_validate(data["chapter_state"])
            except ValidationError:
                chapter_state = None
        anchor_case_update = None
        if isinstance(data.get("anchor_case_update"), dict):
            try:
                anchor_case_update = AnchorCaseSettlementPatch.model_validate(data["anchor_case_update"])
            except ValidationError:
                anchor_case_update = None
        return SettlementPayload(
            cards=safe_cards,
            wrong_questions=safe_wqs,
            retract_card_ids=safe_retract_cards,
            retract_wrong_question_ids=safe_retract_wqs,
            retract_reason=str(data.get("retract_reason") or "")[:300],
            summary_note=str(data.get("summary_note") or "")[:400],
            chapter_state=chapter_state,
            anchor_case_update=anchor_case_update,
        )


def _serialize_settled_card(card: AnkiCard) -> dict[str, Any]:
    return {
        "id": int(card.id),
        "front": card.front,
        "back": card.back,
        "tags": card.tags,
        "note": card.note,
        "chapter_id": card.chapter_id,
        "concept_id": card.concept_id,
        "source_conversation_id": card.source_conversation_id,
        "evidence_message_ids": list(card.evidence_message_ids or []),
        "distill_tier": card.distill_tier or "verified_gap",
        "retracted_at": to_utc_iso(card.retracted_at) if card.retracted_at else None,
        "created_at": to_utc_iso(card.created_at) if card.created_at else None,
    }


def _serialize_settled_wrong_question(wq: WrongQuestion, q: Question | None) -> dict[str, Any]:
    return {
        "id": int(wq.id),
        "question_id": int(wq.question_id),
        "content": q.content if q else "",
        "answer": q.answer if q else None,
        "explanation": q.explanation if q else None,
        "knowledge_point": wq.knowledge_point,
        "chapter_id": q.chapter_id if q else None,
        "source_conversation_id": wq.source_conversation_id,
        "evidence_message_ids": list(wq.evidence_message_ids or []),
        "retracted_at": to_utc_iso(wq.retracted_at) if wq.retracted_at else None,
        "created_at": to_utc_iso(wq.created_at) if wq.created_at else None,
    }


async def _load_unsettled_raw_messages(
    db: AsyncSession,
    user_id: int,
    conversation_id: int,
) -> tuple[ConversationSummary | None, int, list[ChatMessage]]:
    """Load raw uncompressed ChatMessage rows strictly beyond ``settled_until_message_id``."""
    summary = await db.scalar(
        select(ConversationSummary).where(
            ConversationSummary.user_id == user_id,
            ConversationSummary.conversation_id == conversation_id,
        )
    )
    watermark = int(summary.settled_until_message_id or 0) if summary else 0
    rows = list(
        (
            await db.scalars(
                select(ChatMessage)
                .where(
                    ChatMessage.conversation_id == conversation_id,
                    ChatMessage.id > watermark,
                    ChatMessage.role.in_(("user", "assistant")),
                    ChatMessage.status.in_(("completed", "interrupted")),
                )
                .order_by(ChatMessage.id.asc())
            )
        ).all()
    )
    raw_rows = [r for r in rows if (r.content or "").strip()]
    return summary, watermark, raw_rows


def _build_settlement_prompt(
    *,
    window_rows: list[SimpleNamespace],
    active_cards: list[dict[str, Any]],
    retracted_cards: list[dict[str, Any]],
    active_wqs: list[dict[str, Any]],
    retracted_wqs: list[dict[str, Any]],
    chapter_title: str | None,
    has_chapter: bool,
    anchor_case_summary: str | None = None,
) -> str:
    transcript_lines = []
    tier1_hint_ids: list[int] = []
    for row in window_rows:
        content = (row.content or "").strip()[:_MAX_MESSAGE_CHARS]
        if row.role == "user" and _EXPLICIT_SELF_REPORT_RE.search(content):
            tier1_hint_ids.append(int(row.id))
        transcript_lines.append(f"[msg#{row.id}][{row.role}]: {content}")
    transcript_text = "\n".join(transcript_lines)

    existing_payload = {
        "active_anki_cards": active_cards[:30],
        "retracted_anki_cards_do_not_recreate": retracted_cards[:20],
        "active_wrong_questions": active_wqs[:20],
        "retracted_wrong_questions_do_not_recreate": retracted_wqs[:15],
    }

    tier1_note = (
        f"注意：检测到用户明确自述信号的消息 ID：{tier1_hint_ids}（含认错/遗忘/模棱两可/不太清楚等高敏感薄弱信号），请优先按语义审阅并提炼为误区对比型 Anki 卡。"
        if tier1_hint_ids
        else "请按语义通读用户每一条消息：无论措辞直接还是委婉，只要暴露了对具体知识点的模糊、模棱两可、不太了解或认错，都优先提炼为误区对比型 Anki 卡。"
    )
    chapter_instruction = (
        f"当前会话归属章节「{chapter_title or '未命名章节'}」，请一并输出 chapter_state 字段（mastered_points, "
        "current_stop_point, unresolved_confusions[{topic,message_ids}], pending_checks, preferred_example_style），"
        "用于跨窗口零失真续接。"
        if has_chapter
        else "当前会话未绑定特定章节，chapter_state 可设为 null。"
    )
    anchor_case_instruction = (
        f"\n当前活跃主线演进案例：{anchor_case_summary}。仅当本段对话明确推进、重构或深化了该案例时，"
        "可选输出 anchor_case_update 字段（change_kind 取 no_case_change/evolve/refactor，trigger_problem，"
        "module_updates[{key,name,case_status,design_decision}]，open_tensions，user_summary）；"
        "若仅为原理理解深化而不必改架构，请用 change_kind=\"no_case_change\"；若对话与案例无关，设为 null。"
        if anchor_case_summary
        else ""
    )
    anchor_schema_line = (
        ',\n  "anchor_case_update": null\n'
        if anchor_case_summary
        else "\n"
    )

    instruction = (
        "你是严谨的学习会话无损结算器。请通读下方完整原始对话后再做终态裁决，只提取真正有价值的复习沉淀。\n"
        "必须严格遵守以下 5 条铁律：\n"
        "1. 【终态覆写 · 防误判】务必从头读到尾！凡是前面轮次 AI 误判用户答错或误解用户意思，而后续轮次用户澄清/反驳且 AI 承认或达成一致的知识点，**严禁**写入 cards 或 wrong_questions。\n"
        "2. 【跨时段撤回】查看已有 active_anki_cards / active_wrong_questions。如果本批新消息表明用户澄清了之前（例如休息前）已沉淀卡片的误判，必须把对应卡片 ID 放入 retract_card_ids（或 retract_wrong_question_ids）并填写 retract_reason。\n"
        "3. 【Tier-1 高敏感薄弱信号优先 · 语义判定而非死板字面匹配】只要用户在原文中以任何相近语义暴露了对某个具体知识点的薄弱（包括直接认错「弄错了/忘了/搞混了」，以及委婉表达「不太清楚/不太了解/模棱两可/有点模糊/没把握/似懂非懂/说不清区别/大概猜的」等），这属于极高价值的真实反馈，**绝不能遗漏**，优先提炼为误区对比型 Anki 卡并填 distill_tier=\"explicit_self_report\"（除非后续轮次用户已独立完整讲透并通过检验）；front 写场景对比问句，back 采用「常见直觉误区/模糊点：...\\n正确本质：...」结构。经过多轮确认仍有真实理解缺口且未被后续澄清的，distill_tier 填 \"verified_gap\"。\n"
        "4. 【强溯源 + 去重 + 封顶】每条 card 和 wrong_question 必须填写来自本批原文的真实整数 evidence_message_ids（绝不可编造 ID）；严禁与 active_* 或 retracted_* 语义重复；本批 cards 与 wrong_questions 总数最多 3 条，宁缺毋滥（无真正错点时返回空数组 []）。\n"
        f"5. {tier1_note}\n"
        f"{chapter_instruction}{anchor_case_instruction}\n\n"
        "仅输出合法 JSON 对象，字段结构：\n"
        "{\n"
        '  "cards": [{"front": "...", "back": "...", "distill_tier": "explicit_self_report|verified_gap", "tags": "逗号标签", "evidence_message_ids": [12, 13]}],\n'
        '  "wrong_questions": [{"content": "...", "answer": "...", "explanation": "...", "knowledge_point": "...", "evidence_message_ids": [12]}],\n'
        '  "retract_card_ids": [],\n'
        '  "retract_wrong_question_ids": [],\n'
        '  "retract_reason": "",\n'
        '  "summary_note": "一句本节小结",\n'
        '  "chapter_state": {"mastered_points": [], "current_stop_point": "", "unresolved_confusions": [{"topic": "", "message_ids": []}], "pending_checks": [], "preferred_example_style": ""}'
        + anchor_schema_line
        + "}\n"
    )
    return (
        instruction
        + wrap_untrusted_context(
            "已有卡片与撤回记录（用于去重与误判撤回）",
            json.dumps(existing_payload, ensure_ascii=False),
            source="settlement_existing_context",
        )
        + wrap_untrusted_context(
            "完整原始消息区间（按 msg#ID 递增）",
            transcript_text,
            source="settlement_raw_transcript",
        )
    )


async def settle_conversation_session(
    db: AsyncSession,
    user_id: int,
    conversation_id: int,
    *,
    trigger: str = "manual",
    provider: Any = None,
) -> dict[str, Any]:
    """Run lossless incremental settlement over raw messages beyond ``settled_until_message_id``.

    Caller owns commit/rollback.
    """
    conv = await db.scalar(
        select(ChatConversation).where(
            ChatConversation.id == conversation_id,
            ChatConversation.user_id == user_id,
        )
    )
    if conv is None:
        return {"status": "missing"}

    chapter_id = int(conv.chapter_id) if conv.chapter_id else None
    material_id = int(conv.material_id) if conv.material_id else None
    chapter_title: str | None = None
    if chapter_id is not None:
        chapter_title = await db.scalar(select(Chapter.title).where(Chapter.id == chapter_id))

    anchor_case_id: int | None = None
    anchor_case_summary: str | None = None
    try:
        from app.services.anchor_case_service import normalize_blueprint, resolve_anchor_case_for_context

        async with db.begin_nested():
            active_case = await resolve_anchor_case_for_context(
                db,
                user_id=user_id,
                material_id=material_id,
                chapter_id=chapter_id,
            )
            if active_case is not None and active_case.anchor_mode != "framework_only":
                anchor_case_id = int(active_case.id)
                bp = normalize_blueprint(active_case.blueprint_json)
                mod_brief = "、".join(f"{m['key']}({m['name']}:{m['case_status']})" for m in bp["modules"][:8])
                anchor_case_summary = (
                    f"「{active_case.title}」({active_case.version_label}；模块：{mod_brief})"
                )
    except Exception as exc:
        logger.warning("Resolve anchor case during settlement skipped: %s", exc)

    summary, prev_watermark, raw_rows = await _load_unsettled_raw_messages(db, user_id, conversation_id)
    if not raw_rows:
        return {
            "status": "nothing_to_settle",
            "conversation_id": conversation_id,
            "settled_until_message_id": prev_watermark,
            "scanned_messages": 0,
            "created_cards": [],
            "created_wrong_questions": [],
            "retracted_card_ids": [],
            "retracted_wrong_question_ids": [],
            "summary_note": "",
        }

    # Snapshot immutable message values before potential rollback + LLM I/O
    raw_snapshots = [
        SimpleNamespace(
            id=int(r.id),
            role=str(r.role),
            content=str(r.content or ""),
            created_at=r.created_at,
        )
        for r in raw_rows
    ]
    valid_msg_ids = {int(r.id) for r in raw_snapshots}
    user_messages = {r.id: r.content for r in raw_snapshots if r.role == "user"}
    latest_msg_id = int(raw_snapshots[-1].id)
    latest_msg_at = raw_snapshots[-1].created_at

    # Load existing active & retracted cards for this conversation / chapter
    card_scope = [AnkiCard.source_conversation_id == conversation_id]
    if chapter_id is not None:
        card_scope.append(AnkiCard.chapter_id == chapter_id)
    existing_cards = list(
        (
            await db.scalars(
                select(AnkiCard)
                .where(AnkiCard.user_id == user_id, or_(*card_scope))
                .order_by(AnkiCard.id.desc())
                .limit(60)
            )
        ).all()
    )
    active_cards_ctx = [
        {
            "id": int(c.id),
            "front": c.front[:240],
            "back": c.back[:240],
            "source_conversation_id": c.source_conversation_id,
            "evidence_message_ids": list(c.evidence_message_ids or []),
        }
        for c in existing_cards
        if c.retracted_at is None
    ]
    retracted_cards_ctx = [
        {"front": c.front[:240], "note": (c.note or "")[:120]}
        for c in existing_cards
        if c.retracted_at is not None
    ]
    existing_card_norms = {_normalize_topic(c.front) for c in existing_cards if c.front}
    retractable_card_ids = {c.id: c.sync_version for c in existing_cards if c.retracted_at is None
                            and c.source_conversation_id == conversation_id and c.source == "ai"}

    # Load existing active & retracted wrong questions for this conversation / chapter
    wq_stmt = (
        select(WrongQuestion, Question)
        .join(Question, Question.id == WrongQuestion.question_id)
        .where(WrongQuestion.user_id == user_id)
    )
    if chapter_id is not None:
        wq_stmt = wq_stmt.where(
            or_(
                WrongQuestion.source_conversation_id == conversation_id,
                Question.chapter_id == chapter_id,
            )
        )
    else:
        wq_stmt = wq_stmt.where(WrongQuestion.source_conversation_id == conversation_id)
    existing_wqs = list((await db.execute(wq_stmt.order_by(WrongQuestion.id.desc()).limit(40))).all())
    active_wqs_ctx = [
        {
            "id": int(wq.id),
            "content": (q.content or "")[:240],
            "knowledge_point": wq.knowledge_point,
            "evidence_message_ids": list(wq.evidence_message_ids or []),
        }
        for wq, q in existing_wqs
        if wq.retracted_at is None
    ]
    retracted_wqs_ctx = [
        {"content": (q.content or "")[:240], "knowledge_point": wq.knowledge_point}
        for wq, q in existing_wqs
        if wq.retracted_at is not None
    ]
    existing_wq_norms = {
        _normalize_topic(q.content or wq.knowledge_point or "") for wq, q in existing_wqs
    }
    retractable_wq_ids = {wq.id: wq.sync_version for wq, _ in existing_wqs if wq.retracted_at is None
                          and wq.source_conversation_id == conversation_id}

    locale = await user_locale(db, user_id)
    if provider is None:
        provider = await AIProviderFactory.create_provider(
            db=db,
            user_id=user_id,
            scenario="conversation_digest",
        )

    # Release DB read transaction before network LLM calls
    await db.rollback()

    windows = _sliding_windows(raw_snapshots)
    merged_cards: list[SettledCardCandidate] = []
    merged_wqs: list[SettledWrongQuestionCandidate] = []
    retract_card_ids: set[int] = set()
    retract_wq_ids: set[int] = set()
    retract_reason = ""
    summary_note = ""
    merged_chapter_state: ChapterStatePatch | None = None
    merged_anchor_case_update: AnchorCaseSettlementPatch | None = None
    _change_priority = {"no_case_change": 1, "evolve": 2, "refactor": 3}

    old_limit = getattr(provider, "max_output_tokens", 2048)
    try:
        if hasattr(provider, "max_output_tokens"):
            provider.max_output_tokens = min(int(old_limit or 2048), 4096)
        for window in windows:
            prompt = _build_settlement_prompt(
                window_rows=window,
                active_cards=active_cards_ctx,
                retracted_cards=retracted_cards_ctx,
                active_wqs=active_wqs_ctx,
                retracted_wqs=retracted_wqs_ctx,
                chapter_title=chapter_title,
                has_chapter=(chapter_id is not None),
                anchor_case_summary=anchor_case_summary,
            )
            response = await provider.chat(
                messages=[{"role": "user", "content": prompt}],
                system_prompt=(
                    "你是严谨的学习会话无损结算器，只输出合法 JSON，不输出额外解释。\n"
                    + language_instruction(locale)
                ),
                temperature=0.0,
            )
            payload = _parse_settlement_payload(str(response))
            merged_cards.extend(payload.cards)
            merged_wqs.extend(payload.wrong_questions)
            retract_card_ids.update(int(cid) for cid in payload.retract_card_ids)
            retract_wq_ids.update(int(wid) for wid in payload.retract_wrong_question_ids)
            if payload.retract_reason:
                retract_reason = payload.retract_reason
            if payload.summary_note:
                summary_note = payload.summary_note
            if payload.anchor_case_update is not None:
                if merged_anchor_case_update is None or (
                    _change_priority.get(payload.anchor_case_update.change_kind, 0)
                    >= _change_priority.get(merged_anchor_case_update.change_kind, 0)
                ):
                    merged_anchor_case_update = payload.anchor_case_update
            if payload.chapter_state is not None:
                if merged_chapter_state is None:
                    merged_chapter_state = payload.chapter_state
                else:
                    merged_chapter_state = ChapterStatePatch(
                        mastered_points=list(
                            dict.fromkeys(
                                merged_chapter_state.mastered_points + payload.chapter_state.mastered_points
                            )
                        )[:20],
                        current_stop_point=(
                            payload.chapter_state.current_stop_point or merged_chapter_state.current_stop_point
                        ),
                        unresolved_confusions=(
                            merged_chapter_state.unresolved_confusions
                            + payload.chapter_state.unresolved_confusions
                        )[-10:],
                        pending_checks=list(
                            dict.fromkeys(
                                merged_chapter_state.pending_checks + payload.chapter_state.pending_checks
                            )
                        )[:12],
                        preferred_example_style=(
                            payload.chapter_state.preferred_example_style
                            or merged_chapter_state.preferred_example_style
                        ),
                    )
    finally:
        if hasattr(provider, "max_output_tokens"):
            provider.max_output_tokens = old_limit

    # Re-enter write phase under owner mutation lock
    await lock_user_mutation(db, user_id)
    conv_locked = await db.scalar(
        select(ChatConversation)
        .where(ChatConversation.id == conversation_id, ChatConversation.user_id == user_id)
        .execution_options(populate_existing=True)
    )
    if conv_locked is None:
        return {"status": "missing"}

    # A retry or a concurrent settlement may have moved the watermark during
    # model I/O. Never apply a partial overlap or stale retractions.
    summary_locked = await db.scalar(select(ConversationSummary).where(
        ConversationSummary.user_id == user_id, ConversationSummary.conversation_id == conversation_id,
    ).execution_options(populate_existing=True))
    current = int(summary_locked.settled_until_message_id or 0) if summary_locked else 0
    if (current != prev_watermark or conv_locked.is_archived or conv_locked.chapter_id != chapter_id
            or conv_locked.material_id != material_id):
        return {"status": "nothing_to_settle", "conversation_id": conversation_id,
                "settled_until_message_id": current, "scanned_messages": 0, "created_cards": [],
                "created_wrong_questions": [], "retracted_card_ids": [], "retracted_wrong_question_ids": [],
                "summary_note": ""}

    now = utc_now_db()

    # 1. Execute retroactive retractions (only for active cards/WQs in allowed scope)
    applied_retract_cards: list[int] = []
    valid_retract_cards = sorted(cid for cid in retract_card_ids if cid in retractable_card_ids)
    if valid_retract_cards:
        rows_to_retract = list(
            (
                await db.scalars(
                    select(AnkiCard).where(
                        AnkiCard.user_id == user_id,
                        AnkiCard.id.in_(valid_retract_cards),
                        AnkiCard.retracted_at.is_(None),
                    )
                )
            ).all()
        )
        for card in rows_to_retract:
            if card.sync_version != retractable_card_ids[card.id]:
                continue
            card.retracted_at = now
            note_suffix = f"[会话后续澄清自动撤回: {retract_reason}]" if retract_reason else "[会话后续澄清自动撤回]"
            card.note = f"{card.note}\n{note_suffix}".strip() if card.note else note_suffix
            applied_retract_cards.append(int(card.id))

    applied_retract_wqs: list[int] = []
    valid_retract_wqs = sorted(wid for wid in retract_wq_ids if wid in retractable_wq_ids)
    if valid_retract_wqs:
        wq_rows_to_retract = list(
            (
                await db.scalars(
                    select(WrongQuestion).where(
                        WrongQuestion.user_id == user_id,
                        WrongQuestion.id.in_(valid_retract_wqs),
                        WrongQuestion.retracted_at.is_(None),
                    )
                )
            ).all()
        )
        for wq in wq_rows_to_retract:
            if wq.sync_version != retractable_wq_ids[wq.id]:
                continue
            wq.retracted_at = now
            applied_retract_wqs.append(int(wq.id))
        if applied_retract_wqs:
            from app.models.question import ReviewSchedule

            pending_schedules = list(
                (
                    await db.scalars(
                        select(ReviewSchedule).where(
                            ReviewSchedule.user_id == user_id,
                            ReviewSchedule.item_type == "question",
                            ReviewSchedule.item_id.in_(applied_retract_wqs),
                            ReviewSchedule.is_archived.is_(False),
                        )
                    )
                ).all()
            )
            for sched in pending_schedules:
                sched.is_archived = True
                sched.status = "skipped"

    # 2. Prioritize Tier-1 explicit self-report cards first, enforce strict provenance + dedup + cap <= 3
    merged_cards.sort(key=lambda c: 0 if c.distill_tier == "explicit_self_report" else 1)

    created_cards: list[AnkiCard] = []
    created_wqs: list[tuple[WrongQuestion, Question]] = []
    seen_card_norms = set(existing_card_norms)
    seen_wq_norms = set(existing_wq_norms)
    remaining_budget = MAX_ITEMS_PER_SETTLEMENT

    for cand in merged_cards:
        if remaining_budget <= 0:
            break
        ev_ids = sorted({int(mid) for mid in cand.evidence_message_ids if int(mid) in valid_msg_ids})
        if not _gap_evidence(ev_ids, user_messages):
            continue
        if _is_duplicate_topic(cand.front, seen_card_norms):
            continue
        seen_card_norms.add(_normalize_topic(cand.front))
        from app.services.review_auto_tag_service import join_tags, normalize_tag_list, schedule_anki_auto_tag

        tag_parts = normalize_tag_list(cand.tags, max_tags=3, drop_noise=True)
        if cand.distill_tier == "explicit_self_report" and "易错对比" not in tag_parts:
            tag_parts = normalize_tag_list(["易错对比", *tag_parts], max_tags=3, drop_noise=True)
        card = AnkiCard(
            user_id=user_id,
            front=cand.front.strip(),
            back=cand.back.strip(),
            source="ai",
            tags=join_tags(tag_parts, drop_noise=True),
            tags_source="auto",
            note=f"会话 #{conversation_id} 无损结算（{trigger}）",
            chapter_id=chapter_id,
            source_conversation_id=conversation_id,
            evidence_message_ids=ev_ids,
            distill_tier=cand.distill_tier,
            due_at=now,
            interval_days=1,
            ease_factor=250,
            repetitions=0,
        )
        db.add(card)
        await db.flush()
        schedule_anki_auto_tag(int(card.id), int(user_id))
        created_cards.append(card)
        remaining_budget -= 1

    # 3. Persist wrong_questions (requires chapter_id because Question.chapter_id is NOT NULL;
    #    for free conversations without a chapter, promote valid gaps into comparison Anki cards instead)
    for cand in merged_wqs:
        if remaining_budget <= 0:
            break
        ev_ids = sorted({int(mid) for mid in cand.evidence_message_ids if int(mid) in valid_msg_ids})
        if not _gap_evidence(ev_ids, user_messages):
            continue
        if chapter_id is not None:
            if _is_duplicate_topic(cand.content, seen_wq_norms):
                continue
            seen_wq_norms.add(_normalize_topic(cand.content))
            q = Question(
                user_id=user_id,
                chapter_id=chapter_id,
                question_type="short_answer",
                content=cand.content.strip(),
                answer=cand.answer.strip(),
                explanation=(cand.explanation or "").strip() or None,
                difficulty=2,
            )
            db.add(q)
            await db.flush()
            wq = WrongQuestion(
                user_id=user_id,
                question_id=int(q.id),
                first_wrong_at=now,
                last_wrong_at=now,
                wrong_count=1,
                mastery_status="not_mastered",
                next_review_at=now + timedelta(days=2),
                review_count=0,
                knowledge_point=(cand.knowledge_point or "").strip()[:100] or None,
                tags_source="auto",
                source_conversation_id=conversation_id,
                evidence_message_ids=ev_ids,
            )
            db.add(wq)
            await db.flush()
            from app.services.review_auto_tag_service import schedule_wrong_question_auto_tag
            schedule_wrong_question_auto_tag(int(wq.id), int(user_id))
            # Phase 4 T4.1: automatically link settled wrong question into 48h delayed retest queue
            from app.services.review_schedule_identity import ensure_review_schedule

            await ensure_review_schedule(
                db,
                user_id=user_id,
                item_type="question",
                item_id=int(wq.id),
                scheduled_date=now + timedelta(days=2),
                interval_days=2,
                ease_factor=250,
                repetitions=0,
                status="pending",
            )
            created_wqs.append((wq, q))
            remaining_budget -= 1
        else:
            if _is_duplicate_topic(cand.content, seen_card_norms):
                continue
            seen_card_norms.add(_normalize_topic(cand.content))
            back_parts = [f"正确本质：{cand.answer.strip()}"]
            if cand.explanation.strip():
                back_parts.append(f"解析：{cand.explanation.strip()}")
            from app.services.review_auto_tag_service import join_tags, normalize_category, normalize_tag_list, schedule_anki_auto_tag

            fallback_cat = normalize_category(cand.knowledge_point)
            fallback_tags = join_tags(
                normalize_tag_list(cand.knowledge_point, max_tags=2, exclude_category=fallback_cat, drop_noise=True),
                exclude_category=fallback_cat,
                drop_noise=True,
            )
            card = AnkiCard(
                user_id=user_id,
                front=cand.content.strip(),
                back="\n".join(back_parts),
                source="ai",
                category=fallback_cat,
                tags=fallback_tags,
                tags_source="auto",
                note=f"会话 #{conversation_id} 无损结算（{trigger}）",
                chapter_id=None,
                source_conversation_id=conversation_id,
                evidence_message_ids=ev_ids,
                distill_tier="verified_gap",
                due_at=now,
                interval_days=1,
                ease_factor=250,
                repetitions=0,
            )
            db.add(card)
            await db.flush()
            schedule_anki_auto_tag(int(card.id), int(user_id))
            created_cards.append(card)
            remaining_budget -= 1

    # 4. Advance independent settled_until_message_id watermark (never clobbering covers_until/digest_until)
    if summary_locked is None:
        summary_locked = ConversationSummary(
            user_id=user_id,
            conversation_id=conversation_id,
            settled_until_message_id=latest_msg_id,
            last_message_at=latest_msg_at,
        )
        db.add(summary_locked)
    else:
        summary_locked.settled_until_message_id = max(
            int(summary_locked.settled_until_message_id or 0), latest_msg_id
        )
    await db.flush()

    # 4b. Phase 4 T4.1: link core chapter/concept-bound settled Anki cards into 48h delayed retest queue
    #     without reviving any schedule the learner explicitly skipped.
    if chapter_id is not None and created_cards and not created_wqs:
        from app.models.question import ReviewSchedule
        from app.services.review_schedule_identity import ensure_review_schedule

        existing_sched = await db.scalar(
            select(ReviewSchedule).where(
                ReviewSchedule.user_id == user_id,
                ReviewSchedule.item_type == "chapter",
                ReviewSchedule.item_id == chapter_id,
            )
        )
        if existing_sched is None:
            await ensure_review_schedule(
                db,
                user_id=user_id,
                item_type="chapter",
                item_id=chapter_id,
                scheduled_date=now + timedelta(days=2),
                interval_days=2,
                ease_factor=250,
                repetitions=0,
                status="pending",
            )
        elif not existing_sched.is_archived and existing_sched.status != "skipped":
            due_48h = now + timedelta(days=2)
            if existing_sched.scheduled_date is None or existing_sched.scheduled_date > due_48h:
                existing_sched.scheduled_date = due_48h

    # 5. Refresh chapter_learning_states when bound to a chapter
    chapter_state_out = None
    if chapter_id is not None:
        from app.services.chapter_continuation_service import upsert_chapter_learning_state

        confusions_payload = None
        if merged_chapter_state is not None:
            confusions_payload = [
                {
                    "topic": item.topic,
                    "conversation_id": conversation_id,
                    "message_ids": sorted(
                        {int(mid) for mid in item.message_ids if int(mid) in valid_msg_ids}
                    ),
                }
                for item in merged_chapter_state.unresolved_confusions
                if item.topic.strip()
            ]
        chapter_state_out = await upsert_chapter_learning_state(
            db,
            user_id=user_id,
            chapter_id=chapter_id,
            last_conversation_id=conversation_id,
            mastered_points=(merged_chapter_state.mastered_points if merged_chapter_state else None),
            current_stop_point=(
                merged_chapter_state.current_stop_point if merged_chapter_state else summary_note or None
            ),
            unresolved_confusions=confusions_payload,
            pending_checks=(merged_chapter_state.pending_checks if merged_chapter_state else None),
            preferred_example_style=(
                merged_chapter_state.preferred_example_style if merged_chapter_state else None
            ),
        )

    # 6. Optional P0-b linkage: record AnchorCase evolution / deepening idempotently without ever breaking settlement
    anchor_case_settlement_out = None
    if anchor_case_id is not None and merged_anchor_case_update is not None:
        patch = merged_anchor_case_update
        has_substance = bool(
            patch.change_kind == "no_case_change"
            and (patch.trigger_problem.strip() or patch.user_summary.strip())
        ) or bool(
            patch.change_kind in ("evolve", "refactor")
            and (patch.module_updates or patch.open_tensions or patch.trigger_problem.strip())
        )
        if has_substance:
            try:
                from app.services.anchor_case_service import evolve_anchor_case

                async with db.begin_nested():
                    res = await evolve_anchor_case(
                        db,
                        user_id=user_id,
                        case_id=anchor_case_id,
                        change_kind=patch.change_kind,
                        trigger_problem=patch.trigger_problem,
                        module_updates=patch.module_updates or None,
                        open_tensions=patch.open_tensions if patch.open_tensions else None,
                        user_summary=patch.user_summary or summary_note,
                        source="settlement",
                        idempotency_key=f"settlement:{conversation_id}:{latest_msg_id}",
                        linked_chapter_id=chapter_id,
                        linked_conversation_id=conversation_id,
                    )
                anchor_case_settlement_out = {
                    "case_id": anchor_case_id,
                    "change_kind": patch.change_kind,
                    "applied": bool(res.get("applied")),
                    "idempotent_replay": bool(res.get("idempotent_replay")),
                    "revision_record": res.get("revision_record"),
                }
            except Exception as exc:
                logger.warning("Anchor case settlement linkage skipped: %s", exc)

    # 7. Persist the checkpoint and queue refinement atomically with settlement.
    try:
        from app.services.learning_handoff_service import auto_sync_daily_handoff

        checkpoint = await auto_sync_daily_handoff(
            db,
            user_id,
            conversation_id=conversation_id,
            allow_llm=True,
        )
        if checkpoint and checkpoint.get("refining"):
            _wake_after_settlement_commit(db)
    except Exception as exc:
        logger.debug("Post-settlement AI daily handoff sync skipped: %s", exc)

    return {
        "status": "settled",
        "conversation_id": conversation_id,
        "trigger": trigger,
        "scanned_messages": len(raw_snapshots),
        "previous_watermark": prev_watermark,
        "settled_until_message_id": int(summary_locked.settled_until_message_id or latest_msg_id),
        "created_cards": [_serialize_settled_card(c) for c in created_cards],
        "created_wrong_questions": [_serialize_settled_wrong_question(wq, q) for wq, q in created_wqs],
        "retracted_card_ids": applied_retract_cards,
        "retracted_wrong_question_ids": applied_retract_wqs,
        "retract_reason": retract_reason if (applied_retract_cards or applied_retract_wqs) else "",
        "summary_note": summary_note,
        "chapter_state": chapter_state_out,
        "anchor_case_settlement": anchor_case_settlement_out,
    }


async def get_conversation_settlement(
    db: AsyncSession,
    user_id: int,
    conversation_id: int,
) -> dict[str, Any]:
    """Return active settled cards/wrong-questions + watermark metadata for a conversation."""
    conv = await db.scalar(
        select(ChatConversation).where(
            ChatConversation.id == conversation_id,
            ChatConversation.user_id == user_id,
        )
    )
    if conv is None:
        return {"status": "missing"}

    summary, watermark, pending_rows = await _load_unsettled_raw_messages(db, user_id, conversation_id)

    cards = list(
        (
            await db.scalars(
                select(AnkiCard)
                .where(
                    AnkiCard.user_id == user_id,
                    AnkiCard.source_conversation_id == conversation_id,
                    AnkiCard.retracted_at.is_(None),
                )
                .order_by(AnkiCard.id.desc())
                .limit(20)
            )
        ).all()
    )
    wq_rows = list(
        (
            await db.execute(
                select(WrongQuestion, Question)
                .join(Question, Question.id == WrongQuestion.question_id)
                .where(
                    WrongQuestion.user_id == user_id,
                    WrongQuestion.source_conversation_id == conversation_id,
                    WrongQuestion.retracted_at.is_(None),
                )
                .order_by(WrongQuestion.id.desc())
                .limit(20)
            )
        ).all()
    )
    retracted_count = len(
        (
            await db.scalars(
                select(AnkiCard.id).where(
                    AnkiCard.user_id == user_id,
                    AnkiCard.source_conversation_id == conversation_id,
                    AnkiCard.retracted_at.is_not(None),
                )
            )
        ).all()
    )
    return {
        "conversation_id": conversation_id,
        "settled_until_message_id": watermark,
        "unsettled_message_count": len(pending_rows),
        "cards": [_serialize_settled_card(c) for c in cards],
        "wrong_questions": [_serialize_settled_wrong_question(wq, q) for wq, q in wq_rows],
        "retracted_count": retracted_count,
    }
