"""Automatic, zero-LLM concept graph edge harvesting from mindmaps and chapter structure.

Addresses graph sparsity by turning existing high-signal learning artifacts
(structured Coach mindmaps + ordered book chapters) into clean, bounded,
cycle-safe edges in PostgreSQL `concepts` / `concept_edges` / `concept_links`.
"""
from __future__ import annotations

import logging
import re
from collections import defaultdict
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.concept import Concept, ConceptAlias, ConceptLink
from app.models.material import Chapter, Material
from app.services.concept_service import (
    add_edge,
    link_concept,
    normalize_concept_name,
    upsert_concept,
)

logger = logging.getLogger(__name__)

_LEADING_NUM_RE = re.compile(
    r"^(?:第\s*[一二三四五六七八九十百0-9]+\s*[章节部分节讲课]\s*|[一二三四五六七八九十]+[、.．\s]+|[0-9]+(?:\.[0-9]+)*[、.．)\s]+|[-*•·]\s*)"
)
_TRAILING_FIG_RE = re.compile(r"\s*(?:图\s*\d+(?:[-–—.]\d+)?|Fig(?:ure)?\.?\s*\d+(?:[-–—.]\d+)?)\s*$", re.I)
_SKIP_GENERIC_CONCEPTS = frozenset({
    "概述", "总结", "小结", "简介", "引言", "背景", "导图", "思维导图", "知识导图",
    "基础知识", "核心概念", "主要内容", "相关概念", "基本原理", "概念介绍", "其他",
    "为什么需要", "什么是", "怎么做", "案例", "示例", "练习", "思考题", "扩展阅读",
})
_PREREQ_HINTS = ("前置", "先修", "基础", "依赖", "前提", "支撑", "决定", "驱动", "需要", "引入", "导致", "催生")
_CONTRAST_HINTS = ("矛盾", "冲突", "对立", "权衡", "制约", "限制", "对比", "区别", "vs", "反例")
_ANALOGY_HINTS = ("类比", "类似", "等价", "对应", "映射", "相似")

MAX_MINDMAP_HARVEST_CONCEPTS = 24
MAX_MINDMAP_HARVEST_EDGES = 36
MAX_CONCEPT_LABEL_LEN = 32


def clean_mindmap_concept_label(raw: str | None) -> str | None:
    """Extract a concise, reusable concept name from a mindmap node label."""
    text = " ".join(str(raw or "").split()).strip()
    if not text:
        return None
    text = _LEADING_NUM_RE.sub("", text).strip()
    text = _TRAILING_FIG_RE.sub("", text).strip()
    text = text.strip("：:，,。.;；()（）【】[] ")
    if not text or len(text) < 2 or len(text) > MAX_CONCEPT_LABEL_LEN:
        return None
    # Skip sentences / questions / experiment captions rather than concept terms
    if any(ch in text for ch in ("？", "?", "！", "!", "。", "；")):
        return None
    if re.match(r"^(?:实验|习题|案例|练习|表|图)\s*\d", text):
        return None
    if text.endswith(("思维导图", "知识导图", "导图")):
        return None
    norm = normalize_concept_name(text)
    if not norm or norm in _SKIP_GENERIC_CONCEPTS:
        return None
    return text


def classify_mindmap_relation(label: str | None) -> str:
    """Map a free-text mindmap cross-link label to a canonical ConceptEdge type."""
    text = str(label or "").strip().lower()
    if any(tok in text for tok in _PREREQ_HINTS):
        return "prerequisite_of"
    if any(tok in text for tok in _CONTRAST_HINTS):
        return "contradicts"
    if any(tok in text for tok in _ANALOGY_HINTS):
        return "analogous_to"
    return "related_to"


async def _resolve_or_create_concept(
    db: AsyncSession,
    *,
    user_id: int,
    label: str,
    existing_by_norm: dict[str, int],
    alias_to_id: dict[str, int],
    created_budget: list[int],
    detail: str | None = None,
) -> int | None:
    clean = clean_mindmap_concept_label(label)
    if not clean:
        return None
    norm = normalize_concept_name(clean)
    if norm in existing_by_norm:
        return existing_by_norm[norm]
    if norm in alias_to_id:
        return alias_to_id[norm]
    if created_budget[0] <= 0:
        return None
    concept = await upsert_concept(
        db,
        user_id,
        clean,
        description=(str(detail).strip()[:240] if detail else None),
        source="mindmap",
        review_status="confirmed",
    )
    if concept is None:
        return None
    cid = int(concept.id)
    existing_by_norm[norm] = cid
    created_budget[0] -= 1
    return cid


async def harvest_mindmap_to_concept_graph(
    db: AsyncSession,
    *,
    user_id: int,
    root: dict[str, Any],
    relations: list[dict[str, Any]] | None = None,
    material_id: int | None = None,
    chapter_id: int | None = None,
) -> dict[str, int]:
    """Harvest clean concepts and hierarchical/cross-branch edges from a structured mindmap.

    Zero LLM calls. Only creates bounded, cycle-safe edges and skips noisy labels.
    """
    uid = int(user_id)
    existing_rows = list(
        (
            await db.execute(
                select(Concept.id, Concept.name_normalized).where(
                    Concept.user_id == uid,
                    Concept.review_status != "rejected",
                )
            )
        ).all()
    )
    existing_by_norm = {str(norm): int(cid) for cid, norm in existing_rows if norm}

    alias_rows = list(
        (
            await db.execute(
                select(ConceptAlias.alias_normalized, ConceptAlias.concept_id).where(
                    ConceptAlias.user_id == uid,
                )
            )
        ).all()
    )
    alias_to_id = {str(norm): int(cid) for norm, cid in alias_rows if norm}

    created_budget = [MAX_MINDMAP_HARVEST_CONCEPTS]
    node_id_to_concept_id: dict[str, int] = {}
    harvested_concept_ids: set[int] = set()
    edges_added = 0
    links_added = 0

    async def walk(node: dict[str, Any], parent_concept_id: int | None, depth: int) -> None:
        nonlocal edges_added, links_added
        if not isinstance(node, dict) or depth > 4:
            return
        nid = str(node.get("id") or "")
        label = str(node.get("label") or "")
        detail = node.get("detail")
        cid: int | None = None
        # Focus harvesting on meaningful concept levels (depth 1..3), plus depth 0 if it is a concrete topic
        if depth <= 3:
            cid = await _resolve_or_create_concept(
                db,
                user_id=uid,
                label=label,
                existing_by_norm=existing_by_norm,
                alias_to_id=alias_to_id,
                created_budget=created_budget,
                detail=detail,
            )
        if cid is not None:
            if nid:
                node_id_to_concept_id[nid] = cid
            harvested_concept_ids.add(cid)
            if chapter_id:
                if await link_concept(db, uid, cid, "chapter", int(chapter_id), link_type="covers"):
                    links_added += 1
            if (
                parent_concept_id is not None
                and parent_concept_id != cid
                and edges_added < MAX_MINDMAP_HARVEST_EDGES
            ):
                # Child is part_of parent topic
                if await add_edge(
                    db,
                    uid,
                    cid,
                    parent_concept_id,
                    "part_of",
                    confidence=0.72,
                    source="mindmap",
                    review_status="confirmed",
                ):
                    edges_added += 1

        next_parent = cid if cid is not None else parent_concept_id
        for child in node.get("children") or []:
            await walk(child, next_parent, depth + 1)

    await walk(root, None, 0)

    # Harvest explicit cross-branch relations from the mindmap
    for rel in relations or []:
        if edges_added >= MAX_MINDMAP_HARVEST_EDGES or not isinstance(rel, dict):
            break
        src_cid = node_id_to_concept_id.get(str(rel.get("from") or ""))
        dst_cid = node_id_to_concept_id.get(str(rel.get("to") or ""))
        if not src_cid or not dst_cid or src_cid == dst_cid:
            continue
        edge_type = classify_mindmap_relation(rel.get("label"))
        if await add_edge(
            db,
            uid,
            src_cid,
            dst_cid,
            edge_type,
            confidence=0.78,
            source="mindmap_relation",
            review_status="confirmed",
        ):
            edges_added += 1

    del material_id
    return {
        "concepts_touched": len(harvested_concept_ids),
        "edges_added": edges_added,
        "links_added": links_added,
    }


async def enrich_material_concept_edges(
    db: AsyncSession,
    *,
    user_id: int,
    material_id: int | None = None,
) -> dict[str, int]:
    """Connect co-occurring chapter concepts and ordered chapter spines without LLM calls.

    - Within each chapter: links concepts into a compact chain (`related_to`) so
      same-chapter concepts form a connected neighborhood instead of isolated nodes.
    - Across ordered chapters of the same material: connects consecutive chapters'
      lead concepts with a conservative, cycle-safe `prerequisite_of` edge.
    """
    uid = int(user_id)
    mat_query = select(Material.id).where(Material.user_id == uid)
    if material_id is not None:
        mat_query = mat_query.where(Material.id == int(material_id))
    material_ids = [int(mid) for mid in (await db.scalars(mat_query.order_by(Material.id))).all()]
    if not material_ids:
        return {"materials_scanned": 0, "related_added": 0, "prerequisite_added": 0}

    chapters = list(
        (
            await db.scalars(
                select(Chapter)
                .where(Chapter.material_id.in_(material_ids))
                .order_by(Chapter.material_id.asc(), Chapter.order_index.asc(), Chapter.id.asc())
            )
        ).all()
    )
    if not chapters:
        return {"materials_scanned": len(material_ids), "related_added": 0, "prerequisite_added": 0}

    chapter_ids = [int(ch.id) for ch in chapters]
    link_rows = list(
        (
            await db.execute(
                select(ConceptLink.target_id, ConceptLink.concept_id)
                .join(Concept, Concept.id == ConceptLink.concept_id)
                .where(
                    ConceptLink.user_id == uid,
                    ConceptLink.target_type == "chapter",
                    ConceptLink.target_id.in_(chapter_ids),
                    Concept.user_id == uid,
                    Concept.review_status == "confirmed",
                )
                .order_by(ConceptLink.target_id.asc(), ConceptLink.id.asc())
            )
        ).all()
    )
    concepts_by_chapter: dict[int, list[int]] = defaultdict(list)
    for ch_id, cid in link_rows:
        bucket = concepts_by_chapter[int(ch_id)]
        if int(cid) not in bucket:
            bucket.append(int(cid))

    chapters_by_material: dict[int, list[Chapter]] = defaultdict(list)
    for ch in chapters:
        chapters_by_material[int(ch.material_id)].append(ch)

    related_added = 0
    prerequisite_added = 0

    for mid in material_ids:
        prev_lead_cid: int | None = None
        for ch in chapters_by_material.get(mid, ()):
            cids = concepts_by_chapter.get(int(ch.id), [])
            if not cids:
                continue
            lead_cid = cids[0]
            # 1) Connect same-chapter concepts as a clean spine (lead + adjacent pairs)
            for idx in range(len(cids) - 1):
                if await add_edge(
                    db,
                    uid,
                    cids[idx],
                    cids[idx + 1],
                    "related_to",
                    confidence=0.62,
                    source="chapter_cooccurrence",
                    review_status="confirmed",
                ):
                    related_added += 1
            # Also tie remaining chapter concepts to the chapter lead when small
            for cid in cids[2:6]:
                if await add_edge(
                    db,
                    uid,
                    lead_cid,
                    cid,
                    "related_to",
                    confidence=0.6,
                    source="chapter_cooccurrence",
                    review_status="confirmed",
                ):
                    related_added += 1

            # 2) Connect consecutive chapters' lead concepts along chapter order
            if prev_lead_cid is not None and prev_lead_cid != lead_cid:
                if await add_edge(
                    db,
                    uid,
                    prev_lead_cid,
                    lead_cid,
                    "prerequisite_of",
                    confidence=0.65,
                    source="chapter_order",
                    review_status="confirmed",
                ):
                    prerequisite_added += 1
            prev_lead_cid = lead_cid

    return {
        "materials_scanned": len(material_ids),
        "related_added": related_added,
        "prerequisite_added": prerequisite_added,
    }
