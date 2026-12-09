"""Phase 4 T4.1: Concept lineage bar, two-step variant review, and honest mastery state.

Provides:
  1. ``build_concept_lineage`` — resolves prerequisites -> current -> downstream/confusable
     concepts with 1-sentence relation explanations (SQL ConceptGraph first, graceful
     fallback to chapter outline + ChapterLearningState so every review task has lineage).
  2. ``build_two_step_variant_review`` — generates:
       - Step 1: Lineage recall prompt ("先用一句话说清它和前置/易混概念的区别或联系")
       - Step 2: Fresh scenario-shifted variant question (never repeating original wording
         verbatim), with an explicit hint so the learner can opt into hints honestly.
  3. ``evaluate_honest_review_outcome`` — enforces strict honesty:
       - ``used_hint=True`` NEVER promotes to ``independent_mastered`` (caps at
         ``assisted_correct`` / "提示后答对" and keeps a 48h independent follow-up retest).
       - ``used_hint=False`` + ``quality >= 4`` upgrades to ``independent_mastered`` ("已独立掌握").
       - Otherwise marks ``pending_independent_retest`` ("待 48h 独立复测").
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Optional

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.i18n import language_instruction, user_locale
from app.models.concept import Concept, ConceptEdge, ConceptLink
from app.models.material import Chapter, ChapterLearningState, Material
from app.models.question import Question, ReviewSchedule, WrongQuestion
from app.utils.error_safety import safe_exception_summary
from app.utils.prompt_safety import wrap_untrusted_context

logger = logging.getLogger(__name__)


def evaluate_honest_review_outcome(
    *,
    quality: int,
    used_hint: bool = False,
) -> dict[str, Any]:
    """Map (quality, used_hint) to honest mastery status without inflated percentages."""
    q = max(0, min(5, int(quality)))
    if used_hint:
        if q >= 3:
            return {
                "honest_status": "assisted_correct",
                "honest_status_label": "提示后答对",
                "mastery_status": "partial",
                "force_48h_retest": True,
                "effective_quality": min(q, 3),
            }
        return {
            "honest_status": "pending_independent_retest",
            "honest_status_label": "待 48h 独立复测",
            "mastery_status": "not_mastered",
            "force_48h_retest": True,
            "effective_quality": min(q, 2),
        }

    if q >= 4:
        return {
            "honest_status": "independent_mastered",
            "honest_status_label": "已独立掌握",
            "mastery_status": "mastered",
            "force_48h_retest": False,
            "effective_quality": q,
        }
    return {
        "honest_status": "pending_independent_retest",
        "honest_status_label": "待 48h 独立复测",
        "mastery_status": "partial" if q == 3 else "not_mastered",
        "force_48h_retest": True,
        "effective_quality": q,
    }


def honest_status_for_wrong_question(wq: WrongQuestion | None) -> tuple[str, str]:
    if wq is None:
        return ("pending_independent_retest", "待 48h 独立复测")
    ms = (wq.mastery_status or "").strip()
    if ms == "mastered":
        return ("independent_mastered", "已独立掌握")
    if ms == "partial":
        return ("assisted_correct", "提示后答对")
    return ("pending_independent_retest", "待 48h 独立复测")


async def _resolve_primary_concept(
    db: AsyncSession,
    *,
    user_id: int,
    concept_id: int | None = None,
    chapter_id: int | None = None,
    knowledge_point: str | None = None,
) -> Concept | None:
    if concept_id is not None:
        concept = await db.scalar(
            select(Concept).where(Concept.id == int(concept_id), Concept.user_id == int(user_id))
        )
        if concept is not None:
            return concept

    kp = (knowledge_point or "").strip()
    if kp:
        exact = await db.scalar(
            select(Concept).where(
                Concept.user_id == int(user_id),
                or_(Concept.name == kp, Concept.name_normalized == kp.lower()),
            )
        )
        if exact is not None:
            return exact

    if chapter_id is not None:
        linked = await db.scalar(
            select(Concept)
            .join(ConceptLink, ConceptLink.concept_id == Concept.id)
            .where(
                Concept.user_id == int(user_id),
                ConceptLink.user_id == int(user_id),
                ConceptLink.target_type == "chapter",
                ConceptLink.target_id == int(chapter_id),
            )
            .order_by(ConceptLink.id.asc())
            .limit(1)
        )
        if linked is not None:
            return linked

    return None


async def build_concept_lineage(
    db: AsyncSession,
    *,
    user_id: int,
    concept_id: int | None = None,
    chapter_id: int | None = None,
    knowledge_point: str | None = None,
    content_fallback: str | None = None,
) -> dict[str, Any]:
    """Return upstream prerequisites, current focus node, and downstream/confusable nodes."""
    chapter: Chapter | None = None
    if chapter_id is not None:
        chapter = await db.scalar(
            select(Chapter)
            .join(Material, Chapter.material_id == Material.id)
            .where(Chapter.id == int(chapter_id), Material.user_id == int(user_id))
        )

    primary = await _resolve_primary_concept(
        db,
        user_id=user_id,
        concept_id=concept_id,
        chapter_id=chapter_id,
        knowledge_point=knowledge_point,
    )

    current_name = (
        primary.name
        if primary is not None
        else ((knowledge_point or "").strip() or (chapter.title if chapter else "") or (content_fallback or "")[:40] or "核心知识点")
    )
    current_desc = (
        (primary.description or "").strip()
        if primary is not None
        else f"位于「{chapter.title}」中的核心理解节点" if chapter else "当前正在复测的核心知识点"
    )

    prerequisites: list[dict[str, Any]] = []
    related_or_next: list[dict[str, Any]] = []
    seen_pre: set[str] = set()
    seen_rel: set[str] = set()

    if primary is not None:
        edges = list(
            (
                await db.scalars(
                    select(ConceptEdge).where(
                        ConceptEdge.user_id == int(user_id),
                        or_(
                            ConceptEdge.from_concept_id == primary.id,
                            ConceptEdge.to_concept_id == primary.id,
                        ),
                    )
                )
            ).all()
        )
        neighbor_ids = {
            int(e.from_concept_id) if int(e.to_concept_id) == int(primary.id) else int(e.to_concept_id)
            for e in edges
        }
        neighbor_map: dict[int, Concept] = {}
        if neighbor_ids:
            neighbors = list(
                (
                    await db.scalars(
                        select(Concept).where(
                            Concept.user_id == int(user_id),
                            Concept.id.in_(neighbor_ids),
                        )
                    )
                ).all()
            )
            neighbor_map = {int(c.id): c for c in neighbors}

        for edge in edges:
            if edge.edge_type == "prerequisite_of" and int(edge.to_concept_id) == int(primary.id):
                pre = neighbor_map.get(int(edge.from_concept_id))
                if pre and pre.name not in seen_pre and pre.id != primary.id:
                    seen_pre.add(pre.name)
                    pre_desc = (pre.description or "").strip()[:140]
                    hint = (
                        f"「{pre.name}」是理解「{current_name}」的前置基础：{pre_desc}"
                        if pre_desc
                        else f"「{pre.name}」是理解「{current_name}」的前置基础，决定了它的成立条件或机制来源。"
                    )
                    prerequisites.append(
                        {
                            "id": int(pre.id),
                            "name": pre.name,
                            "relation_type": "prerequisite",
                            "relation_hint": hint,
                        }
                    )
            elif edge.edge_type == "prerequisite_of" and int(edge.from_concept_id) == int(primary.id):
                nxt = neighbor_map.get(int(edge.to_concept_id))
                if nxt and nxt.name not in seen_rel and nxt.id != primary.id:
                    seen_rel.add(nxt.name)
                    nxt_desc = (nxt.description or "").strip()[:140]
                    hint = (
                        f"掌握「{current_name}」后延伸到下游概念「{nxt.name}」：{nxt_desc}"
                        if nxt_desc
                        else f"掌握「{current_name}」之后，才能顺利迁移到下游概念「{nxt.name}」。"
                    )
                    related_or_next.append(
                        {
                            "id": int(nxt.id),
                            "name": nxt.name,
                            "relation_type": "next",
                            "relation_hint": hint,
                        }
                    )
            else:
                other_id = (
                    int(edge.from_concept_id)
                    if int(edge.to_concept_id) == int(primary.id)
                    else int(edge.to_concept_id)
                )
                other = neighbor_map.get(other_id)
                if other and other.name not in seen_rel and other.id != primary.id:
                    seen_rel.add(other.name)
                    other_desc = (other.description or "").strip()[:140]
                    hint = (
                        f"「{other.name}」与「{current_name}」关联/易混：{other_desc}"
                        if other_desc
                        else f"「{other.name}」与「{current_name}」属于同组关联/易混概念，注意区分适用边界。"
                    )
                    related_or_next.append(
                        {
                            "id": int(other.id),
                            "name": other.name,
                            "relation_type": "related",
                            "relation_hint": hint,
                        }
                    )

    # Graceful fallback from chapter siblings & ChapterLearningState when concept graph edges are sparse
    if chapter is not None and (not prerequisites or not related_or_next):
        siblings = list(
            (
                await db.scalars(
                    select(Chapter)
                    .where(Chapter.material_id == chapter.material_id)
                    .order_by(Chapter.order_index.asc(), Chapter.id.asc())
                )
            ).all()
        )
        idx = next((i for i, ch in enumerate(siblings) if ch.id == chapter.id), -1)
        if not prerequisites and idx > 0:
            prev_ch = siblings[idx - 1]
            if prev_ch.title and prev_ch.title != current_name:
                prerequisites.append(
                    {
                        "id": None,
                        "name": prev_ch.title[:48],
                        "relation_type": "prerequisite",
                        "relation_hint": f"前置章节「{prev_ch.title}」为本章「{current_name}」提供了铺垫背景与基础定义。",
                    }
                )
        if not related_or_next and idx >= 0 and idx + 1 < len(siblings):
            next_ch = siblings[idx + 1]
            if next_ch.title and next_ch.title != current_name:
                related_or_next.append(
                    {
                        "id": None,
                        "name": next_ch.title[:48],
                        "relation_type": "next",
                        "relation_hint": f"后续章节「{next_ch.title}」会继续延伸「{current_name}」的应用与边界。",
                    }
                )

        # Pull unresolved confusions from Phase 3 ChapterLearningState as confusable anchors
        state = await db.scalar(
            select(ChapterLearningState).where(
                ChapterLearningState.user_id == int(user_id),
                ChapterLearningState.chapter_id == chapter.id,
            )
        )
        if state and isinstance(state.unresolved_confusions, list):
            for entry in state.unresolved_confusions[:2]:
                topic = str(entry.get("topic") or "").strip() if isinstance(entry, dict) else ""
                if topic and topic != current_name and topic not in seen_rel:
                    seen_rel.add(topic)
                    related_or_next.append(
                        {
                            "id": None,
                            "name": topic[:48],
                            "relation_type": "related",
                            "relation_hint": f"你在上次学习本章时对「{topic}」存在易混点，复测时重点厘清它与「{current_name}」的边界。",
                        }
                    )

    pre_label = prerequisites[0]["name"] if prerequisites else None
    rel_label = related_or_next[0]["name"] if related_or_next else None
    if pre_label and rel_label:
        lineage_prompt = f"先用一句话说清：「{current_name}」为什么建立在「{pre_label}」之上，以及它和「{rel_label}」的关键区别是什么？"
    elif pre_label:
        lineage_prompt = f"先用一句话说清：「{current_name}」依赖前置概念「{pre_label}」的哪一点？"
    elif rel_label:
        lineage_prompt = f"先用一句话说清：「{current_name}」和关联/易混概念「{rel_label}」有什么联系或边界区别？"
    else:
        lineage_prompt = f"先用一句话说清：「{current_name}」在整章知识脉络里扮演什么角色，容易和什么概念搞混？"

    return {
        "current": {
            "id": int(primary.id) if primary else None,
            "name": current_name,
            "description": current_desc,
        },
        "prerequisites": prerequisites[:3],
        "related_or_next": related_or_next[:3],
        "lineage_prompt": lineage_prompt,
    }


def _fallback_variant_question(
    *,
    original_question: str,
    knowledge_point: str,
    answer: str | None,
    explanation: str | None,
    chapter_title: str | None,
) -> dict[str, Any]:
    """Deterministic scenario-transfer variant that NEVER repeats the original prompt verbatim."""
    topic = (knowledge_point or chapter_title or "这个核心概念").strip()
    orig_excerpt = re.sub(r"\s+", " ", (original_question or "").strip())[:90]
    scenario_question = (
        f"【换情境迁移】假设你在新的真实项目或考题场景中遇到与「{topic}」相关的异常/决策问题"
        f"（不再照搬原题），请自己举一个新例子，说明你会先排查什么、核心判断依据是什么？"
    )
    if scenario_question.strip() == (original_question or "").strip():
        scenario_question = f"【新场景复测】请换一个不同于原题的例子，独立说明「{topic}」的判断边界与原因。"
    hint = (
        f"思路提示：回想「{topic}」成立的前置条件和最容易踩坑的直觉误区"
        + (f"（原题关键词：{orig_excerpt[:36]}…）" if orig_excerpt else "")
    )
    return {
        "id": 1,
        "type": "short_answer",
        "is_variant": True,
        "question": scenario_question,
        "options": None,
        "hint": hint,
        "reference_answer": (answer or "").strip() or f"能够不看提示说出「{topic}」的核心机制，并在新场景下给出正确判断与原因。",
        "explanation": (explanation or "").strip() or None,
        "original_question_excerpt": orig_excerpt,
    }


def _extract_json_obj(raw: str) -> dict[str, Any]:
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
        raise ValueError("expected JSON object")
    return parsed


async def build_two_step_variant_review(
    db: AsyncSession,
    *,
    user_id: int,
    task: ReviewSchedule,
    provider: Any = None,
) -> dict[str, Any]:
    """Generate two-step lineage + scenario-shifted variant review payload for question or chapter tasks."""
    locale = await user_locale(db, int(user_id))

    if task.item_type == "question":
        wq = await db.scalar(
            select(WrongQuestion).where(
                WrongQuestion.id == int(task.item_id),
                WrongQuestion.user_id == int(user_id),
                WrongQuestion.retracted_at.is_(None),
            )
        )
        if wq is None:
            raise LookupError("错题不存在")
        question = await db.scalar(
            select(Question).where(Question.id == wq.question_id, Question.user_id == int(user_id))
        )
        chapter = (
            await db.scalar(select(Chapter).where(Chapter.id == question.chapter_id))
            if question and question.chapter_id
            else None
        )
        lineage = await build_concept_lineage(
            db,
            user_id=user_id,
            concept_id=wq.concept_id,
            chapter_id=question.chapter_id if question else None,
            knowledge_point=wq.knowledge_point,
            content_fallback=question.content if question else None,
        )
        original_text = (question.content if question else "") or ""
        kp = (wq.knowledge_point or lineage["current"]["name"] or "核心知识点").strip()

        variant = _fallback_variant_question(
            original_question=original_text,
            knowledge_point=kp,
            answer=question.answer if question else None,
            explanation=question.explanation if question else None,
            chapter_title=chapter.title if chapter else None,
        )

        # Try LLM to craft a rich concrete scenario-shifted variant (non-fatal fallback)
        try:
            active_provider = provider
            if active_provider is None:
                from app.ai.factory import AIProviderFactory

                active_provider = await AIProviderFactory.create_provider(
                    db=db, scenario="review", user_id=int(user_id)
                )
            source_block = wrap_untrusted_context(
                "原始错题与概念",
                f"核心概念：{kp}\n原题：{original_text}\n原解析：{(question.explanation if question else '') or ''}",
                source=f"wrong_question:{wq.id}",
            )
            prompt = (
                "你是严谨的间隔复测出题教练。请基于下方原题背后的同一核心概念，出一道【换了全新具体情境的变式题】"
                "（严禁照搬原题题干或只换几个同义词，必须更换业务场景/案例/参数，检验学习者是否真正迁移掌握）。\n"
                f"{source_block}\n"
                "仅输出合法 JSON：\n"
                '{"question":"新情境变式题干","type":"choice|short_answer","options":["A. ...","B. ...","C. ..."],'
                '"correct_answer":"A（若是choice）","hint":"一条不直接剧透答案的启发式提示",'
                '"reference_answer":"标准核心结论与判断理由","explanation":"为什么这样判断"}'
            )
            raw_reply = await active_provider.chat(
                [{"role": "user", "content": prompt}],
                system_prompt=language_instruction(locale),
            )
            parsed = _extract_json_obj(str(raw_reply))
            cand_q = str(parsed.get("question") or "").strip()
            if cand_q and cand_q != original_text.strip():
                q_type = "choice" if parsed.get("type") == "choice" and isinstance(parsed.get("options"), list) and len(parsed.get("options")) >= 2 else "short_answer"
                variant = {
                    "id": 1,
                    "type": q_type,
                    "is_variant": True,
                    "question": cand_q,
                    "options": [str(o) for o in parsed.get("options", [])[:4]] if q_type == "choice" else None,
                    "correct_answer": str(parsed.get("correct_answer") or "").strip() or None,
                    "hint": str(parsed.get("hint") or variant["hint"]).strip(),
                    "reference_answer": str(parsed.get("reference_answer") or variant["reference_answer"]).strip(),
                    "explanation": str(parsed.get("explanation") or variant["explanation"] or "").strip() or None,
                    "original_question_excerpt": re.sub(r"\s+", " ", original_text.strip())[:90],
                }
        except Exception as exc:
            logger.debug("Variant question LLM generation fell back deterministically: %s", safe_exception_summary(exc))

        return {
            "item_type": "question",
            "concept_lineage": lineage,
            "lineage_step": {
                "prompt": lineage["lineage_prompt"],
                "current_concept": lineage["current"]["name"],
            },
            "variant_question": variant,
            "summary": [lineage["current"]["description"]],
            "questions": [variant],
        }

    # Chapter review task: enrich with concept_lineage + scenario-transfer variant questions
    chapter = await db.scalar(
        select(Chapter)
        .join(Material, Chapter.material_id == Material.id)
        .where(Chapter.id == int(task.item_id), Material.user_id == int(user_id))
    )
    if chapter is None:
        raise LookupError("章节不存在")

    lineage = await build_concept_lineage(
        db,
        user_id=user_id,
        chapter_id=chapter.id,
        knowledge_point=chapter.title,
        content_fallback=chapter.title,
    )

    chapter_block = wrap_untrusted_context(
        "章节内容",
        f"章节标题：{chapter.title}\n章节内容：\n{(chapter.content or '（无详细内容）')[:6000]}",
        source=f"chapter:{chapter.id}",
    )
    prompt = f"""你是一位专业的学习教练。用户正在进行「{chapter.title}」的跨日脉络+变式复测：

{chapter_block}

请生成：
1. 该章节的核心知识点脉络总结（3-4条，每条一句话）
2. 2-3道换情境变式检验题（不要死记硬背复述原文，优先换新场景检验迁移能力，每题带一条启发式 hint）

返回 JSON 格式：
{{
  "summary": ["知识点1", "知识点2", "知识点3"],
  "questions": [
    {{
      "id": 1,
      "type": "choice",
      "question": "新情境选择题题干",
      "options": ["A. 选项1", "B. 选项2", "C. 选项3", "D. 选项4"],
      "correct_answer": "A",
      "hint": "一条不剧透答案的思路提示"
    }},
    {{
      "id": 2,
      "type": "short_answer",
      "question": "新情境简答题题干",
      "hint": "一条不剧透答案的思路提示",
      "reference_answer": "参考答案"
    }}
  ]
}}"""

    try:
        active_provider = provider
        if active_provider is None:
            from app.ai.factory import AIProviderFactory

            active_provider = await AIProviderFactory.create_provider(
                db=db, scenario="review", user_id=int(user_id)
            )
        response = await active_provider.chat(
            [{"role": "user", "content": prompt}],
            system_prompt=language_instruction(locale),
        )
        data = _extract_json_obj(str(response))
        questions = data.get("questions") or []
        for idx, q in enumerate(questions, 1):
            if isinstance(q, dict):
                q.setdefault("id", idx)
                q.setdefault("is_variant", True)
                q.setdefault("hint", f"回想「{chapter.title}」的前置条件与常见误区再作答。")
        return {
            "item_type": "chapter",
            "concept_lineage": lineage,
            "lineage_step": {
                "prompt": lineage["lineage_prompt"],
                "current_concept": lineage["current"]["name"],
            },
            "variant_question": questions[0] if questions else None,
            "summary": data.get("summary") or [f"复习章节：{chapter.title}"],
            "questions": questions,
        }
    except Exception as exc:
        logger.warning("AI 章节变式复测内容生成降级: %s", safe_exception_summary(exc))
        fallback_q = _fallback_variant_question(
            original_question="",
            knowledge_point=chapter.title,
            answer=None,
            explanation=None,
            chapter_title=chapter.title,
        )
        return {
            "item_type": "chapter",
            "concept_lineage": lineage,
            "lineage_step": {
                "prompt": lineage["lineage_prompt"],
                "current_concept": lineage["current"]["name"],
            },
            "variant_question": fallback_q,
            "summary": [
                f"复习章节：{chapter.title}",
                lineage["lineage_prompt"],
                "尝试不看提示独立完成下方换情境变式题",
            ],
            "questions": [fallback_q],
        }
