"""Create, validate, and persist structured interactive Mindmap UI blocks for Coach turns."""
from __future__ import annotations

import re
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.models.chat import ChatConversation, ChatMessage
from app.models.chat_ui_block import ChatUIBlock
from app.models.material import Material
from app.services.chapter_mindmap_service import is_non_knowledge_mindmap_label, sanitize_mindmap_label
from app.utils.utc import utc_now_db

_BANNED_GENERIC_LEAVES = frozenset({
    "概念介绍", "基本原理", "概述", "基础知识", "总结", "简介",
    "核心概念", "主要内容", "相关概念", "其他", "引言", "小结",
})
_HIGH_VALUE_DETAIL_RE = re.compile(
    r"区别|对比|易混|容易|误区|注意|前提|边界|关键|核心|为什么|否则|导致|权衡|冲突|原理|本质|陷阱|限制|条件|\bvs\.?\b|versus",
    re.IGNORECASE,
)
_FIGURE_REF_RE = re.compile(r"(?:图\s*\d+(?:[-–—.]\d+)?|Fig(?:ure)?\.?\s*\d+(?:[-–—.]\d+)?)", re.IGNORECASE)
_MATERIAL_URL_RE = re.compile(r"^/api/materials/(\d+)/(?:file|assets/|image-crop)", re.IGNORECASE)
_USER_UPLOAD_IMG_RE = re.compile(r"^/api/uploads/images/(\d+)/", re.IGNORECASE)


class MindmapBlock(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    kind: Literal["mindmap"] = "mindmap"
    block_id: UUID
    title: str = Field(min_length=1, max_length=120)
    root: dict[str, Any]
    relations: list[dict[str, Any]] = Field(default_factory=list, max_length=20)
    mermaid_source: str = Field(min_length=1, max_length=60000)
    material_id: int | None = Field(default=None, gt=0)
    chapter_id: int | None = Field(default=None, gt=0)
    max_depth: int = Field(ge=1, le=6)
    node_count: int = Field(ge=2, le=400)


def _norm_key(text: str) -> str:
    return " ".join(str(text or "").strip().lower().split())


def _is_trivial_detail(label: str, detail: str) -> bool:
    clean_detail = " ".join((detail or "").split()).strip()
    if len(clean_detail) < 8:
        return True
    norm_label = re.sub(r"[\s\W_]+", "", (label or "").casefold())
    norm_detail = re.sub(r"[\s\W_]+", "", clean_detail.casefold())
    if not norm_detail or norm_detail == norm_label:
        return True
    if norm_label and norm_detail.startswith(norm_label) and len(norm_detail) - len(norm_label) < 6:
        return True
    return False


def _detail_priority_score(node: dict[str, Any]) -> tuple[int, int]:
    detail = str(node.get("detail") or "")
    hits = len(_HIGH_VALUE_DETAIL_RE.findall(detail))
    return (hits, min(len(detail), 240))


def _prune_excess_details(root: dict[str, Any]) -> None:
    """Keep `detail` annotations selective so only genuinely hard/key concepts carry a '注' badge."""
    non_root: list[dict[str, Any]] = []

    def _walk(node: dict[str, Any]) -> None:
        for child in node.get("children") or []:
            non_root.append(child)
            _walk(child)

    _walk(root)

    annotated: list[dict[str, Any]] = []
    for node in non_root:
        if node.get("imageUrl"):
            continue
        detail = str(node.get("detail") or "").strip()
        if not detail:
            continue
        if _is_trivial_detail(str(node.get("label") or ""), detail):
            node.pop("detail", None)
            continue
        annotated.append(node)

    total = len(non_root)
    if total < 6:
        return
    trigger_limit = max(3, round(total * 0.35))
    if len(annotated) <= trigger_limit:
        return
    keep_cap = max(3, round(total * 0.30))
    ranked = sorted(annotated, key=_detail_priority_score, reverse=True)
    keep_ids = {id(n) for n in ranked[:keep_cap]}
    for node in annotated:
        if id(node) not in keep_ids:
            node.pop("detail", None)


def _is_bare_figure_ref(label: str, detail: str, image_url: str | None) -> bool:
    if image_url:
        return False
    if len((detail or "").strip()) >= 12:
        return False
    if not _FIGURE_REF_RE.search(label or ""):
        return False
    without_fig = _FIGURE_REF_RE.sub("", label or "")
    without_fig = re.sub(r"[\s:：\-–—、,，.。()（）【】\[\]]+", "", without_fig)
    # Short title + bare figure number (e.g. "上下文窗口构成 图2-1", "注意力热力图 图2-7")
    return len(without_fig) <= 10


def _match_material_image(
    label: str,
    image_label: str,
    material_images: list[dict[str, Any]],
) -> tuple[str | None, str | None]:
    if not material_images:
        return None, None
    hay = f"{label} {image_label}".strip()
    refs = [m.group(0) for m in _FIGURE_REF_RE.finditer(hay)]
    norm_refs = [re.sub(r"\s+", "", r).lower() for r in refs]
    for img in material_images:
        url = str(img.get("url") or "").strip()
        if not url:
            continue
        blob = " ".join(
            str(img.get(k) or "") for k in ("alt", "context_snippet", "filename", "asset_path")
        )
        blob_compact = re.sub(r"\s+", "", blob).lower()
        for nr in norm_refs:
            if nr and nr in blob_compact:
                caption = str(img.get("alt") or image_label or refs[0]).strip()
                return url, caption
    return None, None


async def _owned_material_ids(db, user_id: int, candidate_ids: set[int]) -> set[int]:
    if not candidate_ids:
        return set()
    rows = await db.scalars(
        select(Material.id).where(Material.user_id == user_id, Material.id.in_(candidate_ids))
    )
    return {int(mid) for mid in rows}


def _sanitize_image_url(raw_url: str | None, *, user_id: int, owned_material_ids: set[int]) -> str | None:
    url = str(raw_url or "").strip()
    if not url or ".." in url or any(ch in url for ch in ("\r", "\n", "\0")):
        return None
    m_mat = _MATERIAL_URL_RE.match(url)
    if m_mat:
        mid = int(m_mat.group(1))
        return url if mid in owned_material_ids else None
    m_up = _USER_UPLOAD_IMG_RE.match(url)
    if m_up:
        return url if int(m_up.group(1)) == user_id else None
    return None


def _build_mermaid_source(
    root: dict[str, Any],
    relations: list[dict[str, Any]],
    id_to_label: dict[str, str],
) -> str:
    lines: list[str] = ["mindmap", f"  root(({sanitize_mindmap_label(root['label'], max_len=48)}))"]
    img_lines: list[str] = []
    note_lines: list[str] = []

    def walk(node: dict[str, Any], indent_spaces: int) -> None:
        clean_label = sanitize_mindmap_label(node["label"], max_len=64)
        if node.get("depth", 0) > 0:
            lines.append(f"{' ' * indent_spaces}{clean_label}")
        if node.get("imageUrl"):
            cap = sanitize_mindmap_label(node.get("imageLabel") or "", max_len=64) if node.get("imageLabel") else ""
            entry = f"  %% img: {clean_label} | {node['imageUrl']}" + (f" | {cap}" if cap else "")
            img_lines.append(entry)
        if node.get("detail"):
            detail_clean = " ".join(str(node["detail"]).split())[:240].replace("|", "｜")
            note_lines.append(f"  %% note: {clean_label} | {detail_clean}")
        for child in node.get("children") or []:
            walk(child, indent_spaces + 2)

    for branch in root.get("children") or []:
        walk(branch, 4)

    for entry in img_lines:
        lines.append(entry)
    for entry in note_lines:
        lines.append(entry)
    for rel in relations:
        src_lbl = sanitize_mindmap_label(id_to_label.get(rel["from"], rel["from"]), max_len=48)
        dst_lbl = sanitize_mindmap_label(id_to_label.get(rel["to"], rel["to"]), max_len=48)
        rel_lbl = " ".join(str(rel.get("label") or "").split())[:36].replace("|", "｜")
        suffix = f" | {rel_lbl}" if rel_lbl else ""
        lines.append(f"  %% link: {src_lbl} -> {dst_lbl}{suffix}")

    return "\n".join(lines)


async def create_coach_mindmap(
    user_id: int,
    conversation_id: int | None,
    turn_id: str,
    values: dict[str, Any],
    *,
    sessionmaker=None,
) -> dict[str, Any]:
    """Validate, enrich with owned material images, and attach a MindmapBlock to the active reply."""
    if not conversation_id or not turn_id or user_id <= 0:
        raise ValueError("owned_chat_turn_required")
    if not isinstance(values, dict):
        raise ValueError("invalid_mindmap_payload")

    title = " ".join(str(values.get("title") or "").split()).strip()[:120]
    raw_branches = values.get("branches")
    if not title or not isinstance(raw_branches, list) or not raw_branches:
        return {
            "status": "needs_refinement",
            "error": "branches_required",
            "message": "必须提供主题 title 与至少 1 个一级分支 branches。",
        }

    req_material_id = values.get("material_id")
    req_chapter_id = values.get("chapter_id")
    raw_relations = values.get("relations") if isinstance(values.get("relations"), list) else []

    # Collect candidate material IDs from explicit arg + embedded URLs for owner check
    candidate_mids: set[int] = set()
    if isinstance(req_material_id, int) and req_material_id > 0:
        candidate_mids.add(req_material_id)

    def _collect_url_mids(items: list[Any]) -> None:
        for item in items:
            if not isinstance(item, dict):
                continue
            url = str(item.get("image_url") or "").strip()
            m = _MATERIAL_URL_RE.match(url)
            if m:
                candidate_mids.add(int(m.group(1)))
            children = item.get("children")
            if isinstance(children, list):
                _collect_url_mids(children)

    _collect_url_mids(raw_branches)

    from app.database import async_session_maker
    factory = sessionmaker or async_session_maker
    async with factory() as db:
        conv = await db.scalar(
            select(ChatConversation).where(
                ChatConversation.id == conversation_id,
                ChatConversation.user_id == user_id,
            )
        )
        if conv is None:
            raise ValueError("conversation_not_found")
        if conv.is_archived:
            raise ValueError("conversation_archived")

        effective_material_id = (
            int(req_material_id)
            if isinstance(req_material_id, int) and req_material_id > 0
            else (int(conv.material_id) if getattr(conv, "material_id", None) else None)
        )
        effective_chapter_id = (
            int(req_chapter_id)
            if isinstance(req_chapter_id, int) and req_chapter_id > 0
            else (int(conv.chapter_id) if getattr(conv, "chapter_id", None) else None)
        )
        if effective_material_id:
            candidate_mids.add(effective_material_id)

        owned_mids = await _owned_material_ids(db, user_id, candidate_mids)
        if effective_material_id and effective_material_id not in owned_mids:
            effective_material_id = None
            effective_chapter_id = None

        material_images: list[dict[str, Any]] = []
        if effective_material_id:
            try:
                from app.services.material_image_service import list_material_images
                material_images = await list_material_images(
                    db, user_id=user_id, material_id=effective_material_id, include_dimensions=False
                )
            except Exception:
                material_images = []

        # Build validated tree & check depth / quality guardrails
        counter = 0
        max_depth = 0
        node_count = 1
        image_count = 0
        generic_leaves: list[str] = []
        bare_figure_leaves: list[str] = []
        id_to_label: dict[str, str] = {"n0": title}
        label_to_id: dict[str, str] = {_norm_key(title): "n0"}

        def build_node(raw: dict[str, Any], depth: int, branch_idx: int) -> dict[str, Any] | None:
            nonlocal counter, max_depth, node_count, image_count
            if not isinstance(raw, dict):
                return None
            label = " ".join(str(raw.get("label") or "").split()).strip()[:80]
            if not label:
                return None
            counter += 1
            nid = f"n{counter}"
            node_count += 1
            max_depth = max(max_depth, depth)

            detail = " ".join(str(raw.get("detail") or "").split()).strip()[:500]
            image_label = " ".join(str(raw.get("image_label") or "").split()).strip()[:120]
            safe_url = _sanitize_image_url(raw.get("image_url"), user_id=user_id, owned_material_ids=owned_mids)
            if not safe_url and material_images and _FIGURE_REF_RE.search(f"{label} {image_label}"):
                matched_url, matched_cap = _match_material_image(label, image_label, material_images)
                if matched_url:
                    safe_url = _sanitize_image_url(matched_url, user_id=user_id, owned_material_ids=owned_mids)
                    if safe_url and not image_label and matched_cap:
                        image_label = matched_cap

            raw_children = raw.get("children") if isinstance(raw.get("children"), list) else []
            children: list[dict[str, Any]] = []
            if depth < 4:
                for child_raw in raw_children[:16]:
                    built = build_node(child_raw, depth + 1, branch_idx)
                    if built is not None:
                        children.append(built)

            # Prune non-knowledge textbook fluff leaves (e.g. "实验2-1", "研究延伸", "思考题").
            if not children and is_non_knowledge_mindmap_label(label):
                node_count -= 1
                return None

            if not children:
                if label in _BANNED_GENERIC_LEAVES:
                    generic_leaves.append(label)
                if _is_bare_figure_ref(label, detail, safe_url):
                    bare_figure_leaves.append(label)

            node_dict: dict[str, Any] = {
                "id": nid,
                "label": label,
                "depth": depth,
                "branchIndex": branch_idx,
                "children": children,
            }
            if detail:
                node_dict["detail"] = detail
            if safe_url:
                image_count += 1
                node_dict["imageUrl"] = safe_url
                if image_label:
                    node_dict["imageLabel"] = image_label
                m_mid = _MATERIAL_URL_RE.match(safe_url)
                if m_mid:
                    node_dict["materialId"] = int(m_mid.group(1))
            elif effective_material_id and detail:
                node_dict["materialId"] = effective_material_id

            id_to_label[nid] = label
            label_to_id.setdefault(_norm_key(label), nid)
            return node_dict

        built_branches: list[dict[str, Any]] = []
        for idx, branch_raw in enumerate(raw_branches[:12]):
            built = build_node(branch_raw, depth=1, branch_idx=idx)
            if built is not None:
                built_branches.append(built)

        if not built_branches:
            return {
                "status": "needs_refinement",
                "error": "empty_branches",
                "message": "分支节点为空，请补充具体知识点后重新调用 present_mindmap。",
            }

        if max_depth < 3:
            return {
                "status": "needs_refinement",
                "error": "mindmap_too_shallow",
                "message": (
                    f"当前导图最大深度仅 {max_depth} 层（过浅，像目录标题抄写）。"
                    "请至少展开到第 3~4 层，把每个小节下具体的核心知识点、机制或分类拆解出来后，再重新调用 present_mindmap。"
                ),
            }

        if generic_leaves:
            return {
                "status": "needs_refinement",
                "error": "generic_leaf_labels",
                "message": (
                    f"检测到空泛叶节点：{', '.join(generic_leaves[:4])}。"
                    "请替换为具体的核心知识点、关键机制、适用边界或结论后再调用 present_mindmap。"
                ),
            }

        if bare_figure_leaves:
            return {
                "status": "needs_refinement",
                "error": "bare_figure_references",
                "message": (
                    f"节点 {', '.join(bare_figure_leaves[:4])} 仅引用了图表编号，既未挂原图也未说明图内内容。"
                    "请先调用 list_material_images 查到站内链接填入 image_url 并填写 detail，"
                    "或直接在节点/子节点中用文字写明该图的核心机制后再调用 present_mindmap。"
                ),
            }

        root_node: dict[str, Any] = {
            "id": "n0",
            "label": title,
            "depth": 0,
            "branchIndex": -1,
            "children": built_branches,
        }
        _prune_excess_details(root_node)

        def resolve_ref_id(ref: str) -> str | None:
            key = _norm_key(ref)
            if not key:
                return None
            if ref in id_to_label:
                return ref
            if key in label_to_id:
                return label_to_id[key]
            for lbl_key, nid in label_to_id.items():
                if key in lbl_key or lbl_key in key:
                    return nid
            return None

        resolved_relations: list[dict[str, Any]] = []
        seen_rel: set[tuple[str, str, str]] = set()
        for r_idx, rel in enumerate(raw_relations[:16]):
            if not isinstance(rel, dict):
                continue
            src = resolve_ref_id(str(rel.get("from_label") or rel.get("from") or ""))
            dst = resolve_ref_id(str(rel.get("to_label") or rel.get("to") or ""))
            if not src or not dst or src == dst:
                continue
            r_label = " ".join(str(rel.get("label") or "").split()).strip()[:36]
            sig = (src, dst, r_label)
            if sig in seen_rel:
                continue
            seen_rel.add(sig)
            resolved_relations.append({
                "id": f"rel-{r_idx}",
                "from": src,
                "to": dst,
                **({"label": r_label} if r_label else {}),
            })

        mermaid_source = _build_mermaid_source(root_node, resolved_relations, id_to_label)
        block_id = uuid4()
        block = MindmapBlock(
            block_id=block_id,
            title=title,
            root=root_node,
            relations=resolved_relations,
            mermaid_source=mermaid_source,
            material_id=effective_material_id,
            chapter_id=effective_chapter_id,
            max_depth=max_depth,
            node_count=node_count,
        )

        assistant = await db.scalar(
            select(ChatMessage)
            .where(
                ChatMessage.conversation_id == conversation_id,
                ChatMessage.turn_id == turn_id,
                ChatMessage.role == "assistant",
            )
            .order_by(ChatMessage.id.desc())
        )
        if assistant is None:
            raise ValueError("assistant_message_not_found")

        db.add(
            ChatUIBlock(
                conversation_id=conversation_id,
                block_id=str(block_id),
                user_id=user_id,
                source_message_id=assistant.id,
                version=1,
                payload=block.model_dump(mode="json"),
            )
        )
        harvest_stats = {"concepts_touched": 0, "edges_added": 0, "links_added": 0}
        try:
            from app.services.mindmap_graph_service import harvest_mindmap_to_concept_graph

            async with db.begin_nested():
                harvest_stats = await harvest_mindmap_to_concept_graph(
                    db,
                    user_id=user_id,
                    root=root_node,
                    relations=resolved_relations,
                    material_id=effective_material_id,
                    chapter_id=effective_chapter_id,
                )
        except Exception:
            harvest_stats = {"concepts_touched": 0, "edges_added": 0, "links_added": 0}
        conv.updated_at = utc_now_db()
        await db.commit()

    return {
        "status": "presented",
        "block_id": str(block_id),
        "title": block.title,
        "node_count": node_count,
        "max_depth": max_depth,
        "relation_count": len(resolved_relations),
        "image_count": image_count,
        "graph_edges_added": harvest_stats["edges_added"],
        "note": (
            "交互式思维导图已渲染在回复下方（支持缩放、节点配图/说明查看与跨分支关联线）；"
            "正文中不要重复贴出 Mermaid 源码，只需简短给出阅读路径、重点关联说明或 1 个检验问题。"
        ),
    }
