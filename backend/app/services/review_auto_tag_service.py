"""AI 静默自动归类与打标服务（Anki 记忆卡 & 错题本）。

设计原则：
1. 默认静默归类：新建或沉淀的记忆卡 / 错题如果用户未手动填写分类与标签，
   在后台异步由 AI 结合用户现有 Concept / Chapter / Material 词表自动归类打标，
   绝不阻塞创建接口，也无需用户手动敲标签。
2. 手动锁定优先：一旦用户手动填写或修改过分类 / 知识点 / 错因 / 标签，
   `tags_source` 标记为 `"manual"`，后台任务绝不覆盖（除非用户主动触发重新归类）。
3. 优雅降级：未配置 AI Key 或上游调用失败时，自动降级为基于用户已有概念词表与
   关键词规则的确定性归类，绝不报错中断主流程。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from typing import Any, Iterable, Optional

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.ai.base import close_provider_safely
from app.ai.factory import AIProviderFactory
from app.database import async_session_maker
from app.models.anki import AnkiCard
from app.models.concept import Concept
from app.models.material import Chapter, Material
from app.models.question import Question, WrongQuestion
from app.services.concept_service import link_concept, upsert_concept
from app.utils.prompt_safety import wrap_untrusted_context
from app.utils.utc import utc_now_db

logger = logging.getLogger(__name__)

WRONG_QUESTION_ERROR_TYPES: tuple[str, ...] = (
    "概念混淆",
    "边界遗漏",
    "推导疏忽",
    "迁移卡壳",
    "记忆盲区",
)

_ERROR_TYPE_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("概念混淆", ("混淆", "区别", "误以为", "当成", "混为一谈", "分不清", "对比", "versus", "vs", "区分")),
    ("边界遗漏", ("边界", "前提", "条件", "遗漏", "忽略", "适用范围", "特例", "例外", "限制", "约束", "假设")),
    ("推导疏忽", ("推导", "计算", "步骤", "公式", "符号", "逻辑", "粗心", "少算", "漏步", "代数", "证明")),
    ("迁移卡壳", ("迁移", "场景", "应用", "实际", "落地", "变式", "综合", "举一反三", "不会用", "实战")),
    ("记忆盲区", ("忘记", "记不清", "想不起", "忘了", "背", "定义", "术语", "盲区", "没记住")),
)

_GENERIC_CHAPTER_NAMES = {"未分类", "默认资料", "Uncategorized", "Default Material", "系统自动创建章节"}
_SENTENCE_PUNCT_RE = re.compile(r"[。！？；?!\n]")
_SYSTEM_NOISE_TAGS = frozenset({"概念盲点", "自述薄弱"})
_MAX_TAG_CHARS = 16

_BACKGROUND_TASKS: set[asyncio.Task[Any]] = set()
BACKGROUND_AUTO_TAG_ENABLED = True


def _tag_key(text: Optional[str]) -> str:
    return re.sub(r"\s+", "", str(text or "")).strip().lstrip("#").lower()


def normalize_tag_list(
    raw: Any,
    *,
    max_tags: int = 4,
    exclude_category: Optional[str] = None,
    drop_noise: bool = True,
) -> list[str]:
    """清洗并去重标签列表，去除前导 #、句式碎片与分类重复项。"""
    if raw is None:
        return []
    parts: list[str] = []
    if isinstance(raw, str):
        parts = re.split(r"[,，;；/|\n]+", raw)
    elif isinstance(raw, Iterable):
        for item in raw:
            if isinstance(item, str):
                parts.extend(re.split(r"[,，;；]+", item))
    excluded_key = _tag_key(exclude_category)
    cleaned: list[str] = []
    seen: set[str] = set()
    for part in parts:
        token = re.sub(r"\s+", " ", part).strip().lstrip("#").strip(".,:;()（）[]【】\"'“”`…")
        token = re.sub(r"(?:\.{3,}|…+)$", "", token).strip()
        if not token or len(token) < 2:
            continue
        if _SENTENCE_PUNCT_RE.search(token):
            continue
        if len(token) > _MAX_TAG_CHARS:
            continue
        if drop_noise and token in _SYSTEM_NOISE_TAGS:
            continue
        key = _tag_key(token)
        if not key or (excluded_key and key == excluded_key) or key in seen:
            continue
        seen.add(key)
        cleaned.append(token)
        if len(cleaned) >= max_tags:
            break
    return cleaned


def join_tags(
    tags: Iterable[str],
    *,
    exclude_category: Optional[str] = None,
    drop_noise: bool = True,
) -> Optional[str]:
    cleaned = normalize_tag_list(
        list(tags),
        max_tags=5,
        exclude_category=exclude_category,
        drop_noise=drop_noise,
    )
    if not cleaned:
        return None
    joined = ",".join(cleaned)
    return joined[:255]


def sanitize_anki_tags_for_display(
    raw_tags: Optional[str],
    category: Optional[str] = None,
) -> Optional[str]:
    """展示/读写记忆卡标签时统一去 #、过滤长句噪音并剔除与分类同名的重复标签。"""
    return join_tags(
        normalize_tag_list(raw_tags, max_tags=5, exclude_category=category, drop_noise=True),
        exclude_category=category,
        drop_noise=True,
    )


def normalize_category(raw: Any) -> Optional[str]:
    text = re.sub(r"\s+", " ", str(raw or "")).strip().lstrip("#").strip(".,:;()（）[]【】\"'“”")
    if not text or len(text) < 2 or text in _GENERIC_CHAPTER_NAMES:
        return None
    return text[:80]


def normalize_error_type(raw: Any) -> Optional[str]:
    text = re.sub(r"\s+", " ", str(raw or "")).strip()
    if not text:
        return None
    for canonical in WRONG_QUESTION_ERROR_TYPES:
        if canonical in text:
            return canonical
    return text[:40]


def _extract_json_object(text: str) -> dict[str, Any]:
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
    start = raw.find("{")
    end = raw.rfind("}")
    if start >= 0 and end > start:
        raw = raw[start : end + 1]
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("AI 归类输出不是 JSON 对象")
    return parsed


async def _load_user_taxonomy(
    db: AsyncSession,
    user_id: int,
    *,
    chapter_id: Optional[int] = None,
) -> dict[str, Any]:
    """加载用户已有概念、资料与章节词表，保证标签体系收敛复用。"""
    concept_rows = (
        await db.execute(
            select(Concept.id, Concept.name)
            .where(Concept.user_id == user_id)
            .order_by(Concept.id.desc())
            .limit(60)
        )
    ).all()
    concepts = [(int(cid), str(name).strip()) for cid, name in concept_rows if str(name or "").strip()]

    material_rows = (
        await db.execute(
            select(Material.id, Material.title)
            .where(Material.user_id == user_id)
            .order_by(Material.id.desc())
            .limit(25)
        )
    ).all()
    materials = [
        str(title).strip()
        for _, title in material_rows
        if str(title or "").strip() and str(title).strip() not in _GENERIC_CHAPTER_NAMES
    ]

    chapter_title: Optional[str] = None
    material_title: Optional[str] = None
    if chapter_id is not None:
        ch_row = (
            await db.execute(
                select(Chapter.title, Material.title)
                .join(Material, Chapter.material_id == Material.id)
                .where(Chapter.id == chapter_id, Material.user_id == user_id)
            )
        ).first()
        if ch_row:
            if ch_row[0] and str(ch_row[0]).strip() not in _GENERIC_CHAPTER_NAMES:
                chapter_title = str(ch_row[0]).strip()
            if ch_row[1] and str(ch_row[1]).strip() not in _GENERIC_CHAPTER_NAMES:
                material_title = str(ch_row[1]).strip()

    category_rows = (
        await db.execute(
            select(AnkiCard.category)
            .where(AnkiCard.user_id == user_id, AnkiCard.category.is_not(None), AnkiCard.retracted_at.is_(None))
            .order_by(AnkiCard.id.desc())
            .limit(80)
        )
    ).all()
    existing_categories: list[str] = []
    seen_cats: set[str] = set()
    for (raw_cat,) in category_rows:
        norm_cat = normalize_category(raw_cat)
        if norm_cat and _tag_key(norm_cat) not in seen_cats:
            seen_cats.add(_tag_key(norm_cat))
            existing_categories.append(norm_cat)
            if len(existing_categories) >= 24:
                break

    return {
        "concepts": concepts,
        "concept_names": [name for _, name in concepts],
        "materials": materials,
        "existing_categories": existing_categories,
        "chapter_title": chapter_title,
        "material_title": material_title,
    }


def _match_taxonomy_terms(text: str, candidates: list[str], *, limit: int = 3) -> list[str]:
    haystack = (text or "").lower()
    if not haystack:
        return []
    hits: list[str] = []
    # Match longer terms first so "KV Cache 复用" beats "KV"
    for term in sorted(candidates, key=len, reverse=True):
        cleaned = term.strip()
        if len(cleaned) < 2:
            continue
        if cleaned.lower() in haystack and cleaned not in hits:
            hits.append(cleaned)
            if len(hits) >= limit:
                break
    return hits


def _infer_error_type_heuristic(text: str) -> str:
    lowered = (text or "").lower()
    for error_type, keywords in _ERROR_TYPE_RULES:
        if any(kw in lowered for kw in keywords):
            return error_type
    return "记忆盲区"


def _heuristic_classify_anki(
    card: AnkiCard,
    taxonomy: dict[str, Any],
) -> dict[str, Any]:
    corpus = "\n".join(filter(None, [card.front, card.back, card.note or ""]))
    existing_tags = normalize_tag_list(card.tags, drop_noise=True)
    matched_categories = _match_taxonomy_terms(corpus, taxonomy.get("existing_categories", []), limit=1)
    matched_concepts = _match_taxonomy_terms(corpus, taxonomy["concept_names"], limit=3)
    matched_materials = _match_taxonomy_terms(corpus, taxonomy["materials"], limit=1)

    category = (
        normalize_category(card.category)
        or (normalize_category(matched_categories[0]) if matched_categories else None)
        or normalize_category(taxonomy.get("material_title"))
        or normalize_category(taxonomy.get("chapter_title"))
        or (normalize_category(matched_materials[0]) if matched_materials else None)
        or (normalize_category(matched_concepts[0]) if matched_concepts else None)
        or (normalize_category(existing_tags[0]) if existing_tags else None)
    )

    tags: list[str] = []
    for item in [*existing_tags, *matched_concepts]:
        if item not in tags:
            tags.append(item)
    if not tags and taxonomy.get("chapter_title"):
        tags.append(str(taxonomy["chapter_title"])[:_MAX_TAG_CHARS])

    return {
        "category": category,
        "tags": normalize_tag_list(tags, max_tags=3, exclude_category=category, drop_noise=True),
        "matched_concept": matched_concepts[0] if matched_concepts else None,
        "via": "heuristic",
    }


def _heuristic_classify_wrong_question(
    wq: WrongQuestion,
    question: Optional[Question],
    taxonomy: dict[str, Any],
) -> dict[str, Any]:
    corpus = "\n".join(
        filter(
            None,
            [
                question.content if question else "",
                question.answer if question else "",
                question.explanation if question else "",
                wq.knowledge_point or "",
            ],
        )
    )
    matched_concepts = _match_taxonomy_terms(corpus, taxonomy["concept_names"], limit=3)
    knowledge_point = (
        normalize_category(wq.knowledge_point)
        or (matched_concepts[0][:100] if matched_concepts else None)
        or (str(taxonomy["chapter_title"])[:100] if taxonomy.get("chapter_title") else None)
    )
    error_type = normalize_error_type(wq.error_type) or _infer_error_type_heuristic(corpus)
    existing_tags = normalize_tag_list(wq.tags)
    tags: list[str] = []
    for candidate in [*existing_tags, knowledge_point or "", *matched_concepts]:
        if candidate and candidate not in tags:
            tags.append(candidate)
    if taxonomy.get("material_title") and len(tags) < 3:
        tags.append(str(taxonomy["material_title"])[:24])

    return {
        "knowledge_point": knowledge_point,
        "error_type": error_type,
        "tags": normalize_tag_list(tags, max_tags=4),
        "matched_concept": matched_concepts[0] if matched_concepts else knowledge_point,
        "via": "heuristic",
    }


async def _create_classifier_provider(db: AsyncSession, user_id: int):
    for scenario in ("note_metadata", "chat_main"):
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


async def _llm_classify_anki(
    db: AsyncSession,
    user_id: int,
    card: AnkiCard,
    taxonomy: dict[str, Any],
) -> Optional[dict[str, Any]]:
    provider = await _create_classifier_provider(db, user_id)
    if provider is None:
        return None
    try:
        taxonomy_hint = {
            "existing_categories": taxonomy.get("existing_categories", [])[:20],
            "existing_concepts": taxonomy["concept_names"][:35],
            "materials": taxonomy["materials"][:15],
            "chapter_title": taxonomy.get("chapter_title"),
            "material_title": taxonomy.get("material_title"),
        }
        user_payload = wrap_untrusted_context(
            "anki_card",
            json.dumps(
                {
                    "front": (card.front or "")[:800],
                    "back": (card.back or "")[:1200],
                    "note": (card.note or "")[:300],
                    "existing_tags": normalize_tag_list(card.tags, drop_noise=True),
                    "user_taxonomy": taxonomy_hint,
                },
                ensure_ascii=False,
            ),
        )
        system_prompt = (
            "你是学习知识库自动归类助手。请根据记忆卡正反面内容，输出严格 JSON 对象，不要附加任何解释或 Markdown。\n"
            "要求：\n"
            "1. category: 1个宽泛稳定的大类主题名（2-10字，不含#号）。强烈优先复用 user_taxonomy.existing_categories 中语义相近的已有大类（例如“上下文压缩/上下文管理”应归入已有的“上下文工程”），其次复用 material_title/chapter_title，严禁制造近义碎片分类。\n"
            "2. tags: 1到3个精准子知识点标签数组（每个2-12字，不含#号，严禁把完整句子/问题/“概念盲点”作为标签，且不能与 category 重复）。优先复用 existing_concepts 里语义一致的已有概念名。\n"
            "3. matched_concept: 如果命中核心知识点概念，给出规范概念名（2-20字），否则为 null。\n"
            '输出格式：{"category": "...", "tags": ["...", "..."], "matched_concept": "..."}'
        )
        raw = await provider.chat(
            messages=[{"role": "user", "content": user_payload}],
            system_prompt=system_prompt,
            temperature=0.1,
        )
        parsed = _extract_json_object(raw)
        category = normalize_category(parsed.get("category"))
        tags = normalize_tag_list(parsed.get("tags"), max_tags=3, exclude_category=category, drop_noise=True)
        matched_concept = normalize_category(parsed.get("matched_concept"))
        if not category and not tags:
            return None
        return {
            "category": category,
            "tags": tags,
            "matched_concept": matched_concept,
            "via": "llm",
        }
    except Exception as exc:
        logger.debug("AI auto-tag Anki card #%s fell back to heuristic: %s", card.id, exc)
        return None
    finally:
        await close_provider_safely(provider)


async def _llm_classify_wrong_question(
    db: AsyncSession,
    user_id: int,
    wq: WrongQuestion,
    question: Optional[Question],
    taxonomy: dict[str, Any],
) -> Optional[dict[str, Any]]:
    provider = await _create_classifier_provider(db, user_id)
    if provider is None:
        return None
    try:
        taxonomy_hint = {
            "existing_concepts": taxonomy["concept_names"][:35],
            "materials": taxonomy["materials"][:15],
            "chapter_title": taxonomy.get("chapter_title"),
            "material_title": taxonomy.get("material_title"),
        }
        user_payload = wrap_untrusted_context(
            "wrong_question",
            json.dumps(
                {
                    "question": (question.content if question else "")[:1000],
                    "answer": (question.answer if question else "")[:800],
                    "explanation": (question.explanation if question else "")[:800],
                    "existing_knowledge_point": wq.knowledge_point or "",
                    "user_taxonomy": taxonomy_hint,
                },
                ensure_ascii=False,
            ),
        )
        system_prompt = (
            "你是学习错题自动归因与知识点归类助手。请根据题目、答案与解析，输出严格 JSON 对象，不要附加解释。\n"
            "要求：\n"
            "1. knowledge_point: 1个精准核心知识点名称（2-16字），优先复用 existing_concepts 中语义相同的已有概念名。\n"
            f"2. error_type: 从以下标准错因中选最贴切的一个：{', '.join(WRONG_QUESTION_ERROR_TYPES)}。\n"
            "3. tags: 1到3个简洁知识点/主题标签（不含#号，每个2-12字），便于错题筛选。\n"
            "4. matched_concept: 对应的核心概念名（2-20字），可与 knowledge_point 一致。\n"
            '输出格式：{"knowledge_point": "...", "error_type": "概念混淆", "tags": ["...", "..."], "matched_concept": "..."}'
        )
        raw = await provider.chat(
            messages=[{"role": "user", "content": user_payload}],
            system_prompt=system_prompt,
            temperature=0.1,
        )
        parsed = _extract_json_object(raw)
        kp = normalize_category(parsed.get("knowledge_point"))
        error_type = normalize_error_type(parsed.get("error_type"))
        tags = normalize_tag_list(parsed.get("tags"), max_tags=4)
        matched_concept = normalize_category(parsed.get("matched_concept")) or kp
        if not kp and not error_type and not tags:
            return None
        return {
            "knowledge_point": kp[:100] if kp else None,
            "error_type": error_type or "记忆盲区",
            "tags": tags,
            "matched_concept": matched_concept,
            "via": "llm",
        }
    except Exception as exc:
        logger.debug("AI auto-tag WrongQuestion #%s fell back to heuristic: %s", wq.id, exc)
        return None
    finally:
        await close_provider_safely(provider)


async def classify_anki_card(
    db: AsyncSession,
    user_id: int,
    card: AnkiCard,
    *,
    force: bool = False,
    allow_llm: bool = True,
) -> dict[str, Any]:
    """静默为单张 Anki 记忆卡归类并打标。"""
    if not force and getattr(card, "tags_source", "auto") == "manual":
        return {"updated": False, "skipped": True, "reason": "manual_locked", "via": "none"}

    taxonomy = await _load_user_taxonomy(db, user_id, chapter_id=card.chapter_id)
    result: Optional[dict[str, Any]] = None
    if allow_llm:
        result = await _llm_classify_anki(db, user_id, card, taxonomy)
    if result is None:
        result = _heuristic_classify_anki(card, taxonomy)

    changed = False
    new_category = result.get("category")
    if new_category and (force or not card.category):
        card.category = new_category[:80]
        changed = True

    effective_category = card.category
    merged_tags = normalize_tag_list(
        result.get("tags")
        if force
        else [*(result.get("tags") or []), *normalize_tag_list(card.tags, exclude_category=effective_category, drop_noise=True)],
        max_tags=3,
        exclude_category=effective_category,
        drop_noise=True,
    )
    joined = join_tags(merged_tags, exclude_category=effective_category, drop_noise=True)
    if joined != card.tags:
        card.tags = joined
        changed = True

    concept_name = result.get("matched_concept") or (merged_tags[0] if merged_tags else None)
    if card.concept_id is None and concept_name:
        try:
            concept = await upsert_concept(
                db,
                user_id,
                concept_name,
                source="anki_auto_tag",
                review_status="confirmed",
            )
            if concept is not None:
                card.concept_id = int(concept.id)
                await link_concept(db, user_id, int(concept.id), "anki_card", int(card.id), link_type="drills")
                changed = True
        except Exception as exc:
            logger.debug("Auto-tag concept link skipped for AnkiCard #%s: %s", card.id, exc)

    card.tags_source = "auto"
    if result.get("via") == "llm" or changed or card.tags or card.category:
        card.ai_classified_at = utc_now_db()

    await db.flush()
    return {
        "updated": changed,
        "skipped": False,
        "via": result.get("via", "heuristic"),
        "category": card.category,
        "tags": card.tags,
        "concept_id": card.concept_id,
    }


async def classify_wrong_question(
    db: AsyncSession,
    user_id: int,
    wq: WrongQuestion,
    *,
    force: bool = False,
    allow_llm: bool = True,
) -> dict[str, Any]:
    """静默为单道错题归类知识点、错因类型与标签。"""
    if not force and getattr(wq, "tags_source", "auto") == "manual":
        return {"updated": False, "skipped": True, "reason": "manual_locked", "via": "none"}

    question = wq.__dict__.get("question")
    if question is None and wq.question_id is not None:
        question = await db.scalar(select(Question).where(Question.id == wq.question_id))

    chapter_id = question.chapter_id if question is not None else None
    taxonomy = await _load_user_taxonomy(db, user_id, chapter_id=chapter_id)
    result: Optional[dict[str, Any]] = None
    if allow_llm:
        result = await _llm_classify_wrong_question(db, user_id, wq, question, taxonomy)
    if result is None:
        result = _heuristic_classify_wrong_question(wq, question, taxonomy)

    changed = False
    new_kp = result.get("knowledge_point")
    if new_kp and (force or not (wq.knowledge_point or "").strip()):
        wq.knowledge_point = str(new_kp)[:100]
        changed = True

    new_error_type = normalize_error_type(result.get("error_type"))
    if new_error_type and (force or not (wq.error_type or "").strip()):
        wq.error_type = new_error_type
        changed = True

    raw_tag_seed = result.get("tags") or []
    if wq.knowledge_point and wq.knowledge_point not in raw_tag_seed:
        raw_tag_seed = [wq.knowledge_point, *raw_tag_seed]
    merged_tags = normalize_tag_list(
        raw_tag_seed if force else [*normalize_tag_list(wq.tags), *raw_tag_seed],
        max_tags=4,
    )
    joined = join_tags(merged_tags)
    if joined and joined != wq.tags:
        wq.tags = joined
        changed = True

    concept_name = result.get("matched_concept") or wq.knowledge_point
    if wq.concept_id is None and concept_name:
        try:
            concept = await upsert_concept(
                db,
                user_id,
                concept_name,
                source="wrong_question_auto_tag",
                review_status="confirmed",
            )
            if concept is not None:
                wq.concept_id = int(concept.id)
                await link_concept(db, user_id, int(concept.id), "wrong_question", int(wq.id), link_type="tests")
                if chapter_id is not None:
                    await link_concept(db, user_id, int(concept.id), "chapter", int(chapter_id), link_type="tests")
                changed = True
        except Exception as exc:
            logger.debug("Auto-tag concept link skipped for WrongQuestion #%s: %s", wq.id, exc)

    wq.tags_source = "auto"
    if result.get("via") == "llm" or changed or wq.knowledge_point or wq.error_type or wq.tags:
        wq.ai_classified_at = utc_now_db()

    await db.flush()
    return {
        "updated": changed,
        "skipped": False,
        "via": result.get("via", "heuristic"),
        "knowledge_point": wq.knowledge_point,
        "error_type": wq.error_type,
        "tags": wq.tags,
        "concept_id": wq.concept_id,
    }


async def backfill_unclassified_anki_cards(
    db: AsyncSession,
    user_id: int,
    *,
    limit: int = 25,
    allow_llm: bool = True,
) -> dict[str, Any]:
    """批量补全尚未分类或未打标的自动模式 Anki 卡片（绝不覆盖 manual 锁定卡）。"""
    rows = list(
        (
            await db.execute(
                select(AnkiCard)
                .where(
                    AnkiCard.user_id == user_id,
                    AnkiCard.retracted_at.is_(None),
                    or_(AnkiCard.tags_source.is_(None), AnkiCard.tags_source != "manual"),
                    or_(
                        AnkiCard.category.is_(None),
                        AnkiCard.category == "",
                        AnkiCard.ai_classified_at.is_(None),
                    ),
                )
                .order_by(AnkiCard.id.desc())
                .limit(limit)
            )
        ).scalars().all()
    )
    updated_cards: list[AnkiCard] = []
    for card in rows:
        res = await classify_anki_card(db, user_id, card, force=False, allow_llm=allow_llm)
        if res.get("updated"):
            updated_cards.append(card)
    return {
        "processed": len(rows),
        "updated": len(updated_cards),
        "cards": rows,
    }


async def backfill_unclassified_wrong_questions(
    db: AsyncSession,
    user_id: int,
    *,
    limit: int = 25,
    allow_llm: bool = True,
) -> dict[str, Any]:
    """批量补全尚未归类的自动模式错题（绝不覆盖 manual 锁定错题）。"""
    rows = list(
        (
            await db.execute(
                select(WrongQuestion)
                .options(selectinload(WrongQuestion.question).selectinload(Question.chapter))
                .where(
                    WrongQuestion.user_id == user_id,
                    WrongQuestion.retracted_at.is_(None),
                    or_(WrongQuestion.tags_source.is_(None), WrongQuestion.tags_source != "manual"),
                    or_(
                        WrongQuestion.knowledge_point.is_(None),
                        WrongQuestion.knowledge_point == "",
                        WrongQuestion.error_type.is_(None),
                        WrongQuestion.error_type == "",
                        WrongQuestion.tags.is_(None),
                        WrongQuestion.tags == "",
                        WrongQuestion.ai_classified_at.is_(None),
                    ),
                )
                .order_by(WrongQuestion.id.desc())
                .limit(limit)
            )
        ).scalars().all()
    )
    updated_items: list[WrongQuestion] = []
    for wq in rows:
        res = await classify_wrong_question(db, user_id, wq, force=False, allow_llm=allow_llm)
        if res.get("updated"):
            updated_items.append(wq)
    return {
        "processed": len(rows),
        "updated": len(updated_items),
        "items": rows,
    }


async def _run_anki_auto_tag_task(card_id: int, user_id: int) -> None:
    try:
        for delay in (0.25, 0.5, 1.0):
            await asyncio.sleep(delay)
            async with async_session_maker() as db:
                card = await db.scalar(
                    select(AnkiCard).where(AnkiCard.id == card_id, AnkiCard.user_id == user_id)
                )
                if card is None:
                    continue
                if card.retracted_at is not None:
                    return
                await classify_anki_card(db, user_id, card, force=False, allow_llm=True)
                await db.commit()
                return
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning("Background AI auto-tag failed for AnkiCard #%s: %s", card_id, exc)


async def _run_wrong_question_auto_tag_task(wrong_question_id: int, user_id: int) -> None:
    try:
        for delay in (0.25, 0.5, 1.0):
            await asyncio.sleep(delay)
            async with async_session_maker() as db:
                wq = (
                    await db.execute(
                        select(WrongQuestion)
                        .options(selectinload(WrongQuestion.question).selectinload(Question.chapter))
                        .where(WrongQuestion.id == wrong_question_id, WrongQuestion.user_id == user_id)
                    )
                ).scalar_one_or_none()
                if wq is None:
                    continue
                if wq.retracted_at is not None:
                    return
                await classify_wrong_question(db, user_id, wq, force=False, allow_llm=True)
                await db.commit()
                return
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning("Background AI auto-tag failed for WrongQuestion #%s: %s", wrong_question_id, exc)


def _should_schedule_background() -> bool:
    if not BACKGROUND_AUTO_TAG_ENABLED:
        return False
    if os.getenv("PYTEST_CURRENT_TEST"):
        return False
    return True


def _track_task(coro) -> Optional[asyncio.Task[Any]]:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        coro.close()
        return None
    task = loop.create_task(coro)
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)
    return task


def schedule_anki_auto_tag(card_id: int, user_id: int) -> Optional[asyncio.Task[Any]]:
    """非阻塞调度 Anki 卡片后台静默归类。"""
    if not _should_schedule_background():
        return None
    return _track_task(_run_anki_auto_tag_task(int(card_id), int(user_id)))


def schedule_wrong_question_auto_tag(wrong_question_id: int, user_id: int) -> Optional[asyncio.Task[Any]]:
    """非阻塞调度错题后台静默归类。"""
    if not _should_schedule_background():
        return None
    return _track_task(_run_wrong_question_auto_tag_task(int(wrong_question_id), int(user_id)))
