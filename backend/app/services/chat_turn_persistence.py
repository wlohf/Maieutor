"""Core turn persistence, SQLite lock retries, and post-turn enrichment."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Awaitable, Callable, Optional

from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.factory import AIProviderFactory
from app.ai.base import close_provider_safely
from app.i18n import language_instruction, t, user_locale
from app.services.background_runner import chat_turn_enrichment_runner
from app.services.chat_progress import save_chat_progress
from app.utils.ai_errors import classify_ai_failure
from app.utils.error_safety import safe_exception_summary
from app.utils.prompt_safety import wrap_untrusted_context

logger = logging.getLogger("app.routers.chat")

SQLITE_LOCK_RETRY_DELAYS = (0.25, 0.75, 1.5, 3.0)

# Correction markers that suggest the user made a mistake
CORRECTION_MARKERS = [
    # 中文纠正标识
    "不正确", "不对", "错了", "纠正", "更正", "准确地说", "应该是",
    "正确的是", "其实", "不太准确", "需要注意", "请注意",
    "让我纠正", "让我重新解释", "这里有个误解",
    "常见误解", "常见错误", "不完全正确",
    "有一点偏差", "不够准确", "并非如此",
    "事实上", "实际上", "严格来说",
    # 英文纠正标识
    "not correct", "actually", "incorrect", "wrong",
    "misconception", "let me correct", "let me clarify",
    "that's not quite", "not exactly", "not quite right",
    "common mistake", "be careful", "important to note",
]


async def detect_and_create_wrong_questions(
    user_msg: str,
    ai_reply: str,
    conversation_id: int,
    db: AsyncSession,
    user_id: int,
    *,
    turn_id: str,
    create_provider_fn: Optional[Callable[..., Awaitable[Any]]] = None,
) -> None:
    """After a completed reply, propose evidence-backed mistakes for confirmation."""
    # Asking a question does not demonstrate a misconception. Only the user's
    # own declarative answers can become candidate wrong questions.
    cleaned_user = " ".join((user_msg or "").split())
    if not cleaned_user or cleaned_user.endswith(("?", "？")):
        return
    if not any(marker in (ai_reply or "").lower() for marker in CORRECTION_MARKERS):
        return

    from app.services.behavior_evidence_service import resolve_analysis_time_zone
    from app.services.coach_time_service import current_time_line

    zone, origin = await resolve_analysis_time_zone(db, user_id)
    time_line = current_time_line(zone, unknown_time_zone=(origin != "coach_preference"))
    prompt = (
        "你是错题检测器。只判断用户自己陈述的观点或给出的答案是否有知识性错误。"
        "用户只是在提问不算错误；AI 自己的更正、补充和 AI 前面的错误也不算。"
        "每条结果必须提供 evidence，逐字摘自本次【用户消息】里出错的说法。"
        "只输出最多2条的 JSON 数组：\n"
        '[{"content":"错误的问题/概念","answer":"正确答案","explanation":"错误原因","evidence":"用户原话"}]\n'
        "找不到用户自己的明确错误就输出 []；不要解释。\n"
        + time_line
        + "\n"
        + wrap_untrusted_context(
            "待检测对话",
            f"用户消息：{user_msg[:500]}\nAI回复：{ai_reply[:800]}",
            source="chat_turn",
        )
    )
    provider = None
    try:
        from app.services.coach_drafts import create_action_draft
        from app.services.notification_service import record_notification

        provider_factory = create_provider_fn or AIProviderFactory.create_provider
        provider = await provider_factory(
            db=db, scenario="wrong_detect", user_id=user_id
        )
        locale = await user_locale(db, user_id)
        # Resolve all DB-backed configuration before releasing the read
        # snapshot. Draft creation below commits through a separate session.
        system_prompt = (
            "你是错题检测器。" + time_line + "\n只输出 JSON 数组。\n"
            + language_instruction(locale)
        )
        await db.rollback()
        raw = await provider.chat(
            messages=[{"role": "user", "content": prompt}],
            system_prompt=system_prompt,
            temperature=0.1,
        )
        reply = (raw or "").strip()
        if reply.startswith("###"):
            return
        if reply.startswith("```"):
            reply = re.sub(r"^```(?:json)?", "", reply, flags=re.IGNORECASE).strip()
            if reply.endswith("```"):
                reply = reply[:-3].strip()
        items = json.loads(reply)
        if not isinstance(items, list):
            return
        accepted = 0
        for item in items[:2]:
            if not isinstance(item, dict):
                continue
            evidence = " ".join(str(item.get("evidence") or "").split())
            if len(evidence) < 4 or evidence not in cleaned_user:
                continue
            content = str(item.get("content") or "").strip()
            if not content:
                continue
            draft = await create_action_draft(
                user_id,
                conversation_id,
                turn_id,
                f"auto_wrong:{accepted}",
                "add_wrong_question",
                {
                    "content": content,
                    "answer": str(item.get("answer") or ""),
                    "explanation": str(item.get("explanation") or ""),
                },
            )
            if draft.get("status") == "pending":
                accepted += 1
        if accepted:
            # No DB access since rollback: this starts a fresh short write
            # transaction, committed by the enrichment caller.
            await record_notification(
                db,
                user_id,
                kind="wrong_question",
                title=t("教练发现了可能的错题，等你确认", locale),
                body=t("确认后才会收入错题本；说得不对就点「忽略」。", locale),
                route=f"/conversations/{conversation_id}",
                action_label=t("去确认", locale),
                dedupe_key=f"auto_wrong:{conversation_id}:{turn_id}",
            )
            await db.flush()
    except Exception as exc:
        logger.warning("错题候选检测失败: %s", safe_exception_summary(exc))
    finally:
        await close_provider_safely(provider)


# Broad semantic/pragmatic cues for real-time self-reported gap analysis (never a rigid exact-match gate).
_REALTIME_GAP_CUE_RE = re.compile(
    r"(?:不太清楚|不是很清楚|不太了解|不太明白|不太懂|模棱两可|模糊|说不清|没把握|不确定|不太确定|"
    r"似懂非懂|记不清|记不太清|印象不深|不太会|有点晕|忘了|忘记|搞混|弄混|弄错|记反|一直以为|"
    r"大概猜|猜的|蒙的|不确定对不对|不太熟|生疏|薄弱|没掌握|理解不深|讲不清|说不好|"
    r"not\s+sure|unclear|fuzzy|vague|ambiguous|unsure|confused|forgot|guessing|shaky)",
    re.IGNORECASE,
)
_NUMBERED_ANSWER_RE = re.compile(r"(?:^|\n)\s*(?:[1-5][.、)）:]|第[一二三四五]题)")
_PRACTICE_FEEDBACK_RE = re.compile(
    r"(?:✅|🟡|❌|部分正确|不完全正确|不够完整|核心区别|容易混淆|需要补强|薄弱点|准确地说)",
    re.IGNORECASE,
)


def _should_analyze_realtime_gap(user_msg: str, ai_reply: str) -> bool:
    cleaned_user = " ".join((user_msg or "").split())
    if not cleaned_user:
        return False
    if _REALTIME_GAP_CUE_RE.search(cleaned_user):
        return True
    if _NUMBERED_ANSWER_RE.search(user_msg or "") and len(cleaned_user) >= 16:
        return True
    if len(cleaned_user) >= 24 and _PRACTICE_FEEDBACK_RE.search(ai_reply or ""):
        return True
    return False


async def capture_realtime_self_reported_gaps(
    user_msg: str,
    ai_reply: str,
    conversation_id: int,
    db: AsyncSession,
    user_id: int,
    *,
    turn_id: str,
    create_provider_fn: Optional[Callable[..., Awaitable[Any]]] = None,
) -> list[int]:
    """Layer-1 real-time semantic detector for high-sensitivity learner-exposed knowledge gaps.

    Unlike factual wrong-question drafts (which wait for confirmation), when a learner
    semantically expresses fuzziness, ambiguity, uncertainty, or lack of mastery on a
    concrete concept during Q&A/practice, we capture it directly as an active review card
    (deduped against existing/retracted cards and chapter state) so it is never dropped.
    Layer-2 lossless session settlement remains the full-transcript fallback & retraction pass.
    """
    if not _should_analyze_realtime_gap(user_msg, ai_reply):
        return []

    from datetime import timedelta
    from sqlalchemy import select
    from app.models.anki import AnkiCard
    from app.models.chat import ChatConversation, ChatMessage
    from app.models.question import ReviewSchedule
    from app.services.behavior_evidence_service import resolve_analysis_time_zone
    from app.services.coach_time_service import current_time_line
    from app.services.session_settlement_service import _is_duplicate_topic, _normalize_topic
    from app.utils.utc import utc_now_db

    cleaned_user = " ".join((user_msg or "").split())
    zone, origin = await resolve_analysis_time_zone(db, user_id)
    time_line = current_time_line(zone, unknown_time_zone=(origin != "coach_preference"))

    prompt = (
        "你是高敏感学习薄弱点实时识别器。请从**语义**（而非字面关键词）判断：\n"
        "用户在本次消息中，是否暴露了自己对某个**具体知识点**的不太了解、模棱两可、概念模糊、没把握、遗忘或似懂非懂？\n"
        "判断纪律：\n"
        "1. 只要语义上明确暴露了某具体知识点的薄弱/模糊（即使措辞委婉，例如答题时说明某几点不太清楚、记不清区别、大概蒙的），就必须提取，不要遗漏。\n"
        "2. 纯礼貌寒暄、纯提问开启新话题（未作答也未暴露已有薄弱点）、或用户已经完全答对且表达清晰的内容，严禁提取，直接输出 []。\n"
        "3. 最多输出 2 条高价值复习卡 JSON 数组，每项字段：\n"
        '[{"topic":"简短知识点名(<=40字)","front":"面向该模糊点的场景辨析提问","back":"模糊点/误区：...\\n正确本质：...\\n关键边界：...","tags":"逗号分隔标签","evidence":"用户表达模糊或卡壳的原话片段"}]\n'
        "没有具体薄弱点就输出 []；只输出 JSON，不要解释。\n"
        + time_line
        + "\n"
        + wrap_untrusted_context(
            "本轮问答对话",
            f"用户消息：{user_msg[:1800]}\nAI回复：{ai_reply[:1800]}",
            source="chat_turn_realtime_gap",
        )
    )

    provider = None
    try:
        provider_factory = create_provider_fn or AIProviderFactory.create_provider
        try:
            provider = await provider_factory(db, user_id=user_id, scenario="wrong_detect")
        except TypeError:
            provider = await provider_factory(db, user_id=user_id)
        if not provider:
            return []
        locale = await user_locale(db, user_id)
        system_prompt = (
            "你是学习薄弱点语义识别器。" + time_line + "\n只输出 JSON 数组。\n"
            + language_instruction(locale)
        )
        await db.rollback()
        raw = await provider.chat(
            messages=[{"role": "user", "content": prompt}],
            system_prompt=system_prompt,
            temperature=0.1,
        )
        reply = (raw or "").strip()
        if reply.startswith("###") or not reply:
            return []
        if reply.startswith("```"):
            reply = re.sub(r"^```(?:json)?", "", reply, flags=re.IGNORECASE).strip()
            if reply.endswith("```"):
                reply = reply[:-3].strip()
        items = json.loads(reply)
        if not isinstance(items, list) or not items:
            return []

        conv = await db.scalar(
            select(ChatConversation).where(
                ChatConversation.id == conversation_id,
                ChatConversation.user_id == user_id,
            )
        )
        if conv is None:
            return []
        user_msg_row = await db.scalar(
            select(ChatMessage)
            .where(
                ChatMessage.conversation_id == conversation_id,
                ChatMessage.turn_id == turn_id,
                ChatMessage.role == "user",
            )
            .order_by(ChatMessage.id.desc())
        )
        evidence_ids = [int(user_msg_row.id)] if user_msg_row is not None else []
        chapter_id = int(conv.chapter_id) if getattr(conv, "chapter_id", None) else None

        existing_cards = list(
            (
                await db.scalars(
                    select(AnkiCard).where(
                        AnkiCard.user_id == user_id,
                        AnkiCard.source_conversation_id == conversation_id,
                    )
                )
            ).all()
        )
        existing_norms: set[str] = set()
        for card in existing_cards:
            existing_norms.add(_normalize_topic(card.front))
            if card.back:
                existing_norms.add(_normalize_topic(card.back[:120]))

        now = utc_now_db()
        created_ids: list[int] = []
        captured_topics: list[str] = []
        for item in items[:2]:
            if not isinstance(item, dict):
                continue
            front = str(item.get("front") or "").strip()[:600]
            back = str(item.get("back") or "").strip()[:1800]
            topic = str(item.get("topic") or "").strip()[:120]
            evidence = " ".join(str(item.get("evidence") or "").split())
            if len(front) < 4 or len(back) < 8:
                continue
            if evidence and len(evidence) >= 3 and evidence not in cleaned_user and len(cleaned_user) < 20:
                continue
            if _is_duplicate_topic(front, existing_norms) or (topic and _is_duplicate_topic(topic, existing_norms)):
                continue

            from app.services.review_auto_tag_service import join_tags, normalize_tag_list, schedule_anki_auto_tag

            tags_raw = str(item.get("tags") or "").strip()
            clean_tags = join_tags(normalize_tag_list(tags_raw, max_tags=3, drop_noise=True), drop_noise=True)
            card = AnkiCard(
                user_id=user_id,
                chapter_id=chapter_id,
                front=front,
                back=back,
                source="ai",
                tags=clean_tags,
                tags_source="auto",
                note=f"会话 #{conversation_id} 实时薄弱点识别",
                source_conversation_id=conversation_id,
                evidence_message_ids=evidence_ids,
                distill_tier="explicit_self_report",
                due_at=now,
                interval_days=1,
                ease_factor=250,
                repetitions=0,
            )
            db.add(card)
            await db.flush()
            schedule_anki_auto_tag(int(card.id), int(user_id))
            created_ids.append(int(card.id))
            existing_norms.add(_normalize_topic(front))
            if topic:
                existing_norms.add(_normalize_topic(topic))
                captured_topics.append(topic)
            else:
                captured_topics.append(front[:60])

        if created_ids and chapter_id is not None:
            from app.services.chapter_continuation_service import upsert_chapter_learning_state
            from app.services.review_schedule_identity import ensure_review_schedule

            confusions_payload = [
                {
                    "topic": t_name,
                    "conversation_id": conversation_id,
                    "message_ids": evidence_ids,
                }
                for t_name in captured_topics
            ]
            await upsert_chapter_learning_state(
                db,
                user_id=user_id,
                chapter_id=chapter_id,
                last_conversation_id=conversation_id,
                unresolved_confusions=confusions_payload,
                pending_checks=captured_topics,
            )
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
        return created_ids
    except Exception as exc:
        logger.warning("实时薄弱点识别失败: %s", safe_exception_summary(exc))
        return []
    finally:
        await close_provider_safely(provider)


def is_sqlite_database_locked(exc: Exception) -> bool:
    if isinstance(exc, OperationalError) and "database is locked" in str(exc).lower():
        return True
    return (
        "sqlite3.operationalerror" in str(exc).lower()
        and "database is locked" in str(exc).lower()
    )


async def persist_streamed_chat_turn_once(
    *,
    body: Any,
    full_reply: str,
    user_id: int,
    sessionmaker,
    timeline: Optional[list[dict]] = None,
    consulted: Optional[dict] = None,
    save_progress_fn: Optional[Callable[..., Awaitable[Any]]] = None,
) -> None:
    saver = save_progress_fn or save_chat_progress
    kwargs: dict[str, Any] = {
        "body": body,
        "user_id": user_id,
        "content": full_reply,
        "status": "completed",
        "sessionmaker": sessionmaker,
        "timeline": timeline,
    }
    if consulted is not None:
        kwargs["consulted"] = consulted
    await saver(**kwargs)


async def enrich_streamed_chat_turn(
    *,
    conversation_id: int,
    message: str,
    full_reply: str,
    chat_mode: str,
    turn_id: str,
    user_id: int,
    sessionmaker,
    teaching_move: dict | None = None,
    detect_wrong_questions_fn: Optional[Callable[..., Awaitable[None]]] = None,
    create_provider_fn: Optional[Callable[..., Awaitable[Any]]] = None,
) -> None:
    """Best-effort summary, memory, reflection, mistake and event enrichment."""
    detect_fn = detect_wrong_questions_fn or (
        lambda u_msg, a_rep, conv_id, enrich_session, *, user_id, turn_id: detect_and_create_wrong_questions(
            u_msg,
            a_rep,
            conv_id,
            enrich_session,
            user_id=user_id,
            turn_id=turn_id,
            create_provider_fn=create_provider_fn,
        )
    )
    async with sessionmaker() as enrich_db:
        try:
            try:
                from app.services.coach_idle_digest_worker import run_digest_job

                await run_digest_job(sessionmaker, user_id, conversation_id)
            except Exception as e:
                await enrich_db.rollback()
                logger.warning("对话摘要调度失败 code=%s", classify_ai_failure(e).code)

            try:
                from app.services.coach_chat_store import proactive_compact_conversation

                await proactive_compact_conversation(enrich_db, user_id, conversation_id)
                await enrich_db.commit()
            except Exception as e:
                await enrich_db.rollback()
                logger.warning("后台上下文预整理失败: %s", safe_exception_summary(e))

            try:
                await detect_fn(
                    message,
                    full_reply,
                    conversation_id,
                    enrich_db,
                    user_id=user_id,
                    turn_id=turn_id,
                )
                await enrich_db.commit()
            except Exception as e:
                await enrich_db.rollback()
                logger.warning("错题自动检测失败: %s", safe_exception_summary(e))

            try:
                await capture_realtime_self_reported_gaps(
                    message,
                    full_reply,
                    conversation_id,
                    enrich_db,
                    user_id=user_id,
                    turn_id=turn_id,
                    create_provider_fn=create_provider_fn,
                )
                await enrich_db.commit()
            except Exception as e:
                await enrich_db.rollback()
                logger.warning("实时薄弱点捕获失败: %s", safe_exception_summary(e))

            try:
                from app.models.learning_event import EventType as _EVT
                from app.services.event_tracker import EventTracker as _ET
                from app.models.chat import ChatConversation
                from sqlalchemy import select

                _tracker = _ET(enrich_db, user_id=user_id)
                chapter = await enrich_db.scalar(select(ChatConversation.chapter_id).where(
                    ChatConversation.id == conversation_id, ChatConversation.user_id == user_id))
                await _tracker.track(
                    event_type=_EVT.AI_QUESTION_ASKED,
                    chapter_id=chapter,
                    dedupe_key=f"chat-turn:{conversation_id}:{turn_id}" if turn_id else None,
                    event_data={
                        "conversation_id": conversation_id,
                        "message_len": len(message),
                        "reply_len": len(full_reply),
                        "chat_mode": chat_mode,
                        **({"teaching_move": {k: teaching_move[k] for k in ("move", "concept_id", "basis_event_id")
                                               if k in teaching_move}} if teaching_move else {}),
                    },
                    session_id=str(conversation_id),
                )
                await enrich_db.commit()
            except Exception as e:
                await enrich_db.rollback()
                logger.warning("学习事件追踪失败: %s", safe_exception_summary(e))

            try:
                from app.services.learning_directives import parse_user_directives
                from app.services.learning_handoff_service import auto_sync_daily_handoff
                from app.services.handoff_refinement import apply_chat_instruction

                checkpoint = await auto_sync_daily_handoff(
                    enrich_db,
                    user_id,
                    conversation_id=conversation_id,
                    allow_llm=False,
                )
                parsed_directives = parse_user_directives(message)
                if checkpoint and any(
                    item.action == "cancel"
                    or (
                        item.action == "directive"
                        and item.kind != "long_term_candidate"
                        and not item.needs_clarification
                    )
                    for item in parsed_directives
                ):
                    await apply_chat_instruction(enrich_db, user_id, checkpoint, message)
                await enrich_db.commit()
            except Exception as e:
                await enrich_db.rollback()
                logger.debug("每日学习交接卡静默同步跳过: %s", safe_exception_summary(e))
        except Exception as exc:
            await enrich_db.rollback()
            logger.warning(
                "流式对话后处理失败，但核心消息已保存: conversation_id=%s user_id=%s err=%s",
                conversation_id,
                user_id,
                safe_exception_summary(exc),
            )


async def persist_streamed_chat_turn(
    *,
    body: Any,
    full_reply: str,
    user_id: int,
    sessionmaker=None,
    timeline: Optional[list[dict]] = None,
    consulted: Optional[dict] = None,
    teaching_move: dict | None = None,
    persist_once_fn: Optional[Callable[..., Awaitable[None]]] = None,
    sleep_fn: Optional[Callable[[float], Awaitable[Any]]] = None,
    enrich_fn: Optional[Callable[..., Awaitable[None]]] = None,
) -> Optional[asyncio.Task]:
    """Persist the recoverable part of a streamed chat turn before SSE success.

    Post-turn enrichment is detached from the stream and returned as a task:
    the client gets ``[DONE]`` without waiting for extra model calls, and a
    disconnect after the core save can no longer cancel memory extraction.
    """
    if not (body.conversation_id or body.study_session_id):
        return None

    if sessionmaker is None:
        from app.database import async_session_maker

        sessionmaker = async_session_maker

    persist_once = persist_once_fn or persist_streamed_chat_turn_once
    sleeper = sleep_fn or asyncio.sleep
    enricher = enrich_fn or enrich_streamed_chat_turn

    for attempt, delay in enumerate((0, *SQLITE_LOCK_RETRY_DELAYS), start=1):
        if delay:
            await sleeper(delay)
        try:
            persist_kwargs: dict[str, Any] = {
                "body": body,
                "full_reply": full_reply,
                "user_id": user_id,
                "sessionmaker": sessionmaker,
                "timeline": timeline,
            }
            if consulted is not None:
                persist_kwargs["consulted"] = consulted
            await persist_once(**persist_kwargs)
            break
        except Exception as exc:
            if is_sqlite_database_locked(exc) and attempt <= len(SQLITE_LOCK_RETRY_DELAYS):
                logger.warning(
                    "流式对话核心消息保存遇到 SQLite 写锁，准备重试: attempt=%s conversation_id=%s study_session_id=%s user_id=%s",
                    attempt,
                    body.conversation_id,
                    body.study_session_id,
                    user_id,
                )
                continue
            logger.warning(
                "流式对话核心消息保存失败: conversation_id=%s study_session_id=%s user_id=%s err=%s",
                body.conversation_id,
                body.study_session_id,
                user_id,
                safe_exception_summary(exc),
            )
            raise

    if not body.conversation_id:
        return None

    # Capture plain values only: the request body may hold base64 images.
    conversation_id = int(body.conversation_id)
    message = body.message
    chat_mode = body.chat_mode or "normal"
    return chat_turn_enrichment_runner.submit(
        ("conversation", int(user_id), conversation_id),
        lambda: enricher(
            conversation_id=conversation_id,
            message=message,
            full_reply=full_reply,
            chat_mode=chat_mode,
            turn_id=str(body.turn_id),
            user_id=int(user_id),
            sessionmaker=sessionmaker,
            **({"teaching_move": teaching_move} if teaching_move else {}),
        ),
    )
