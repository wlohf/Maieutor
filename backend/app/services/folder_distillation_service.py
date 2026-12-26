"""Folder-level cross-document distillation (Reduce across multiple files in the same folder).

Ideal for learners who split a book or course across multiple Markdown/PDF files inside a folder
(e.g. ``深入理解agent / 00-前言.md``, ``01-第01章.md``, ``02-第02章.md``).
Reuses ``MaterialDistillation(scope="folder")`` and ``AgentJob(agent="chapter_distill", task="distill_folder")``
with zero new DB migrations, zero DB locks across LLM calls, and full budget governance.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.base import close_provider_safely
from app.ai.structured import parse_structured_json
from app.config import settings
from app.models.agent import AgentJob
from app.models.material import Material
from app.models.material_distillation import MaterialDistillation
from app.services.agent_budget_service import get_agent_kernel_daily_budget
from app.services.doc_role_service import effective_role
from app.services.material_distillation_service import (
    BOOK_SYSTEM_PROMPT,
    CHAPTER_DISTILL_AGENT,
    EXTRACTOR_VERSION,
    BookDistillationOutput,
    _sanitize_book_raw,
    queue_book_background_chapters,
)
from app.services.folder_mindmap_service import parse_material_folder_parts
from app.services.project_folder_service import normalize_folder_path
from app.services.silent_ai_policy import (
    call_silent_chat,
    classify_silent_ai_failure,
    get_active_ai_config_state,
    get_effective_silent_daily_limits,
    is_silent_agent_in_backoff,
    resolve_silent_timeout,
)
from app.utils.mutation_lock import lock_user_mutation
from app.utils.utc import to_utc_iso, utc_now_db

logger = logging.getLogger(__name__)

FOLDER_DISTILL_SCENARIO = "folder_distill_v1"
FOLDER_MIN_DISTILLED_MATERIALS = 2

FOLDER_SYSTEM_PROMPT = (
    "你是文件夹跨篇知识骨架汇聚器。输入是同一学习文件夹内多份资料（分章文档、电子书或讲义）已提炼的知识卡片与骨架。\n"
    "任务：打通同一文件夹下多篇文档之间的跨篇因果主线，归并出 4~8 个全局核心心智模型、跨篇概念演化链与诚实边界，避免按文件名机械复述。\n"
    "仅输出合法 JSON 对象，不加 Markdown 代码块：\n"
    '{"summary_index":"不超过300字的文件夹跨篇思维骨架常驻索引","mental_models":['
    '{"name":"...","mechanism":"...","when_to_use":"...","pitfalls":["..."]}],'
    '"concept_chain":["..."],"honest_limits":["..."]}'
)


def folder_scope_key(folder_path: str) -> str:
    norm = normalize_folder_path(folder_path)
    return f"folder:{hashlib.sha256(norm.encode('utf-8')).hexdigest()[:16]}"


async def list_folder_materials(
    db: AsyncSession,
    user_id: int,
    folder_path: str,
) -> tuple[str, list[Material]]:
    """Return normalized folder path and all owned non-exam materials inside it (including subfolders)."""
    norm = normalize_folder_path(folder_path)
    if not norm:
        return "", []
    all_mats = list((await db.scalars(
        select(Material)
        .where(Material.user_id == int(user_id))
        .order_by(Material.title.asc(), Material.id.asc())
    )).all())
    matched: list[Material] = []
    prefix = norm + " / "
    for m in all_mats:
        fp, _leaf, _disp = parse_material_folder_parts(m.title or "")
        fp_norm = normalize_folder_path(fp)
        if fp_norm == norm or fp_norm.startswith(prefix):
            if effective_role(m) != "exam":
                matched.append(m)
    return norm, matched


async def get_folder_distillation_overview(
    db: AsyncSession,
    user_id: int,
    folder_path: str,
) -> dict[str, Any]:
    """Return live cross-document progress and synthesized folder cognitive skeleton."""
    norm, mats = await list_folder_materials(db, user_id, folder_path)
    if not norm or not mats:
        return {
            "folder_path": norm or str(folder_path or "").strip(),
            "ready": False,
            "folder": None,
            "progress": {
                "status": "idle",
                "percent": 0,
                "total_materials": 0,
                "distilled_materials": 0,
                "running_count": 0,
                "queued_count": 0,
                "folder_synthesis_status": "idle",
                "label": "该文件夹下暂无可蒸馏资料",
                "detail": "",
                "can_trigger": False,
                "is_active": False,
            },
            "materials": [],
        }

    mat_ids = [int(m.id) for m in mats]
    f_scope = folder_scope_key(norm)

    distill_rows = list((await db.scalars(
        select(MaterialDistillation)
        .where(
            MaterialDistillation.user_id == int(user_id),
            MaterialDistillation.material_id.in_(mat_ids),
            MaterialDistillation.status != "reverted",
        )
        .order_by(MaterialDistillation.updated_at.desc(), MaterialDistillation.id.desc())
    )).all())

    folder_row: MaterialDistillation | None = None
    mat_best: dict[int, dict[str, Any]] = {}
    for r in distill_rows:
        if r.scope == "folder" and r.scope_key == f_scope and folder_row is None:
            folder_row = r
            continue
        if r.status not in ("auto_verified", "human_confirmed"):
            continue
        mid = int(r.material_id)
        slot = mat_best.setdefault(mid, {"book": None, "document": None, "chapters": 0, "summary": ""})
        if r.scope == "book" and slot["book"] is None:
            slot["book"] = r
            slot["summary"] = str(r.summary_index or "")[:200]
        elif r.scope == "document" and slot["document"] is None:
            slot["document"] = r
            if not slot["summary"]:
                slot["summary"] = str(r.summary_index or "")[:200]
        elif r.scope == "chapter":
            slot["chapters"] += 1
            if not slot["summary"]:
                slot["summary"] = str(r.summary_index or "")[:200]

    jobs = list((await db.scalars(
        select(AgentJob)
        .where(
            AgentJob.user_id == int(user_id),
            AgentJob.agent == CHAPTER_DISTILL_AGENT,
            AgentJob.status.in_(("pending", "running")),
        )
        .order_by(AgentJob.created_at.desc())
        .limit(200)
    )).all())

    folder_job: AgentJob | None = None
    active_mat_status: dict[int, str] = {}
    for j in jobs:
        jp = j.payload or {}
        if j.task == "distill_folder" and normalize_folder_path(str(jp.get("folder_path") or "")) == norm:
            if folder_job is None:
                folder_job = j
            continue
        try:
            jmid = int(jp.get("material_id") or 0)
        except (TypeError, ValueError):
            continue
        if jmid in mat_ids:
            if j.status == "running" or jmid not in active_mat_status:
                active_mat_status[jmid] = str(j.status)

    member_summaries: list[dict[str, Any]] = []
    distillable_total = 0
    distilled_count = 0
    running_count = 0
    queued_count = 0

    for m in mats:
        mid = int(m.id)
        _, _leaf, disp = parse_material_folder_parts(m.title or "")
        info = mat_best.get(mid)
        is_scanned = str(m.content_status or "") == "scanned" and len(str(m.content or "").strip()) < 120
        if is_scanned:
            m_status = "scanned"
        else:
            distillable_total += 1
            if info and (info["book"] is not None or info["document"] is not None or info["chapters"] > 0):
                m_status = "completed"
                distilled_count += 1
            elif active_mat_status.get(mid) == "running":
                m_status = "running"
                running_count += 1
            elif active_mat_status.get(mid) == "pending":
                m_status = "queued"
                queued_count += 1
            else:
                m_status = "idle"
        member_summaries.append({
            "material_id": mid,
            "title": disp or m.title,
            "status": m_status,
            "summary_index": info["summary"] if info else "",
            "chapters_distilled": info["chapters"] if info else 0,
            "has_book_skeleton": bool(info and info["book"] is not None),
        })

    if folder_row is not None and folder_row.status in ("auto_verified", "human_confirmed"):
        synth_status = "ready"
    elif folder_job is not None and folder_job.status == "running":
        synth_status = "running"
    elif folder_job is not None and folder_job.status == "pending":
        synth_status = "queued"
    elif distillable_total < FOLDER_MIN_DISTILLED_MATERIALS:
        synth_status = "not_needed"
    elif distilled_count < FOLDER_MIN_DISTILLED_MATERIALS:
        synth_status = "pending_materials"
    else:
        synth_status = "idle"

    if distillable_total == 0:
        pct, status = 0, "idle"
        label = "文件夹内暂无可蒸馏文本资料"
        detail = ""
        can_trigger = False
    else:
        need_synth = distillable_total >= FOLDER_MIN_DISTILLED_MATERIALS
        if need_synth:
            base = round(min(1.0, distilled_count / distillable_total) * 88)
            bonus = 12 if synth_status == "ready" else (7 if synth_status == "running" else (3 if synth_status == "queued" else 0))
            pct = 100 if (distilled_count >= distillable_total and synth_status == "ready") else min(99, base + bonus)
        else:
            pct = 100 if distilled_count >= distillable_total else (55 if running_count else (20 if queued_count else 0))

        if pct >= 100:
            status = "completed"
            label = f"文件夹跨篇蒸馏完成（{distilled_count}/{distillable_total} 份资料）"
        elif running_count > 0 or synth_status == "running":
            status = "running"
            label = (
                f"正在跨篇汇聚文件夹认知骨架…（{distilled_count}/{distillable_total} 份）"
                if synth_status == "running"
                else f"正在后台蒸馏文件夹资料…（已完成 {distilled_count}/{distillable_total} 份）"
            )
        elif queued_count > 0 or synth_status == "queued":
            status = "queued"
            label = f"文件夹蒸馏排队中（已完成 {distilled_count}/{distillable_total} 份）"
        elif distilled_count > 0:
            status = "partial"
            label = f"已蒸馏 {distilled_count}/{distillable_total} 份资料"
        else:
            status = "idle"
            label = f"尚未开始文件夹跨篇蒸馏（共 {distillable_total} 份资料）"

        if synth_status == "ready":
            mm_cnt = len(((folder_row.payload_json or {}).get("mental_models") or [])) if folder_row is not None else 0
            detail = f"跨篇合集骨架已合成（{mm_cnt} 个全局心智模型）" if mm_cnt else "跨篇合集骨架已合成"
        elif synth_status == "running":
            detail = "正在提炼跨文档心智模型与因果主链"
        elif synth_status == "queued":
            detail = "合集骨架合成已排队"
        elif synth_status == "pending_materials":
            need = max(1, FOLDER_MIN_DISTILLED_MATERIALS - distilled_count)
            detail = f"再完成 {need} 份资料即可自动合成跨篇总纲"
        else:
            detail = "点击即可一键蒸馏本文件夹全部资料并汇总跨篇心智模型"

        can_trigger = (
            (distillable_total - distilled_count - running_count - queued_count) > 0
            or (need_synth and distilled_count >= FOLDER_MIN_DISTILLED_MATERIALS and synth_status == "idle")
        )

    is_active = bool(running_count > 0 or queued_count > 0 or synth_status in ("running", "queued"))
    folder_dict = None
    if folder_row is not None:
        folder_dict = {
            "id": int(folder_row.id),
            "folder_path": norm,
            "status": folder_row.status,
            "summary_index": folder_row.summary_index or "",
            "payload": folder_row.payload_json or {},
            "updated_at": to_utc_iso(folder_row.updated_at),
        }

    return {
        "folder_path": norm,
        "ready": bool(folder_dict is not None or distilled_count > 0),
        "folder": folder_dict,
        "progress": {
            "status": status,
            "percent": int(pct),
            "total_materials": distillable_total,
            "distilled_materials": distilled_count,
            "running_count": running_count,
            "queued_count": queued_count,
            "folder_synthesis_status": synth_status,
            "label": label,
            "detail": detail,
            "can_trigger": can_trigger,
            "is_active": is_active,
        },
        "materials": member_summaries,
    }


async def queue_folder_distillation(
    db: AsyncSession,
    user_id: int,
    folder_path: str,
    *,
    force_retry: bool = False,
    now: datetime | None = None,
) -> int:
    """Queue un-distilled member materials inside a folder and enqueue cross-doc synthesis when ready."""
    current = now or utc_now_db()
    norm, mats = await list_folder_materials(db, user_id, folder_path)
    if not norm or not mats:
        return 0
    queued = 0
    for idx, m in enumerate(mats[:16]):
        if str(m.content_status or "") == "scanned" and len(str(m.content or "").strip()) < 120:
            continue
        added = await queue_book_background_chapters(
            db,
            int(user_id),
            int(m.id),
            initial_delay_seconds=0 if idx == 0 else idx * 12,
            stagger_seconds=12,
            force_retry=force_retry,
            now=current,
        )
        queued += added

    # Also enqueue folder synthesis job if >= FOLDER_MIN_DISTILLED_MATERIALS are already ready (or will be)
    overview = await get_folder_distillation_overview(db, user_id, norm)
    distilled_cnt = int(overview["progress"]["distilled_materials"])
    if distilled_cnt >= FOLDER_MIN_DISTILLED_MATERIALS or (len(mats) >= FOLDER_MIN_DISTILLED_MATERIALS and queued > 0):
        f_key = folder_scope_key(norm)
        run_key = f"folderdistill:{user_id}:{f_key}:{distilled_cnt}:{EXTRACTOR_VERSION}"
        existing_active = await db.scalar(
            select(AgentJob.id).where(
                AgentJob.user_id == int(user_id),
                AgentJob.agent == CHAPTER_DISTILL_AGENT,
                AgentJob.task == "distill_folder",
                AgentJob.status.in_(("pending", "running")),
                AgentJob.run_key.like(f"folderdistill:{user_id}:{f_key}:%"),
            ).limit(1)
        )
        if existing_active is None:
            same_key = await db.scalar(
                select(AgentJob).where(AgentJob.user_id == int(user_id), AgentJob.run_key == run_key).limit(1)
            )
            delay_s = 0 if distilled_cnt >= FOLDER_MIN_DISTILLED_MATERIALS else 90
            sched = current if delay_s == 0 else current + __import__("datetime").timedelta(seconds=delay_s)
            if same_key is not None:
                if force_retry or same_key.status == "failed":
                    same_key.status = "pending"
                    same_key.scheduled_for = sched
                    same_key.started_at = None
                    same_key.finished_at = None
                    same_key.result = None
                    same_key.payload = {"folder_path": norm, "anchor_material_id": int(mats[0].id)}
                    await db.flush()
                    queued += 1
            else:
                db.add(AgentJob(
                    id=uuid4().hex,
                    user_id=int(user_id),
                    agent=CHAPTER_DISTILL_AGENT,
                    task="distill_folder",
                    scenario=FOLDER_DISTILL_SCENARIO,
                    status="pending",
                    run_key=run_key,
                    payload={"folder_path": norm, "anchor_material_id": int(mats[0].id)},
                    scheduled_for=sched,
                    created_at=current,
                ))
                await db.flush()
                queued += 1
    return queued


async def run_folder_distillation(
    sessions,
    user_id: int,
    folder_path: str,
    *,
    now: datetime | None = None,
    provider_override=None,
    force: bool = False,
) -> dict[str, Any]:
    """Zero-lock cross-document Reduce synthesis across distilled materials in ``folder_path``."""
    current = now or utc_now_db()
    provider = provider_override
    owns_provider = False

    async with sessions() as db:
        cfg_fp, cfg_updated = await get_active_ai_config_state(db, user_id)
        if not force and await is_silent_agent_in_backoff(
            db, user_id, agent=CHAPTER_DISTILL_AGENT, now=current,
            config_fingerprint=cfg_fp, config_updated_at=cfg_updated,
        ):
            return {"status": "skipped", "reason": "backoff"}
        call_limit, token_limit = await get_effective_silent_daily_limits(db, user_id)
        budget = await get_agent_kernel_daily_budget(
            db, user_id, now=current,
            model_call_limit=call_limit,
            estimated_token_limit=token_limit,
        )
        if not force and (budget["remaining_model_calls"] <= 0 or budget["remaining_estimated_tokens"] < 3000):
            return {"status": "skipped", "reason": "budget_exhausted"}

        norm, mats = await list_folder_materials(db, user_id, folder_path)
        if not norm or not mats:
            return {"status": "skipped", "reason": "empty_folder"}

        mat_ids = [int(m.id) for m in mats]
        mat_title_map = {int(m.id): str(m.title or f"资料#{m.id}") for m in mats}
        rows = list((await db.scalars(
            select(MaterialDistillation)
            .where(
                MaterialDistillation.user_id == int(user_id),
                MaterialDistillation.material_id.in_(mat_ids),
                MaterialDistillation.scope.in_(("book", "document", "chapter")),
                MaterialDistillation.status.in_(("auto_verified", "human_confirmed")),
            )
            .order_by(MaterialDistillation.material_id.asc(), MaterialDistillation.updated_at.desc())
        )).all())

        per_mat: dict[int, dict[str, Any]] = {}
        for r in rows:
            mid = int(r.material_id)
            slot = per_mat.setdefault(mid, {"title": mat_title_map.get(mid, ""), "summary": "", "points": [], "hashes": []})
            slot["hashes"].append(r.source_hash)
            payload = r.payload_json if isinstance(r.payload_json, dict) else {}
            if r.scope == "book" and not slot["summary"]:
                slot["summary"] = str(r.summary_index or "")[:360]
                for mm in (payload.get("mental_models") or [])[:4]:
                    if isinstance(mm, dict) and mm.get("name"):
                        slot["points"].append(f"心智模型「{mm['name']}」：{str(mm.get('mechanism') or '')[:120]}")
            elif r.scope == "document" and not slot["summary"]:
                slot["summary"] = str(r.summary_index or "")[:360]
                for c in (payload.get("concepts") or [])[:4]:
                    if isinstance(c, dict) and c.get("title"):
                        slot["points"].append(f"{c['title']}：{str(c.get('supports') or '')[:110]}")
            elif r.scope == "chapter":
                if not slot["summary"]:
                    slot["summary"] = str(r.summary_index or "")[:240]
                for c in (payload.get("concepts") or [])[:2]:
                    if isinstance(c, dict) and c.get("title") and len(slot["points"]) < 5:
                        slot["points"].append(f"{c['title']}：{str(c.get('supports') or '')[:100]}")

        if len(per_mat) < FOLDER_MIN_DISTILLED_MATERIALS and not force:
            return {"status": "skipped", "reason": "insufficient_materials", "distilled_materials": len(per_mat)}
        if not per_mat:
            return {"status": "skipped", "reason": "no_distilled_inputs"}

        combined_hash = hashlib.sha256(
            "|".join(
                f"{mid}:{sorted(set(info['hashes']))[0] if info['hashes'] else ''}"
                for mid, info in sorted(per_mat.items())
            ).encode("utf-8")
        ).hexdigest()

        f_key = folder_scope_key(norm)
        anchor_mid = sorted(per_mat.keys())[0]
        existing_same = await db.scalar(
            select(MaterialDistillation.id).where(
                MaterialDistillation.user_id == int(user_id),
                MaterialDistillation.scope == "folder",
                MaterialDistillation.scope_key == f_key,
                MaterialDistillation.source_hash == combined_hash,
                MaterialDistillation.extractor_version == EXTRACTOR_VERSION,
            )
        )
        if existing_same is not None and not force:
            return {"status": "skipped", "reason": "already_distilled"}

        if provider is None:
            try:
                from app.ai.factory import AIProviderFactory
                provider = await AIProviderFactory.create_provider(db=db, user_id=user_id, scenario="coach")
                owns_provider = True
            except Exception:
                return {"status": "skipped", "reason": "no_provider"}

        source_ids = sorted(per_mat.keys())
        source_titles = [mat_title_map.get(mid, f"资料#{mid}") for mid in source_ids]
        prompt_items = [
            {
                "material_id": mid,
                "title": per_mat[mid]["title"],
                "summary": per_mat[mid]["summary"],
                "key_points": per_mat[mid]["points"][:5],
            }
            for mid in source_ids
        ]

    prompt_body = json.dumps({"folder_path": norm, "materials": prompt_items}, ensure_ascii=False)[:10000]
    model_name = str(getattr(provider, "model", type(provider).__name__))[:120]
    timeout = resolve_silent_timeout(
        provider,
        default_timeout=settings.SILENT_DISTILLATION_TIMEOUT_SECONDS,
        local_timeout=settings.SILENT_LOCAL_DISTILLATION_TIMEOUT_SECONDS,
    )
    reasoning_budget = max(4800, int(settings.SILENT_DISTILLATION_REASONING_MAX_TOKENS))
    try:
        raw_reply = await call_silent_chat(
            provider,
            [{"role": "user", "content": prompt_body}],
            system_prompt=FOLDER_SYSTEM_PROMPT,
            temperature=0.2,
            base_max_tokens=1600,
            reasoning_max_tokens=reasoning_budget,
            timeout=timeout,
        )
        parsed = BookDistillationOutput.model_validate(_sanitize_book_raw(parse_structured_json(raw_reply)))
        payload = {
            **parsed.model_dump(),
            "folder_path": norm,
            "source_material_ids": source_ids,
            "source_material_titles": source_titles,
        }
    except Exception as exc:
        err_code, _ = classify_silent_ai_failure(exc)
        logger.warning(
            "Silent distillation failed agent=%s task=%s scope_key=%s material_id=%s err=%s model=%s",
            CHAPTER_DISTILL_AGENT,
            "distill_folder",
            f_key,
            int(anchor_mid),
            err_code,
            model_name,
        )
        return {"status": "failed", "error": err_code, "provider_fingerprint": cfg_fp}
    finally:
        if owns_provider and provider is not None:
            await close_provider_safely(provider)

    async with sessions.begin() as db:
        await lock_user_mutation(db, user_id)
        existing_row = await db.scalar(
            select(MaterialDistillation).where(
                MaterialDistillation.user_id == int(user_id),
                MaterialDistillation.scope == "folder",
                MaterialDistillation.scope_key == f_key,
                MaterialDistillation.source_hash == combined_hash,
                MaterialDistillation.extractor_version == EXTRACTOR_VERSION,
            )
        )
        if existing_row is not None:
            existing_row.summary_index = payload.get("summary_index") or ""
            existing_row.payload_json = payload
            existing_row.model_name = model_name
            existing_row.updated_at = current
            row = existing_row
        else:
            row = MaterialDistillation(
                user_id=int(user_id),
                material_id=int(anchor_mid),
                chapter_id=None,
                scope="folder",
                scope_key=f_key,
                source_hash=combined_hash,
                extractor_version=EXTRACTOR_VERSION,
                status="auto_verified",
                summary_index=payload.get("summary_index") or "",
                payload_json=payload,
                model_name=model_name,
                created_at=current,
                updated_at=current,
            )
            db.add(row)
        await db.flush()
        return {"status": "completed", "distillation_id": int(row.id), "folder_path": norm}


def export_folder_distillation_skill_md(overview: dict[str, Any]) -> str:
    """Export folder-level cross-document cognitive skeleton + member summaries as portable SKILL.md."""
    folder_path = str(overview.get("folder_path") or "folder").strip()
    slug = re.sub(r"[^a-z0-9\u4e00-\u9fff-]+", "-", folder_path.lower()).strip("-")[:48] or "folder-skill"
    lines = [
        "---",
        f"name: {slug}",
        f"description: 「{folder_path}」文件夹跨篇综合知识骨架、全局心智模型与因果主链（由启问 Maieutor 静默蒸馏生成）。",
        "---",
        "",
        f"# 「{folder_path}」文件夹跨篇知识蒸馏 Skill",
        "",
    ]
    folder_obj = overview.get("folder") or {}
    payload = folder_obj.get("payload") or {}
    if folder_obj:
        lines.append("## 一、跨篇全局认知骨架")
        if folder_obj.get("summary_index"):
            lines.append(folder_obj["summary_index"])
            lines.append("")
        if payload.get("mental_models"):
            lines.append("### 核心心智模型")
            for mm in payload["mental_models"]:
                lines.append(f"- **{mm.get('name', '')}**：{mm.get('mechanism', '')}")
                if mm.get("when_to_use"):
                    lines.append(f"  - 适用场景：{mm['when_to_use']}")
                if mm.get("pitfalls"):
                    lines.append(f"  - 常见误区：{'；'.join(mm['pitfalls'])}")
            lines.append("")
        if payload.get("concept_chain"):
            lines.append("### 跨篇概念因果主链")
            for idx, chain in enumerate(payload["concept_chain"], 1):
                lines.append(f"{idx}. {chain}")
            lines.append("")
        if payload.get("honest_limits"):
            lines.append("### 适用边界（Honest Limits）")
            for lim in payload["honest_limits"]:
                lines.append(f"- {lim}")
            lines.append("")

    members = [m for m in (overview.get("materials") or []) if m.get("status") == "completed"]
    if members:
        lines.append("## 二、文件夹内各篇已蒸馏资料索引")
        for m in members:
            lines.append(f"- **{m.get('title', '')}**：{m.get('summary_index', '') or '已完成结构化知识卡片提炼'}")
        lines.append("")

    return "\n".join(lines).strip() + "\n"
