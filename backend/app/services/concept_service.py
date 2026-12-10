"""概念图谱服务（决策 D2）：抽取、去重、挂接与邻域查询。

降级纪律：图谱构建失败不得阻塞资料上传/分析主流程（调用方需捕获异常）。
成本纪律：资料分析已产出的 key_points 直接入图（零额外 LLM 调用）；
带关系的深抽取走独立接口，每章一次 LLM 调用。
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.concept import Concept, ConceptAlias, ConceptEdge, ConceptLink, ConceptSourceEvidence
from app.models.learner_model import UserConceptState
from app.models.material import Chapter, Material
from app.models.question import WrongQuestion
from app.services.learner_model_service import ensure_concept_state
from app.utils.prompt_safety import wrap_untrusted_context

logger = logging.getLogger(__name__)

EDGE_TYPES = {"prerequisite_of", "part_of", "related_to", "example_of", "contradicts", "analogous_to"}
# Undirected relations: A–B and B–A are the same edge.
SYMMETRIC_EDGE_TYPES = {"related_to", "contradicts", "analogous_to"}
LINK_TYPES = {"covers", "explains", "tests", "drills"}
REVIEW_STATUSES = {"pending", "confirmed", "rejected"}
MAX_CONCEPTS_PER_CHAPTER = 15
MAX_NAME_LENGTH = 60


def _mastery_snapshot(
    concept: Concept,
    state: UserConceptState | None,
) -> tuple[float, str, str | None]:
    """Prefer derived learner state; retain one-release legacy read fallback."""
    if state is not None:
        return float(state.mastery_estimate), "user_concept_state", state.model_version
    return float(concept.mastery or 0.0), "legacy_compatibility", None


def normalize_concept_name(name: str) -> str:
    """概念名归一化：压缩空白、去首尾标点、拉丁字符统一小写。"""
    text = re.sub(r"\s+", " ", str(name or "")).strip()
    text = text.strip("，。；;、·:：\"'“”‘’()（）[]【】 ")
    return text.lower()[:MAX_NAME_LENGTH]


async def upsert_concept(
    db: AsyncSession,
    user_id: int,
    name: str,
    *,
    description: str | None = None,
    source: str = "extract",
    review_status: str = "confirmed",
) -> Concept | None:
    """按归一化名去重创建概念；名字为空返回 None。"""
    display = re.sub(r"\s+", " ", str(name or "")).strip()[:MAX_NAME_LENGTH]
    normalized = normalize_concept_name(display)
    if not normalized or len(normalized) < 2:
        return None

    result = await db.execute(
        select(Concept).where(Concept.user_id == user_id, Concept.name_normalized == normalized)
    )
    existing = result.scalar_one_or_none()
    if existing is None:
        existing = await db.scalar(
            select(Concept)
            .join(ConceptAlias, ConceptAlias.concept_id == Concept.id)
            .where(
                Concept.user_id == user_id,
                ConceptAlias.user_id == user_id,
                ConceptAlias.alias_normalized == normalized,
            )
        )
    if existing:
        if description and not existing.description:
            existing.description = description[:500]
            await db.flush()
            if settings.KNOWLEDGE_V2_ENABLED:
                from app.services.knowledge_projection_service import (
                    enqueue_knowledge_object_projection,
                )

                await enqueue_knowledge_object_projection(
                    db,
                    user_id=int(user_id),
                    object_type="concept",
                    object_id=int(existing.id),
                )
        return existing

    concept = Concept(
        user_id=user_id,
        name=display,
        name_normalized=normalized,
        description=(description or "")[:500] or None,
        source=source,
        review_status=(review_status if review_status in REVIEW_STATUSES else "pending"),
    )
    from app.services.cross_domain_transfer_service import annotate_concept_structure
    annotate_concept_structure(concept)
    db.add(concept)
    await db.flush()
    await ensure_concept_state(db, user_id, int(concept.id))
    if settings.KNOWLEDGE_V2_ENABLED:
        from app.services.knowledge_projection_service import enqueue_knowledge_object_projection

        await enqueue_knowledge_object_projection(
            db,
            user_id=int(user_id),
            object_type="concept",
            object_id=int(concept.id),
        )
    return concept


def edge_pair_clause(from_concept_id: int, to_concept_id: int, edge_type: str):
    """Match an edge between two concepts; undirected types match either direction."""
    clause = and_(ConceptEdge.from_concept_id == from_concept_id, ConceptEdge.to_concept_id == to_concept_id)
    if edge_type in SYMMETRIC_EDGE_TYPES:
        clause = or_(
            clause,
            and_(ConceptEdge.from_concept_id == to_concept_id, ConceptEdge.to_concept_id == from_concept_id),
        )
    return clause


async def creates_prerequisite_cycle(
    db: AsyncSession,
    user_id: int,
    from_concept_id: int,
    to_concept_id: int,
) -> bool:
    """Would a non-rejected prerequisite edge from → to close a cycle?

    The graph is intentionally SQL-native, bounded by each user's concepts,
    and never crosses tenants.
    """
    frontier = {int(to_concept_id)}
    visited: set[int] = set()
    while frontier:
        if int(from_concept_id) in frontier:
            return True
        visited.update(frontier)
        descendants = (
            await db.execute(
                select(ConceptEdge.to_concept_id).where(
                    ConceptEdge.user_id == user_id,
                    ConceptEdge.edge_type == "prerequisite_of",
                    ConceptEdge.review_status != "rejected",
                    ConceptEdge.from_concept_id.in_(frontier),
                )
            )
        ).scalars().all()
        frontier = {int(value) for value in descendants if int(value) not in visited}
    return False


async def add_edge(
    db: AsyncSession,
    user_id: int,
    from_concept_id: int,
    to_concept_id: int,
    edge_type: str,
    *,
    confidence: float = 0.6,
    source: str = "extract",
    review_status: str = "confirmed",
) -> bool:
    """添加概念关系边；重复或非法边返回 False。"""
    clean_type = "prerequisite_of" if edge_type == "prerequisite" else edge_type
    if clean_type not in EDGE_TYPES or from_concept_id == to_concept_id:
        return False
    owned_ids = set((
        await db.execute(
            select(Concept.id).where(
                Concept.user_id == user_id,
                Concept.id.in_([int(from_concept_id), int(to_concept_id)]),
            )
        )
    ).scalars().all())
    if owned_ids != {int(from_concept_id), int(to_concept_id)}:
        return False

    if clean_type == "prerequisite_of" and await creates_prerequisite_cycle(
        db, user_id, int(from_concept_id), int(to_concept_id)
    ):
        return False
    result = await db.execute(
        select(ConceptEdge.id).where(
            ConceptEdge.user_id == user_id,
            ConceptEdge.edge_type == clean_type,
            edge_pair_clause(int(from_concept_id), int(to_concept_id), clean_type),
        ).limit(1)
    )
    if result.first() is not None:
        return False
    db.add(
        ConceptEdge(
            user_id=user_id,
            from_concept_id=from_concept_id,
            to_concept_id=to_concept_id,
            edge_type=clean_type,
            confidence=max(0.0, min(1.0, float(confidence))),
            source=source,
            review_status=(review_status if review_status in REVIEW_STATUSES else "pending"),
        )
    )
    await db.flush()
    return True


async def link_concept(
    db: AsyncSession,
    user_id: int,
    concept_id: int,
    target_type: str,
    target_id: int,
    *,
    link_type: str = "covers",
) -> bool:
    """把既有实体挂接到概念；重复挂接返回 False。"""
    if link_type not in LINK_TYPES:
        return False
    if await db.scalar(select(Concept.id).where(Concept.id == concept_id, Concept.user_id == user_id)) is None:
        return False
    if target_type == "material" and await db.scalar(
        select(Material.id).where(Material.id == target_id, Material.user_id == user_id)
    ) is None:
        return False
    if target_type == "chapter" and await db.scalar(
        select(Chapter.id)
        .join(Material, Material.id == Chapter.material_id)
        .where(Chapter.id == target_id, Material.user_id == user_id)
    ) is None:
        return False
    result = await db.execute(
        select(ConceptLink.id).where(
            ConceptLink.user_id == user_id,
            ConceptLink.concept_id == concept_id,
            ConceptLink.target_type == target_type,
            ConceptLink.target_id == target_id,
        )
    )
    if result.scalar_one_or_none() is not None:
        return False
    db.add(
        ConceptLink(
            user_id=user_id,
            concept_id=concept_id,
            target_type=target_type,
            target_id=target_id,
            link_type=link_type,
        )
    )
    await db.flush()
    return True


async def ingest_structure_concepts(
    db: AsyncSession,
    user_id: int,
    material_id: int,
    structure_chapters: list[dict[str, Any]],
) -> int:
    """把资料分析产出的章节 key_points 直接入图（零额外 LLM 成本）。

    按章节标题匹配已入库的 Chapter 行，key_points 逐个 upsert 为概念并建立
    chapter COVERS concept 挂接。返回新建/挂接的概念数。
    """
    if settings.KNOWLEDGE_V2_ENABLED:
        # Stage 2 requires grounded Claim candidates. Generated key_points are
        # not copied into the canonical graph unless their quotes can be found
        # in a versioned Unit by the extraction pipeline.
        return 0
    owned_material = await db.scalar(
        select(Material.id).where(Material.id == material_id, Material.user_id == user_id)
    )
    if owned_material is None:
        return 0
    chapter_result = await db.execute(select(Chapter).where(Chapter.material_id == material_id))
    chapters_by_title = {str(c.title or "").strip(): c for c in chapter_result.scalars().all()}
    ingested = 0
    for item in structure_chapters or []:
        if not isinstance(item, dict):
            continue
        chapter = chapters_by_title.get(str(item.get("title") or "").strip())
        key_points = item.get("key_points") or []
        if not isinstance(key_points, list):
            continue
        for point in key_points[:MAX_CONCEPTS_PER_CHAPTER]:
            concept = await upsert_concept(db, user_id, str(point), source="structure")
            if not concept:
                continue
            if chapter is not None:
                await link_concept(db, user_id, concept.id, "chapter", int(chapter.id), link_type="covers")
                await record_concept_source_evidence(
                    db,
                    user_id,
                    int(concept.id),
                    source_type="material",
                    source_id=int(material_id),
                    excerpt=f"{chapter.title}：{str(point)[:180]}",
                    review_status="confirmed",
                )
            ingested += 1
    if ingested > 0:
        try:
            from app.services.mindmap_graph_service import enrich_material_concept_edges

            await enrich_material_concept_edges(db, user_id=user_id, material_id=int(material_id))
        except Exception as exc:
            logger.warning("章节概念自动连边跳过 (material_id=%s): %s", material_id, exc)
    return ingested


def build_chapter_extraction_prompt(chapter_title: str, chapter_content: str) -> str:
    """构造每章一次的概念+关系抽取 prompt（内容按不可信上下文包装）。"""
    return (
        "你是学习概念抽取器。请从章节内容中提取知识点及其关系。"
        "只输出 JSON 对象，不要解释：\n"
        '{"concepts":[{"name":"概念名","description":"一句话简述"}],'
        '"edges":[{"from":"概念A","to":"概念B",'
        '"type":"prerequisite_of|part_of|related_to|example_of|contradicts"}]}\n'
        f"要求：concepts 最多 {MAX_CONCEPTS_PER_CHAPTER} 个；"
        "prerequisite_of 表示 from 是 to 的先修知识；关系不确定时宁缺毋滥。\n"
        + wrap_untrusted_context(
            "章节内容",
            f"章节标题：{chapter_title}\n{(chapter_content or '')[:5000]}",
            source="concept_extract",
        )
    )


def parse_extraction_response(raw: str) -> dict[str, Any]:
    """解析抽取输出；解析失败返回空结构（不抛异常）。"""
    text = str(raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        obj = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return {"concepts": [], "edges": []}
    if not isinstance(obj, dict):
        return {"concepts": [], "edges": []}
    concepts = obj.get("concepts") if isinstance(obj.get("concepts"), list) else []
    edges = obj.get("edges") if isinstance(obj.get("edges"), list) else []
    return {"concepts": concepts, "edges": edges}


async def extract_chapter_concepts_llm(
    db: AsyncSession,
    user_id: int,
    chapter: Chapter,
    provider: Any,
) -> dict[str, int]:
    """对单个章节做一次 LLM 概念+关系抽取并入图。"""
    prompt = build_chapter_extraction_prompt(str(chapter.title or ""), str(chapter.content or ""))
    raw = await provider.chat(
        messages=[{"role": "user", "content": prompt}],
        system_prompt="你是概念抽取器，只输出 JSON。",
        temperature=0.1,
    )
    parsed = parse_extraction_response(raw)

    name_to_id: dict[str, int] = {}
    created_concepts = 0
    for item in parsed["concepts"][:MAX_CONCEPTS_PER_CHAPTER]:
        if not isinstance(item, dict):
            continue
        concept = await upsert_concept(
            db, user_id, str(item.get("name") or ""),
            description=str(item.get("description") or "") or None,
        )
        if not concept:
            continue
        name_to_id[normalize_concept_name(concept.name)] = concept.id
        await link_concept(db, user_id, concept.id, "chapter", int(chapter.id), link_type="covers")
        await record_concept_source_evidence(
            db,
            user_id,
            int(concept.id),
            source_type="material",
            source_id=int(chapter.material_id),
            excerpt=(str(chapter.content or chapter.title or "")[:280]),
            review_status="confirmed",
        )
        created_concepts += 1

    created_edges = 0
    for edge in parsed["edges"][: MAX_CONCEPTS_PER_CHAPTER * 2]:
        if not isinstance(edge, dict):
            continue
        from_id = name_to_id.get(normalize_concept_name(str(edge.get("from") or "")))
        to_id = name_to_id.get(normalize_concept_name(str(edge.get("to") or "")))
        edge_type = str(edge.get("type") or "").strip()
        if not from_id or not to_id or edge_type not in EDGE_TYPES:
            continue
        if await add_edge(db, user_id, from_id, to_id, edge_type):
            created_edges += 1

    return {"concepts": created_concepts, "edges": created_edges}


async def backfill_wrong_question_concepts(db: AsyncSession, user_id: int) -> dict[str, int]:
    """把错题的 knowledge_point 字符串回填为概念实体 + TESTS 挂接 + concept_id 外键。"""
    result = await db.execute(
        select(WrongQuestion).where(
            WrongQuestion.user_id == user_id,
            WrongQuestion.knowledge_point.is_not(None),
            WrongQuestion.concept_id.is_(None),
        )
    )
    updated = 0
    linked = 0
    for wrong in result.scalars().all():
        concept = await upsert_concept(db, user_id, str(wrong.knowledge_point or ""), source="backfill")
        if not concept:
            continue
        wrong.concept_id = concept.id
        updated += 1
        if await link_concept(db, user_id, concept.id, "wrong_question", int(wrong.id), link_type="tests"):
            linked += 1
    return {"updated_wrong_questions": updated, "created_links": linked}


async def list_concepts(db: AsyncSession, user_id: int, *, limit: int = 100) -> list[dict[str, Any]]:
    """概念总览：按挂接数量排序。"""
    link_counts = (
        select(ConceptLink.concept_id, func.count(ConceptLink.id).label("link_count"))
        .where(ConceptLink.user_id == user_id)
        .group_by(ConceptLink.concept_id)
        .subquery()
    )
    result = await db.execute(
        select(Concept, func.coalesce(link_counts.c.link_count, 0), UserConceptState)
        .outerjoin(link_counts, Concept.id == link_counts.c.concept_id)
        .outerjoin(
            UserConceptState,
            and_(
                UserConceptState.user_id == user_id,
                UserConceptState.concept_id == Concept.id,
            ),
        )
        .where(Concept.user_id == user_id)
        .order_by(func.coalesce(link_counts.c.link_count, 0).desc(), Concept.updated_at.desc())
        .limit(max(1, min(int(limit or 100), 500)))
    )
    concepts: list[dict[str, Any]] = []
    for concept, count, state in result.all():
        mastery, mastery_source, mastery_model_version = _mastery_snapshot(concept, state)
        concepts.append({
            "id": concept.id,
            "name": concept.name,
            "description": concept.description,
            "mastery": mastery,
            "mastery_source": mastery_source,
            "mastery_model_version": mastery_model_version,
            "source": concept.source,
            "review_status": concept.review_status,
            "link_count": int(count or 0),
        })
    return concepts


GRAPH_MAX_NODES = 1000
GRAPH_MAX_DEPTH = 3
GRAPH_DESCRIPTION_CHARS = 160


def _clip(text: str | None, limit: int) -> str | None:
    if not text:
        return text
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


async def get_concept_graph(
    db: AsyncSession,
    user_id: int,
    *,
    limit: int = 600,
    include_rejected: bool = False,
    focus_id: int | None = None,
    depth: int = 1,
    material_id: int | None = None,
) -> dict[str, Any]:
    """概念图：节点（掌握度、挂接统计、所属资料）与节点间的关系边。

    - 默认返回全局图；给出 focus_id 时返回以它为中心、depth 跳内的局部图（沿边双向扩展）。
    - material_id 把范围限定在某份资料下的概念（先过滤资料，再做局部扩展）。
    - 超过 limit 时截断：全局图保留“连接度 + 挂接数”最高的节点；局部图先按离中心的跳数、
      再按同样的权重保留，中心节点始终保留。
    - degree 始终是节点在整张图里的连接数，与当前视图无关，便于全局/局部视图尺寸一致。

    找不到（或不属于该用户的）focus_id / material_id 时抛 LookupError。
    """
    limit = max(1, min(GRAPH_MAX_NODES, int(limit or 600)))
    depth = max(1, min(GRAPH_MAX_DEPTH, int(depth or 1)))
    concept_filter = [Concept.user_id == user_id]
    edge_filter = [ConceptEdge.user_id == user_id]
    if not include_rejected:
        concept_filter.append(Concept.review_status != "rejected")
        edge_filter.append(ConceptEdge.review_status != "rejected")

    if material_id is not None:
        owned_material = await db.scalar(
            select(Material.id).where(Material.id == int(material_id), Material.user_id == user_id)
        )
        if owned_material is None:
            raise LookupError("资料不存在")

    concept_rows = (
        await db.execute(
            select(Concept, UserConceptState)
            .outerjoin(
                UserConceptState,
                and_(
                    UserConceptState.user_id == user_id,
                    UserConceptState.concept_id == Concept.id,
                ),
            )
            .where(*concept_filter)
        )
    ).all()
    edges = (await db.execute(select(ConceptEdge).where(*edge_filter))).scalars().all()

    link_counts: dict[int, dict[str, int]] = {}
    for concept_id, target_type, count in (
        await db.execute(
            select(ConceptLink.concept_id, ConceptLink.target_type, func.count(ConceptLink.id))
            .where(ConceptLink.user_id == user_id)
            .group_by(ConceptLink.concept_id, ConceptLink.target_type)
        )
    ).all():
        link_counts.setdefault(int(concept_id), {})[str(target_type)] = int(count or 0)

    # 概念所属资料：直接挂到资料，或挂到资料下的章节。
    material_of: dict[int, set[int]] = {}
    for concept_id, linked_material_id in (
        await db.execute(
            select(ConceptLink.concept_id, ConceptLink.target_id).where(
                ConceptLink.user_id == user_id, ConceptLink.target_type == "material",
            )
        )
    ).all():
        material_of.setdefault(int(concept_id), set()).add(int(linked_material_id))
    for concept_id, linked_material_id in (
        await db.execute(
            select(ConceptLink.concept_id, Chapter.material_id)
            .join(Chapter, Chapter.id == ConceptLink.target_id)
            .where(ConceptLink.user_id == user_id, ConceptLink.target_type == "chapter")
        )
    ).all():
        material_of.setdefault(int(concept_id), set()).add(int(linked_material_id))

    by_id = {int(concept.id): (concept, state) for concept, state in concept_rows}
    degree: dict[int, int] = {}
    adjacency: dict[int, set[int]] = {}
    for edge in edges:
        a, b = int(edge.from_concept_id), int(edge.to_concept_id)
        if a in by_id and b in by_id:
            degree[a] = degree.get(a, 0) + 1
            degree[b] = degree.get(b, 0) + 1
            adjacency.setdefault(a, set()).add(b)
            adjacency.setdefault(b, set()).add(a)

    candidates = set(by_id)
    if material_id is not None:
        candidates = {cid for cid in candidates if int(material_id) in material_of.get(cid, ())}

    hops: dict[int, int] = {}
    if focus_id is not None:
        if int(focus_id) not in candidates:
            raise LookupError("概念不存在")
        hops[int(focus_id)] = 0
        frontier = {int(focus_id)}
        for hop in range(1, depth + 1):
            frontier = {
                neighbor
                for node in frontier
                for neighbor in adjacency.get(node, ())
                if neighbor in candidates and neighbor not in hops
            }
            for node in frontier:
                hops[node] = hop
        candidates = set(hops)

    def weight(concept_id: int) -> tuple[int, int, int, int]:
        return (
            -hops.get(concept_id, 0),
            degree.get(concept_id, 0) + sum(link_counts.get(concept_id, {}).values()),
            degree.get(concept_id, 0),
            -concept_id,
        )

    kept_ids = sorted(candidates, key=weight, reverse=True)[:limit]
    kept = set(kept_ids)

    material_titles: dict[int, str] = {}
    all_material_ids = {mid for cid in kept for mid in material_of.get(cid, ())}
    if all_material_ids:
        for owned_id, title in (
            await db.execute(
                select(Material.id, Material.title).where(
                    Material.user_id == user_id, Material.id.in_(all_material_ids),
                )
            )
        ).all():
            material_titles[int(owned_id)] = str(title or "")

    nodes: list[dict[str, Any]] = []
    material_counts: dict[int, int] = {}
    for concept_id in kept_ids:
        concept, state = by_id[concept_id]
        mastery, mastery_source, _ = _mastery_snapshot(concept, state)
        material_ids = sorted(mid for mid in material_of.get(concept_id, ()) if mid in material_titles)
        for mid in material_ids:
            material_counts[mid] = material_counts.get(mid, 0) + 1
        nodes.append({
            "id": concept_id,
            "name": concept.name,
            "description": _clip(concept.description, GRAPH_DESCRIPTION_CHARS),
            "mastery": mastery,
            "mastery_source": mastery_source,
            "has_evidence": state is not None and (
                int(state.attempt_count or 0) > 0 or state.last_evidence_at is not None
            ),
            "confidence": float(state.confidence) if state is not None else 0.0,
            "forgetting_risk": float(state.forgetting_risk) if state is not None else None,
            "review_status": concept.review_status,
            "source": concept.source,
            "link_counts": link_counts.get(concept_id, {}),
            "degree": degree.get(concept_id, 0),
            "material_ids": material_ids,
            "hops": hops.get(concept_id) if focus_id is not None else None,
        })

    edge_payload = [
        {
            "id": int(edge.id),
            "from": int(edge.from_concept_id),
            "to": int(edge.to_concept_id),
            "type": edge.edge_type,
            "confidence": float(edge.confidence or 0.0),
            "review_status": edge.review_status,
            "source": edge.source,
        }
        for edge in edges
        if int(edge.from_concept_id) in kept and int(edge.to_concept_id) in kept
    ]
    materials = sorted(
        (
            {"id": mid, "title": material_titles[mid], "concept_count": count}
            for mid, count in material_counts.items()
        ),
        key=lambda item: (-item["concept_count"], item["id"]),
    )
    return {
        "nodes": nodes,
        "edges": edge_payload,
        "materials": materials,
        "focus_id": int(focus_id) if focus_id is not None else None,
        "depth": depth if focus_id is not None else None,
        "material_id": int(material_id) if material_id is not None else None,
        "total_concepts": len(candidates),
        "truncated": len(candidates) > len(kept_ids),
    }


async def get_concept_neighborhood(
    db: AsyncSession,
    user_id: int,
    concept_id: int,
    *,
    depth: int = 1,
) -> dict[str, Any] | None:
    """概念邻域：depth（1-2）跳内的关联概念、关系边与挂接实体。"""
    center_result = await db.execute(
        select(Concept).where(Concept.id == concept_id, Concept.user_id == user_id)
    )
    center = center_result.scalar_one_or_none()
    if not center:
        return None

    depth = max(1, min(2, int(depth or 1)))
    visited = {center.id}
    frontier = {center.id}
    edges_out: list[dict[str, Any]] = []
    for _ in range(depth):
        if not frontier:
            break
        edge_result = await db.execute(
            select(ConceptEdge).where(
                ConceptEdge.user_id == user_id,
                (ConceptEdge.from_concept_id.in_(frontier)) | (ConceptEdge.to_concept_id.in_(frontier)),
            )
        )
        next_frontier: set[int] = set()
        for edge in edge_result.scalars().all():
            edges_out.append(
                {
                    "from": edge.from_concept_id,
                    "to": edge.to_concept_id,
                    "type": edge.edge_type,
                    "confidence": float(edge.confidence or 0.0),
                    "review_status": edge.review_status,
                }
            )
            for node_id in (edge.from_concept_id, edge.to_concept_id):
                if node_id not in visited:
                    visited.add(node_id)
                    next_frontier.add(node_id)
        frontier = next_frontier

    node_result = await db.execute(
        select(Concept, UserConceptState)
        .outerjoin(
            UserConceptState,
            and_(
                UserConceptState.user_id == user_id,
                UserConceptState.concept_id == Concept.id,
            ),
        )
        .where(Concept.user_id == user_id, Concept.id.in_(visited))
    )
    nodes = []
    for concept, state in node_result.all():
        mastery, mastery_source, mastery_model_version = _mastery_snapshot(concept, state)
        nodes.append(
            {
                "id": concept.id,
                "name": concept.name,
                "mastery": mastery,
                "mastery_source": mastery_source,
                "mastery_model_version": mastery_model_version,
                "is_center": concept.id == center.id,
                "review_status": concept.review_status,
            }
        )

    link_result = await db.execute(
        select(ConceptLink).where(ConceptLink.user_id == user_id, ConceptLink.concept_id.in_(visited))
    )
    links = [
        {
            "concept_id": link.concept_id,
            "target_type": link.target_type,
            "target_id": link.target_id,
            "link_type": link.link_type,
        }
        for link in link_result.scalars().all()
    ]

    # 去重边（两跳时同一条边可能被访问两次）
    unique_edges = list({(e["from"], e["to"], e["type"]): e for e in edges_out}.values())
    return {"center_id": center.id, "nodes": nodes, "edges": unique_edges, "links": links}


async def record_concept_source_evidence(
    db: AsyncSession,
    user_id: int,
    concept_id: int,
    *,
    source_type: str,
    source_id: int,
    excerpt: str,
    edge_id: int | None = None,
    source_version: int = 1,
    confidence: float = 0.8,
    review_status: str = "pending",
) -> ConceptSourceEvidence:
    """Persist one idempotent, user-owned source excerpt."""
    if await db.scalar(select(Concept.id).where(Concept.id == concept_id, Concept.user_id == user_id)) is None:
        raise LookupError("概念不存在")
    if edge_id is not None and await db.scalar(
        select(ConceptEdge.id).where(ConceptEdge.id == edge_id, ConceptEdge.user_id == user_id)
    ) is None:
        raise LookupError("概念关系不存在")
    clean_excerpt = str(excerpt or "").strip()[:1000]
    if not clean_excerpt:
        raise ValueError("来源证据不能为空")
    predicates = [
        ConceptSourceEvidence.user_id == int(user_id),
        ConceptSourceEvidence.concept_id == int(concept_id),
        ConceptSourceEvidence.source_type == str(source_type)[:30],
        ConceptSourceEvidence.source_id == int(source_id),
        ConceptSourceEvidence.source_version == max(1, int(source_version)),
        ConceptSourceEvidence.excerpt == clean_excerpt,
    ]
    predicates.append(
        ConceptSourceEvidence.edge_id.is_(None)
        if edge_id is None
        else ConceptSourceEvidence.edge_id == int(edge_id)
    )
    existing = await db.scalar(select(ConceptSourceEvidence).where(*predicates))
    if existing is not None:
        return existing
    row = ConceptSourceEvidence(
        user_id=int(user_id),
        concept_id=int(concept_id),
        edge_id=(int(edge_id) if edge_id is not None else None),
        source_type=str(source_type)[:30],
        source_id=int(source_id),
        source_version=max(1, int(source_version)),
        excerpt=clean_excerpt,
        confidence=max(0.0, min(1.0, float(confidence))),
        review_status=(review_status if review_status in REVIEW_STATUSES else "pending"),
    )
    db.add(row)
    await db.flush()
    return row
