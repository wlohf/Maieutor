"""学习驾驶舱 / 掌握度地图 / 输出评估"""
from datetime import datetime, date
from typing import Optional, List, Dict, Any
import json
import logging
import re
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select, func
from sqlalchemy.orm import load_only
from types import SimpleNamespace
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.i18n import language_instruction, user_locale
from app.models.goal import Goal, Task
from app.models.question import ReviewSchedule, Question, WrongQuestion, QuizRecord
from app.models.pomodoro import Pomodoro
from app.models.material import Chapter, Material
from app.models.progress import MaterialProfile, OutputEvaluation
from app.ai.factory import AIProviderFactory
from app.auth import get_current_user
from app.utils.prompt_safety import wrap_untrusted_context
from app.utils.error_safety import redact_sensitive_text, safe_exception_summary
from app.models.user import User
from app.services.behavior_evidence_service import get_behavior_evidence
from app.services.coach_time_service import local_day_utc_bounds
from app.services.user_today import user_today
from app.services.task_completion import complete_task
from app.services.review_due_count import count_due_reviews, due_reviews_where
from app.services.material_learning_analysis import analyze_material
from app.services.chapter_mastery_service import get_chapter_masteries, CHAPTER_MASTERY_MODEL_VERSION
from app.services.open_learning_evidence import compute_wrong_question_metrics
from app.routers.wrong_questions import (
    compute_user_wrong_question_metrics,
    serialize_wrong_question_metrics,
)
from app.utils.sync import flush_sync_mutation
from app.utils.utc import utc_now_db, to_db_utc

router = APIRouter()
logger = logging.getLogger(__name__)


class OutputEvaluateRequest(BaseModel):
    task_id: int
    output_text: str
    rubric: Optional[str] = Field(default=None, max_length=1000)
    attempt_id: Optional[UUID] = None
    task_version: Optional[int] = Field(default=None, ge=1)
    mark_task_completed: bool = False
    study_session_id: Optional[int] = None


class OutputAssessment(BaseModel):
    score: int = Field(ge=0, le=100, strict=True)
    strengths: list[str]
    gaps: list[str]
    next_actions: list[str]
    verdict: str = Field(min_length=1)
    concepts: list[Any] = Field(default_factory=list)


class MaterialClassificationRequest(BaseModel):
    is_textbook: bool


class GenerateTasksRequest(BaseModel):
    # The path is authoritative; a redundant body material_id is optional.
    material_id: Optional[int] = None
    question_types: Optional[List[str]] = None
    days: int = 7


class AdaptiveReplanRequest(BaseModel):
    days: int = 7
    focus_mode: str = "balanced"  # balanced | weak_first | output_first


def _heuristic_profile(material: Material) -> Dict[str, Any]:
    title = (material.title or "").lower()
    content = (material.content or "")
    hit_words = ["教材", "课本", "chapter", "章节", "习题", "例题", "高等数学", "微积分"]
    score = 0.0
    for w in hit_words:
        if w in title or w in content[:2000].lower():
            score += 0.1
    score = max(0.0, min(0.95, score))
    is_textbook = score >= 0.35

    return {
        "is_textbook": is_textbook,
        "confidence": round(score, 2),
        "chapters": [],
    }


def _safe_parse_json_list(raw: str) -> List[dict]:
    text = (raw or "").strip()
    if not text:
        return []
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?", "", text, flags=re.IGNORECASE).strip()
        if text.endswith("```"):
            text = text[:-3].strip()
    try:
        obj = json.loads(text)
        if isinstance(obj, dict) and isinstance(obj.get("chapters"), list):
            return obj.get("chapters")
        if isinstance(obj, list):
            return obj
    except Exception:
        return []
    return []


async def _upsert_material_profile(
    material_id: int,
    is_textbook: bool,
    confidence: float,
    structure_obj: Dict[str, Any],
    source: str,
    db: AsyncSession,
) -> MaterialProfile:
    result = await db.execute(
        select(MaterialProfile).where(MaterialProfile.material_id == material_id)
    )
    row = result.scalar_one_or_none()
    payload = json.dumps(structure_obj, ensure_ascii=False)
    if not row:
        row = MaterialProfile(
            material_id=material_id,
            is_textbook=is_textbook,
            confidence=max(0.0, min(1.0, float(confidence))),
            source=source,
            structure_json=payload,
        )
        db.add(row)
    else:
        row.is_textbook = is_textbook
        row.confidence = max(0.0, min(1.0, float(confidence)))
        row.source = source
        row.structure_json = payload
    await db.flush()
    await db.refresh(row)
    return row


async def _sync_chapters_from_structure(material_id: int, chapters: List[dict], db: AsyncSession) -> int:
    created = 0
    if not chapters:
        return created

    existing_result = await db.execute(
        select(Chapter).where(Chapter.material_id == material_id)
    )
    existing = existing_result.scalars().all()
    existing_titles = {((c.title or "").strip()): c for c in existing}

    for idx, ch in enumerate(chapters):
        title = str(ch.get("title", "")).strip()
        if not title:
            continue
        key_points = ch.get("key_points", [])
        q_types = ch.get("question_types", [])
        content = ""
        if isinstance(key_points, list) and key_points:
            content += "知识点:\n" + "\n".join([f"- {str(x)}" for x in key_points[:12]])
        if isinstance(q_types, list) and q_types:
            content += "\n\n题型:\n" + "\n".join([f"- {str(x)}" for x in q_types[:12]])

        if title in existing_titles:
            item = existing_titles[title]
            if content:
                item.content = content
            if item.order_index is None:
                item.order_index = idx
        else:
            db.add(
                Chapter(
                    material_id=material_id,
                    title=title,
                    content=content or None,
                    order_index=idx,
                    mastery_level=0.0,
                )
            )
            created += 1
    await db.flush()
    return created


def _safe_parse_json(raw: str) -> Optional[dict]:
    text = (raw or "").strip()
    if not text:
        return None
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?", "", text, flags=re.IGNORECASE).strip()
        if text.endswith("```"):
            text = text[:-3].strip()
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except Exception:
        return None
    return None


def _fallback_eval(output_text: str) -> dict:
    length = len((output_text or "").strip())
    score = 35
    if length > 120:
        score += 20
    if length > 300:
        score += 20
    if re.search(r"\n\s*[-*]\s+", output_text or ""):
        score += 10
    if re.search(r"(总结|因此|所以|结论)", output_text or ""):
        score += 10
    score = max(0, min(100, score))
    verdict = "通过" if score >= 80 else ("接近通过" if score >= 65 else "需改进")
    return {
        "score": score,
        "strengths": ["内容基本完整" if length > 120 else "已经开始输出"],
        "gaps": ["结构还可更清晰", "建议补充关键术语和例子"] if score < 80 else ["可补充更多案例增强说服力"],
        "next_actions": ["按小标题重写一版", "补充1-2个具体例子", "对照资料修正术语"],
        "verdict": verdict,
    }


def _build_today_mission(
    *,
    due_reviews: list[ReviewSchedule],
    pending_today: list[Task],
    today_pomodoros: list[Pomodoro],
    today_minutes: int,
    completed_today_count: int,
) -> dict[str, Any]:
    """Pick one concrete next action so weak learners do not have to triage modules."""
    if due_reviews:
        count = min(len(due_reviews), 3)
        return {
            "kind": "review",
            "title": f"先清理 {count} 条到期复习",
            "reason": "到期复习会快速贬值，先做主动回忆，比继续刷新页面更有效。",
            "cta": "开始复习",
            "route": "/review",
            "estimated_minutes": 10 if count == 1 else 15,
            "active_recall_prompt": "先别看答案，用 30 秒说出你还记得什么；说不出来也算有效暴露薄弱点。",
        }
    if pending_today:
        task = pending_today[0]
        return {
            "kind": "task",
            "title": task.title,
            "reason": "今天只先推进一个任务，完成后再决定要不要继续。",
            "cta": "开始任务",
            "route": "/goals",
            "estimated_minutes": 25,
            "active_recall_prompt": "开始前先写一句：这个任务完成后，我应该能讲清楚什么？",
        }
    if not today_pomodoros:
        return {
            "kind": "focus",
            "title": "先做 10 分钟启动专注",
            "reason": "没有任务也先启动，弱自控场景下，开始比规划更重要。",
            "cta": "打开番茄钟",
            "route": "/pomodoro",
            "estimated_minutes": 10,
            "active_recall_prompt": "只选一个最小动作：读一页、整理一道错题，或复述一个概念。",
        }
    if completed_today_count > 0 or today_minutes > 0:
        return {
            "kind": "reflection",
            "title": "用 5 分钟写今天的费曼复盘",
            "reason": "今天已经有学习行为了，收尾时把知识讲成自己的话，明天才接得上。",
            "cta": "写复盘",
            "route": "/plans",
            "estimated_minutes": 5,
            "active_recall_prompt": "用 3 句话回答：我今天懂了什么？哪里还讲不顺？明天补哪一个缺口？",
        }
    return {
        "kind": "setup",
        "title": "先导入一份资料或 Demo",
        "reason": "还没有可执行的学习对象，先给系统一个材料，它才能生成任务和复习闭环。",
        "cta": "回到学习助手",
        "route": "/",
        "estimated_minutes": 3,
        "active_recall_prompt": "选择一份真正要学的资料，不要先配置系统。",
    }


@router.get("/dashboard")
async def get_learning_dashboard(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    now = utc_now_db()
    evidence = await get_behavior_evidence(db, int(current_user.id), days=1, now=now)
    today, today_start, today_end = local_day_utc_bounds(now, time_zone=evidence.time_zone)

    task_result = await db.execute(
        select(Task).join(Goal, Task.goal_id == Goal.id).where(
            Goal.user_id == current_user.id, Task.planned_date == today,
        ).options(load_only(Task.id, Task.title, Task.task_type, Task.status))
    )
    today_tasks = task_result.scalars().all()
    pending_today = [t for t in today_tasks if t.status in ("pending", "in_progress")]
    completed_today_count = int(await db.scalar(
        select(func.count(Task.id)).join(Goal, Task.goal_id == Goal.id).where(
            Goal.user_id == current_user.id, Task.status == "completed",
            Task.completed_at >= today_start, Task.completed_at < today_end,
        )
    ) or 0)

    review_result = await db.execute(
        select(ReviewSchedule).where(*due_reviews_where(int(current_user.id), now))
        .order_by(ReviewSchedule.scheduled_date, ReviewSchedule.id).limit(3)
        .options(load_only(ReviewSchedule.id))
    )
    due_reviews = review_result.scalars().all()
    due_review_count = await count_due_reviews(db, int(current_user.id), now)

    today_pomodoros = [r for r in evidence.records if r.included and r.outcome in {"completed", "early_done"}]
    today_minutes = round(evidence.metrics["actual_minutes"] or 0, 1)

    # 推荐动作（简单策略）
    actions = []
    for r in due_reviews[:3]:
        actions.append({"type": "review", "title": "完成到期复习任务", "item_id": r.id})
    for t in pending_today[:3]:
        actions.append({"type": "task", "title": t.title, "item_id": t.id})

    today_mission = _build_today_mission(
        due_reviews=due_reviews,
        pending_today=pending_today,
        today_pomodoros=today_pomodoros,
        today_minutes=today_minutes,
        completed_today_count=completed_today_count,
    )
    wrong_metrics, _ = await compute_user_wrong_question_metrics(db, int(current_user.id))

    return {
        "today": str(today),
        "today_task_count": len(today_tasks),
        "today_pending_count": len(pending_today),
        "today_completed_count": completed_today_count,
        "due_review_count": due_review_count,
        "today_pomodoro_count": len(today_pomodoros),
        "today_study_minutes": today_minutes,
        "time_zone": evidence.time_zone,
        "today_actual_minutes": evidence.metrics["actual_minutes"],
        "today_duration_unknown_count": evidence.metrics["unknown_actual_duration_count"],
        "evidence_quality": evidence.quality_counts,
        "wrong_question_metrics": serialize_wrong_question_metrics(wrong_metrics),
        "today_mission": today_mission,
        "recommended_actions": actions,
        "today_tasks": [
            {
                "id": t.id,
                "title": t.title,
                "task_type": t.task_type,
                "status": t.status,
            }
            for t in today_tasks
        ],
    }


class BatchStartLearningRequest(BaseModel):
    material_ids: List[int]


@router.post("/materials/batch-start-learning")
async def batch_start_learning_pipeline(
    body: BatchStartLearningRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Recognize chapters and offer drafts; never create a Goal or Task."""
    if not body.material_ids:
        raise HTTPException(status_code=400, detail="material_ids 不能为空")
    if len(body.material_ids) > 20:
        raise HTTPException(status_code=400, detail="单次批量学习最多 20 份资料")
    uid = int(current_user.id)
    results = []
    for material_id in dict.fromkeys(body.material_ids):
        material = await db.scalar(select(Material).where(
            Material.id == material_id, Material.user_id == uid,
        ))
        if material is None:
            results.append({"material_id": material_id,
                            "error": "资料不存在或无权访问", "proposal": None})
            continue
        title = material.title
        try:
            item = await analyze_material(db, uid, material_id)
            results.append({**item, "material_title": title})
            # One material per transaction; next item releases its read
            # snapshot before performing potentially slow AI operations.
            await db.commit()
        except HTTPException:
            await db.rollback()
            raise
        except Exception as exc:
            await db.rollback()
            results.append({"material_id": material_id, "material_title": title,
                            "error": redact_sensitive_text(exc), "proposal": None})
    return {"results": results, "total_tasks": 0}


@router.post("/materials/{material_id}/analyze")
async def analyze_material_for_progress(
    material_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """LP4 deterministic source analysis; Goal/Task writes require D1 confirm."""
    return await analyze_material(db, int(current_user.id), material_id)


@router.post("/materials/{material_id}/start-learning")
async def start_learning_pipeline(
    material_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return selectable, user-confirmable study plan; never create tasks."""
    return await analyze_material(db, int(current_user.id), material_id)


@router.put("/materials/{material_id}/classification")
async def set_material_classification(
    material_id: int,
    body: MaterialClassificationRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    mat_result = await db.execute(
        select(Material).where(Material.id == material_id, Material.user_id == current_user.id)
    )
    material = mat_result.scalar_one_or_none()
    if not material:
        raise HTTPException(status_code=404, detail="资料不存在")

    existing_result = await db.execute(
        select(MaterialProfile).where(MaterialProfile.material_id == material_id)
    )
    existing = existing_result.scalar_one_or_none()
    structure_obj = {}
    if existing and existing.structure_json:
        try:
            structure_obj = json.loads(existing.structure_json)
        except Exception:
            structure_obj = {}

    profile = await _upsert_material_profile(
        material_id=material_id,
        is_textbook=bool(body.is_textbook),
        confidence=1.0,
        structure_obj=structure_obj,
        source="manual",
        db=db,
    )

    return {
        "material_id": material_id,
        "is_textbook": bool(profile.is_textbook),
        "confidence": float(profile.confidence or 0.0),
        "source": profile.source,
    }


@router.get("/mastery-map")
async def get_mastery_map(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    mat_result = await db.execute(
        select(Material).where(Material.user_id == current_user.id)
    )
    materials = mat_result.scalars().all()

    chapter_result = await db.execute(
        select(Chapter).join(Material, Chapter.material_id == Material.id).where(Material.user_id == current_user.id)
    )
    chapters = chapter_result.scalars().all()

    by_material = {}
    for m in materials:
        by_material[m.id] = {
            "material_id": m.id,
            "material_title": m.title,
            "average_mastery": None,
            "mastery_model_version": CHAPTER_MASTERY_MODEL_VERSION,
            "chapter_count": 0,
            "chapters": [],
        }

    projections = await get_chapter_masteries(db, int(current_user.id), [ch.id for ch in chapters])
    for ch in chapters:
        item = by_material.get(ch.material_id)
        if not item:
            continue
        projection = projections[ch.id]
        level = projection["estimate"]
        band = "unknown" if level is None else ("weak" if level < 50 else ("medium" if level < 80 else "strong"))
        item["chapters"].append(
            {
                "chapter_id": ch.id,
                "chapter_title": ch.title,
                "mastery_level": level,
                "mastery_projection": projection,
                "band": band,
            }
        )

    result = []
    weak_points = []
    for _, item in by_material.items():
        if not item["chapters"]:
            continue
        levels = [c["mastery_level"] for c in item["chapters"]]
        item["average_mastery"] = round(sum(levels) / len(levels), 1) if all(level is not None for level in levels) else None
        item["chapter_count"] = len(item["chapters"])
        result.append(item)

        for c in item["chapters"]:
            if c["mastery_level"] is not None and c["mastery_level"] < 50:
                weak_points.append(
                    {
                        "material_title": item["material_title"],
                        "chapter_title": c["chapter_title"],
                        "mastery_level": c["mastery_level"],
                    }
                )

    weak_points.sort(key=lambda x: x["mastery_level"])

    return {
        "materials": result,
        "weak_points": weak_points[:20],
    }


def _weighted_progress(metrics: list[tuple[float | None, float]]) -> float | None:
    # Missing evidence must not silently turn another score into the entire result.
    active = [(value, weight) for value, weight in metrics if weight > 0]
    if not active or any(value is None for value, _ in active):
        return None
    total = sum(weight for _, weight in active)
    return round(sum(value * (weight / total) for value, weight in active), 1)


@router.get("/progress-engine")
async def get_progress_engine(
    include_non_textbook: bool = Query(False),
    w_chapter: float = Query(0.4, ge=0.0, le=1.0),
    w_quiz: float = Query(0.25, ge=0.0, le=1.0),
    w_wrong: float = Query(0.2, ge=0.0, le=1.0),
    w_output: float = Query(0.15, ge=0.0, le=1.0),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    mat_result = await db.execute(
        select(Material).where(Material.user_id == current_user.id)
        .options(load_only(Material.id, Material.title))
    )
    materials = mat_result.scalars().all()

    profile_result = await db.execute(
        select(MaterialProfile).where(MaterialProfile.material_id.in_([m.id for m in materials]))
    )
    profiles = profile_result.scalars().all()
    profile_map = {p.material_id: p for p in profiles}
    # Classification only inspects the first 2000 characters, and only for
    # materials without a saved profile. Never load every material body.
    unprofiled_ids = [m.id for m in materials if m.id not in profile_map]
    content_prefixes = dict((await db.execute(
        select(Material.id, func.substr(Material.content, 1, 2000)).where(
            Material.user_id == current_user.id, Material.id.in_(unprofiled_ids),
        )
    )).all()) if unprofiled_ids else {}

    chapter_result = await db.execute(
        select(Chapter).join(Material, Chapter.material_id == Material.id).where(Material.user_id == current_user.id)
        .options(load_only(Chapter.id, Chapter.material_id, Chapter.title, Chapter.order_index))
    )
    chapters = chapter_result.scalars().all()
    chapter_by_material: Dict[int, List[Chapter]] = {}
    for ch in chapters:
        chapter_by_material.setdefault(ch.material_id, []).append(ch)

    question_result = await db.execute(
        select(Question).where(Question.user_id == current_user.id)
        .options(load_only(Question.id, Question.chapter_id, Question.question_type))
    )
    questions = question_result.scalars().all()
    goal_result = await db.execute(
        select(Goal).where(Goal.user_id == current_user.id)
        .options(load_only(Goal.id, Goal.material_id))
    )
    goals = goal_result.scalars().all()
    goal_ids = [g.id for g in goals]
    task_result = await db.execute(
        select(Task).where(Task.goal_id.in_(goal_ids)).options(
            load_only(Task.id, Task.goal_id, Task.status, Task.task_type)) if goal_ids else select(Task).where(False)
    )
    tasks = task_result.scalars().all()
    # 只查询当前用户相关的答题记录（通过 question_id 关联）
    question_ids = {q.id for q in questions}
    quiz_result = await db.execute(
        select(QuizRecord).where(QuizRecord.question_id.in_(question_ids)).options(
            load_only(QuizRecord.id, QuizRecord.question_id, QuizRecord.is_correct)) if question_ids else select(QuizRecord).where(False)
    )
    quiz_records = quiz_result.scalars().all()
    wrong_result = await db.execute(
        select(WrongQuestion).where(WrongQuestion.user_id == current_user.id)
        .options(
            load_only(
                WrongQuestion.id,
                WrongQuestion.question_id,
                WrongQuestion.mastery_status,
                WrongQuestion.review_count,
                WrongQuestion.concept_id,
                WrongQuestion.retracted_at,
            )
        )
    )
    wrongs = wrong_result.scalars().all()
    account_wq_metrics, wq_progress_map = await compute_user_wrong_question_metrics(
        db, int(current_user.id), wrongs
    )
    # 只查询当前用户相关的输出评估（通过 task_id 关联）
    task_ids = {t.id for t in tasks}
    eval_result = await db.execute(
        select(OutputEvaluation).where(
            OutputEvaluation.user_id == current_user.id,
            OutputEvaluation.task_id.in_(task_ids),
            OutputEvaluation.score.is_not(None),
        ).options(load_only(OutputEvaluation.id, OutputEvaluation.task_id, OutputEvaluation.material_id,
                            OutputEvaluation.score, OutputEvaluation.created_at))
        .order_by(OutputEvaluation.created_at.desc(), OutputEvaluation.id.desc())
        if task_ids else select(OutputEvaluation).where(False)
    )
    # Revised answers replace the task score in aggregates; retries never add weight.
    latest_evaluations = {}
    for evaluation in eval_result.scalars().all():
        latest_evaluations.setdefault(evaluation.task_id, evaluation)
    evaluations = list(latest_evaluations.values())

    q_map = {q.id: q for q in questions}
    goal_material_map = {
        g.id: int(g.material_id)
        for g in goals
        if g.material_id is not None
    }
    tasks_by_material: Dict[int, List[Task]] = {}
    for t in tasks:
        mid = goal_material_map.get(int(t.goal_id or -1))
        if mid is None:
            continue
        tasks_by_material.setdefault(mid, []).append(t)

    chapter_projections = await get_chapter_masteries(db, int(current_user.id))
    questions_by_chapter = {}
    quiz_by_qid = {}
    wrongs_by_chapter = {}
    all_wrongs_by_chapter = {}
    wrongs_by_chapter_type = {}
    evaluations_by_material = {}
    for question in questions:
        questions_by_chapter.setdefault(question.chapter_id, []).append(question)
    for record in quiz_records:
        quiz_by_qid.setdefault(record.question_id, []).append(record)
    for wrong in wrongs:
        question = q_map.get(wrong.question_id)
        if question is not None:
            all_wrongs_by_chapter.setdefault(question.chapter_id, []).append(wrong)
            if wrong.retracted_at is None:
                wrongs_by_chapter.setdefault(question.chapter_id, []).append(wrong)
                key = (int(question.chapter_id), str(question.question_type or "unknown"))
                wrongs_by_chapter_type.setdefault(key, []).append(wrong)
    for evaluation in evaluations:
        evaluations_by_material.setdefault(int(evaluation.material_id or -1), []).append(evaluation)

    materials_out = []
    weighted_sum = 0.0
    total_weight = 0.0

    for m in materials:
        profile = profile_map.get(m.id)
        if profile:
            is_textbook = bool(profile.is_textbook)
            confidence_value = float(profile.confidence or 0.0)
        else:
            heuristic = _heuristic_profile(SimpleNamespace(title=m.title, content=content_prefixes.get(m.id)))
            is_textbook = bool(heuristic["is_textbook"])
            confidence_value = float(heuristic["confidence"])
        if not include_non_textbook and not is_textbook:
            continue

        m_chapters = chapter_by_material.get(m.id, [])
        chapter_levels = [chapter_projections[c.id]["estimate"] for c in m_chapters]
        chapter_known = bool(chapter_levels) and all(level is not None for level in chapter_levels)
        chapter_progress = round(sum(chapter_levels) / len(chapter_levels), 1) if chapter_known else None
        chapter_completion = round(
            (sum(1 for lv in chapter_levels if lv >= 80) / len(chapter_levels) * 100), 1
        ) if chapter_known else None

        m_chapter_ids = {c.id for c in m_chapters}
        m_questions = [q for chapter_id in m_chapter_ids for q in questions_by_chapter.get(chapter_id, [])]
        m_question_ids = {q.id for q in m_questions}
        m_quiz = [r for question_id in m_question_ids for r in quiz_by_qid.get(question_id, [])]
        correct_rate = 0.0
        if m_quiz:
            correct_rate = round(sum(1 for r in m_quiz if r.is_correct) / len(m_quiz) * 100, 1)

        # Compare against v1 on the same sample, but keep manual marks out of v2.
        question_type_coverage = 0.0
        legacy_coverage = 0.0
        if m_questions:
            chapter_type_scores: List[float] = []
            legacy_chapter_scores: List[float] = []
            for ch in m_chapters:
                ch_questions = questions_by_chapter.get(ch.id, [])
                if not ch_questions:
                    continue
                types = sorted({str(q.question_type or "unknown") for q in ch_questions})
                type_scores: List[float] = []
                legacy_type_scores: List[float] = []
                for qt in types:
                    q_ids = [int(q.id) for q in ch_questions if str(q.question_type or "unknown") == qt]
                    recs = [rec for qid in q_ids for rec in quiz_by_qid.get(qid, [])]
                    attempts = len(recs)
                    accuracy = (sum(1 for rec in recs if rec.is_correct) / attempts) if attempts > 0 else 0.0

                    type_wrongs = wrongs_by_chapter_type.get((int(ch.id), qt), [])
                    if type_wrongs:
                        mastered_ratio = sum(1 for w in type_wrongs if w.mastery_status == "mastered") / len(type_wrongs)
                    else:
                        mastered_ratio = 1.0

                    attempt_factor = min(1.0, attempts / 3.0)
                    quiz_score = accuracy * 100 * 0.6 + attempt_factor * 100 * 0.2
                    legacy_type_scores.append(quiz_score + mastered_ratio * 100 * 0.2)
                    verified_rate = compute_wrong_question_metrics(
                        [wq_progress_map[w.id] for w in type_wrongs]
                    ).latest_verified_pass_rate
                    # An empty type earns no free points for having no wrong questions.
                    type_scores.append(
                        quiz_score / 0.8 if verified_rate is None else quiz_score + verified_rate * 0.2
                    )

                if type_scores:
                    chapter_type_scores.append(sum(type_scores) / len(type_scores))
                    legacy_chapter_scores.append(sum(legacy_type_scores) / len(legacy_type_scores))

            if chapter_type_scores:
                question_type_coverage = round(sum(chapter_type_scores) / len(chapter_type_scores), 1)
                legacy_coverage = round(sum(legacy_chapter_scores) / len(legacy_chapter_scores), 1)

        m_all_wrongs = [w for chapter_id in m_chapter_ids for w in all_wrongs_by_chapter.get(chapter_id, [])]
        m_wrongs = [w for chapter_id in m_chapter_ids for w in wrongs_by_chapter.get(chapter_id, [])]
        # Legacy compatibility field ("标记比例"): kept for v1 callers; never conflate with L2 verification.
        wrong_fix_rate = 100.0
        if m_wrongs:
            wrong_fix_rate = round(sum(1 for w in m_wrongs if w.mastery_status == "mastered") / len(m_wrongs) * 100, 1)
        m_wq_metrics = compute_wrong_question_metrics(
            [wq_progress_map[int(w.id)] for w in m_all_wrongs]
        )

        m_evals = evaluations_by_material.get(m.id, [])
        output_score = round(sum(int(e.score or 0) for e in m_evals) / len(m_evals), 1) if m_evals else 0.0

        m_tasks = tasks_by_material.get(m.id, [])
        task_completion_rate = 0.0
        task_type_coverage = 0.0
        task_execution_quality = 0.0
        if m_tasks:
            completed_tasks = [t for t in m_tasks if t.status == "completed"]
            task_completion_rate = round(len(completed_tasks) / len(m_tasks) * 100, 1)

            active_task_types = {str(t.task_type or "learn") for t in m_tasks}
            completed_task_types = {str(t.task_type or "learn") for t in completed_tasks}
            if active_task_types:
                task_type_coverage = round(len(completed_task_types) / len(active_task_types) * 100, 1)

            task_execution_quality = round(task_completion_rate * 0.7 + task_type_coverage * 0.3, 1)

        # v2: only actual quiz attempts enter the quiz component. Task execution
        # stays visible separately and cannot stand in for a verified correction.
        chapter_metric = round(chapter_progress * 0.7 + chapter_completion * 0.3, 1) if chapter_known else None
        overall = _weighted_progress([
            (chapter_metric, w_chapter),
            (round(correct_rate * 0.6 + question_type_coverage * 0.4, 1), w_quiz if m_quiz else 0.0),
            (m_wq_metrics.latest_verified_pass_rate, w_wrong if m_wrongs else 0.0),
            (output_score, w_output if m_evals else 0.0),
        ])
        legacy_overall = _weighted_progress([
            (chapter_metric, w_chapter),
            (round(correct_rate * 0.6 + legacy_coverage * 0.4, 1), w_quiz if m_questions else 0.0),
            (round(wrong_fix_rate * 0.7 + task_execution_quality * 0.3, 1), w_wrong if (m_wrongs or m_tasks) else 0.0),
            (output_score, w_output if m_evals else 0.0),
        ])

        structure = {}
        if profile and profile.structure_json:
            try:
                structure = json.loads(profile.structure_json)
            except Exception:
                structure = {}

        chapter_items = [
            {
                "chapter_id": c.id,
                "chapter_title": c.title,
                "mastery_level": chapter_projections[c.id]["estimate"],
                "mastery_projection": chapter_projections[c.id],
            }
            for c in sorted(m_chapters, key=lambda x: int(x.order_index or 0))
        ]

        item_weight = max(1, len(m_chapters))
        if overall is not None:
            weighted_sum += overall * item_weight
            total_weight += item_weight

        materials_out.append(
            {
                "material_id": m.id,
                "title": m.title,
                "is_textbook": is_textbook,
                "profile_source": profile.source if profile else None,
                "textbook_confidence": confidence_value,
                "chapter_count": len(m_chapters),
                "chapter_progress": chapter_progress,
                "chapter_completion": chapter_completion,
                "mastery_model_version": CHAPTER_MASTERY_MODEL_VERSION,
                "mastery_reason": None if chapter_known else "evidence_insufficient",
                "practice_correct_rate": correct_rate,
                "question_type_coverage": question_type_coverage,
                "wrong_fix_rate": wrong_fix_rate,
                "wrong_fix_rate_label": "标记比例",
                "wrong_question_metrics": serialize_wrong_question_metrics(m_wq_metrics),
                "task_completion_rate": task_completion_rate,
                "task_type_coverage": task_type_coverage,
                "task_execution_quality": task_execution_quality,
                "output_quality": output_score,
                "overall_progress": overall,
                "legacy_progress": {
                    "version": "progress-marked-v1",
                    "overall_progress": legacy_overall,
                    "question_type_coverage": legacy_coverage,
                },
                "chapter_items": chapter_items,
                "structure": structure,
            }
        )

    materials_out.sort(key=lambda x: (x["overall_progress"] is None, x["overall_progress"] or 0))
    total_progress = (round(weighted_sum / total_weight, 1)
                      if total_weight > 0 and all(item["overall_progress"] is not None for item in materials_out) else None)

    return {
        "total_progress": total_progress,
        "progress_version": "progress-verified-v2",
        "material_count": len(materials_out),
        "weights": {
            "chapter": w_chapter,
            "quiz": w_quiz,
            "wrong": w_wrong,
            "output": w_output,
        },
        "wrong_question_metrics": serialize_wrong_question_metrics(account_wq_metrics),
        "materials": materials_out,
    }


@router.get("/progress-engine/materials/{material_id}/plan")
async def get_material_learning_plan(
    material_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    mat_result = await db.execute(
        select(Material).where(Material.id == material_id, Material.user_id == current_user.id)
    )
    material = mat_result.scalar_one_or_none()
    if not material:
        raise HTTPException(status_code=404, detail="资料不存在")

    chapter_result = await db.execute(
        select(Chapter).where(Chapter.material_id == material_id)
    )
    chapters = chapter_result.scalars().all()

    question_result = await db.execute(
        select(Question).where(Question.user_id == current_user.id)
    )
    questions = question_result.scalars().all()
    wrong_result = await db.execute(
        select(WrongQuestion).where(WrongQuestion.user_id == current_user.id)
    )
    all_wrongs = wrong_result.scalars().all()
    wrongs = [w for w in all_wrongs if w.retracted_at is None]
    _, wq_progress_map = await compute_user_wrong_question_metrics(
        db, int(current_user.id), all_wrongs
    )
    q_map = {q.id: q for q in questions}
    chapter_id_set = {c.id for c in chapters}
    mat_all_wrongs = [
        w for w in all_wrongs
        if q_map.get(w.question_id) and q_map[w.question_id].chapter_id in chapter_id_set
    ]
    mat_wq_metrics = compute_wrong_question_metrics(
        [wq_progress_map[int(w.id)] for w in mat_all_wrongs]
    )

    # Unknown mastery is not a failing score. Use real wrong-question counts
    # and stable chapter order until a calibrated projection is available.
    chapter_projections = await get_chapter_masteries(db, int(current_user.id), [ch.id for ch in chapters])
    chapter_path = []
    for ch in chapters:
        ch_questions = [q for q in questions if q.chapter_id == ch.id]
        q_types = sorted({str(q.question_type or "unknown") for q in ch_questions})
        ch_wrongs = [w for w in wrongs if q_map.get(w.question_id) and q_map[w.question_id].chapter_id == ch.id]
        chapter_path.append(
            {
                "chapter_id": ch.id,
                "chapter_title": ch.title,
                "mastery_level": chapter_projections[ch.id]["estimate"],
                "mastery_projection": chapter_projections[ch.id],
                "question_count": len(ch_questions),
                "question_types": q_types,
                "wrong_count": len(ch_wrongs),
                "priority": ("high" if ch_wrongs else "unverified") if chapter_projections[ch.id]["estimate"] is None else (
                    "high" if chapter_projections[ch.id]["estimate"] < 50 else ("medium" if chapter_projections[ch.id]["estimate"] < 80 else "low")),
            }
        )
    chapter_path.sort(key=lambda x: (-x["wrong_count"], x["mastery_level"] is None, x["mastery_level"] or 0))

    # 题型训练包：按错题与题型聚合
    type_stats: Dict[str, Dict[str, Any]] = {}
    for q in questions:
        if q.chapter_id not in {c.id for c in chapters}:
            continue
        t = str(q.question_type or "unknown")
        stat = type_stats.setdefault(t, {"question_type": t, "total": 0, "wrong": 0, "chapters": set()})
        stat["total"] += 1
        stat["chapters"].add(q.chapter_id)

    wrong_q_ids = {w.question_id for w in wrongs}
    for q in questions:
        if q.id in wrong_q_ids and q.chapter_id in {c.id for c in chapters}:
            t = str(q.question_type or "unknown")
            if t in type_stats:
                type_stats[t]["wrong"] += 1

    training_pack = []
    for _, stat in type_stats.items():
        total = int(stat["total"] or 0)
        wrong = int(stat["wrong"] or 0)
        difficulty = "high" if wrong >= max(2, int(total * 0.3)) else ("medium" if wrong > 0 else "low")
        training_pack.append(
            {
                "question_type": stat["question_type"],
                "total": total,
                "wrong": wrong,
                "difficulty": difficulty,
                "suggest_count": 10 if difficulty == "high" else (6 if difficulty == "medium" else 3),
            }
        )

    training_pack.sort(key=lambda x: (x["wrong"], x["total"]), reverse=True)

    return {
        "material_id": material_id,
        "material_title": material.title,
        "chapter_path": chapter_path,
        "training_pack": training_pack,
        "wrong_question_metrics": serialize_wrong_question_metrics(mat_wq_metrics),
    }


@router.post("/progress-engine/materials/{material_id}/generate-training-tasks")
async def generate_training_tasks(
    material_id: int,
    body: Optional[GenerateTasksRequest] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Suggest a training task batch, creating neither Goals nor Tasks."""
    from app.services.progress_plan_proposals import prepare_bulk_tasks
    user_id = int(current_user.id)
    plan = await get_material_learning_plan(material_id, db, current_user)
    types = set(body.question_types if body and body.question_types else [])
    today = await user_today(db, user_id)
    en = await user_locale(db, user_id) == "en-US"
    desired = []
    for item in plan['training_pack']:
        kind = str(item.get('question_type', 'unknown'))
        if types and kind not in types:
            continue
        amount = item.get('suggest_count', 5)
        wrong = item.get('wrong', 0)
        desired.append({
            'title': (f"Practice {kind}: {amount} questions" if en
                      else f"题型训练：{kind}（{amount}题）"),
            'description': (f"Suggested: {amount} questions; mistakes: {wrong}"
                            if en else f"建议训练数量：{amount}；当前错题：{wrong}"),
            'task_type': 'practice', 'planned_date': today.isoformat(),
        })
    # Drop the read snapshot before the serialized write. On SQLite two
    # concurrent read-then-UPDATES would otherwise contend upgrading locks.
    await db.rollback()
    return await prepare_bulk_tasks(db, user_id, material_id,
                                    'training_tasks', desired)


@router.post("/progress-engine/materials/{material_id}/generate-7day-plan")
async def generate_7day_plan(
    material_id: int,
    days: int = Query(7, ge=3, le=14),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Show the exact 7-day batch for approval; no automatic Goals/Tasks."""
    from app.services.progress_plan_proposals import prepare_bulk_tasks
    user_id = int(current_user.id)
    plan = await get_material_learning_plan(material_id, db, current_user)
    path = plan['chapter_path']
    today = await user_today(db, user_id)
    en = await user_locale(db, user_id) == "en-US"
    desired = []
    for i in range(days if path else 0):
        chapter = path[i % len(path)]
        level = chapter['mastery_level']
        description = ((f"Current mastery estimate {round(level)}%; start with frequently missed questions" if en
                        else f"掌握度 {round(level)}%；建议先处理该章节高频错题") if level is not None else
                       ("Chapter mastery needs more practice and review to verify; start with frequently missed questions" if en
                        else "章节掌握情况仍待更多练习与复习验证；建议先处理该章节高频错题"))
        desired.append({
            'title': (f"Day {i+1}: Study {chapter['chapter_title']}" if en
                      else f"第{i+1}天：学习 {chapter['chapter_title']}"),
            'description': description,
            'chapter_id': chapter['chapter_id'], 'task_type': 'learn',
            'planned_date': date.fromordinal(today.toordinal() + i).isoformat(),
        })
    await db.rollback()
    result = await prepare_bulk_tasks(db, user_id, material_id,
                                      'seven_day', desired)
    return {**result, 'days': days}


@router.post("/progress-engine/materials/{material_id}/adaptive-replan")
async def adaptive_replan(
    material_id: int,
    body: AdaptiveReplanRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Preview each old/new Task date. Confirm is a separate versioned write."""
    from app.services.progress_plan_proposals import prepare_reschedule
    days = max(3, min(14, int(body.days or 7)))
    mode = body.focus_mode if body.focus_mode in (
        'balanced', 'weak_first', 'output_first'
    ) else 'balanced'
    return await prepare_reschedule(db, int(current_user.id), material_id,
                                    days, mode)


@router.post("/evaluate-output")
async def evaluate_output(
    body: OutputEvaluateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.services.evaluation_service import (
        EVALUATION_PATH, evaluation_snapshot, matched_concepts,
        owned_task, owned_live_session, record_evaluation_evidence, evaluation_item,
    )
    from app.services.review_attempts import (
        replay_review_attempt, reserve_review_attempt, finish_review_attempt,
    )
    from app.services.chapter_mastery_service import get_chapter_mastery
    from app.utils.mutation_lock import lock_user_mutation
    from app.utils.sync import _canonical_json, require_matching_version
    import hashlib

    uid = int(current_user.id)
    if not body.output_text.strip():
        raise HTTPException(400, "output_text 不能为空")
    if body.attempt_id is not None:
        replay = await replay_review_attempt(db, uid, EVALUATION_PATH, body)
        if replay is not None:
            return replay
    snapshot = await evaluation_snapshot(db, uid, body)
    locale = await user_locale(db, uid)
    reference_instruction = {
        "chapter_text": "对照资料原文判断准确性；资料里没有的内容不算错，也不算覆盖。",
        "key_points": "对照章节要点判断准确性与覆盖程度。",
        "task_only": "没有对照资料，只评估表达是否清楚、完整、有没有明显错误。",
    }[snapshot["grounding"]]
    prompt = (
        "请作为学习教练评估用户产出。只返回 JSON："
        '{"score":0-100,"strengths":[...],"gaps":[...],"next_actions":[...],'
        '"verdict":"通过|接近通过|需改进","concepts":[{"name":"...","verdict":"covered|partial|missing|wrong"}]}\n'
        "strengths/gaps/next_actions 各给2-4条，简短可执行。"
        "concepts 只使用提供的概念名，分别判断；没有把握的概念可以不返回。\n"
        + reference_instruction + "\n"
        + wrap_untrusted_context(
            "评估资料与用户产出",
            f"任务标题：{snapshot['task_title']}\n任务类型：{snapshot['task_type']}\n"
            f"章节：{snapshot['chapter_title'] or ''}\n评估标准：{snapshot['rubric']}\n"
            f"资料：{snapshot['reference_text']}\n"
            f"概念：{json.dumps(snapshot['concepts'], ensure_ascii=False)}\n"
            f"用户产出：{snapshot['output_text']}",
            source=f"task:{snapshot['task_id']}",
        )
    )
    try:
        provider = await AIProviderFactory.create_provider(
            db=db, scenario="output_evaluate", user_id=uid,
        )
        evaluator = {"provider": str(getattr(provider, "provider_name", provider.__class__.__name__)),
                     "model": str(getattr(provider, "model", "unknown")),
                     "prompt_version": "task-eval-v2"}
    except Exception as exc:
        await db.rollback()
        raise HTTPException(503, "AI 评估暂不可用，本次未评分或修改任务，请稍后重试") from exc
    # All ORM values needed by the provider have been copied to plain snapshots.
    # Never retain even a read transaction during external model I/O.
    await db.rollback()
    try:
        raw = await provider.chat(
            messages=[{"role": "user", "content": prompt}],
            system_prompt="你是严格的学习评估器，只返回 JSON。\n" + language_instruction(locale),
            temperature=0.2,
        )
        parsed = _safe_parse_json(raw)
        if isinstance(parsed, dict) and not isinstance(parsed.get("concepts", []), list):
            parsed["concepts"] = []
        assessment = OutputAssessment.model_validate(parsed).model_dump()
    except Exception as exc:
        raise HTTPException(503, "AI 评估暂不可用，本次未评分或修改任务，请稍后重试") from exc

    operation = None
    if body.attempt_id is not None:
        operation = await reserve_review_attempt(db, uid, EVALUATION_PATH, body)
        if operation.replay is not None:
            return operation.replay
    else:
        await lock_user_mutation(db, uid)
    # Re-read after the write reservation, including current ownership, session
    # liveness, task version and exact reference/context. A stale result cannot
    # overwrite edits made while the model was running.
    fresh = await evaluation_snapshot(db, uid, body)
    require_matching_version(fresh["task_version"], str(snapshot["task_version"]))
    if any(fresh[key] != snapshot[key] for key in (
            "goal_id", "material_id", "chapter_id", "reference_text", "source_ref", "concepts")):
        raise HTTPException(409, "评估依据已更新，请重新提交")
    task, _ = await owned_task(db, uid, body.task_id)
    session = await owned_live_session(db, uid, task.id, body.study_session_id)
    before = await get_chapter_mastery(db, uid, snapshot["chapter_id"]) if snapshot["chapter_id"] else None
    row = OutputEvaluation(
        user_id=uid, attempt_id=str(body.attempt_id) if body.attempt_id else None,
        request_fingerprint=hashlib.sha256(_canonical_json(body.model_dump(mode="json")).encode()).hexdigest(),
        task_id=task.id, material_id=snapshot["material_id"],
        chapter_id=snapshot["chapter_id"], study_session_id=body.study_session_id,
        output_text=snapshot["output_text"], rubric=snapshot["rubric"],
        grounding=snapshot["grounding"], source_ref=snapshot["source_ref"], evaluator=evaluator,
        score=assessment["score"], verdict=assessment["verdict"],
        strengths=json.dumps(assessment["strengths"], ensure_ascii=False),
        gaps=json.dumps(assessment["gaps"], ensure_ascii=False),
        next_actions=json.dumps(assessment["next_actions"], ensure_ascii=False),
        passed=assessment["score"] >= 80, completed_task=False,
        concept_results=matched_concepts(assessment["concepts"], snapshot["concepts"]),
    )
    db.add(row)
    await db.flush()
    evidence_count = await record_evaluation_evidence(db, uid, row, snapshot)
    after = await get_chapter_mastery(db, uid, snapshot["chapter_id"]) if snapshot["chapter_id"] else None
    from app.services.feedback_continuity import evaluation_comparison, evaluation_next_step, reference_signature
    comparison = await evaluation_comparison(db, uid, row, snapshot)
    row.assessment_meta = {
        "comparison": comparison, "reference_signature": reference_signature(snapshot),
        "chapter_content_hash": snapshot["chapter_content_hash"],
        "task_title": snapshot["task_title"], "chapter_title": snapshot["chapter_title"],
        "mastery_reason": (after["reason"] if after else "no_chapter"),
        "mastery_model_version": after["model_version"] if after else None,
        "projection": after, "projection_before": before, "evidence_count": evidence_count,
    }
    if evidence_count and before and after and (
            before["model_version"] == after["model_version"]
            and not before["evidence_insufficient"] and not after["evidence_insufficient"]
            and before["estimate"] is not None and after["estimate"] is not None):
        row.mastery_before, row.mastery_after = before["estimate"], after["estimate"]
    completion = None
    if row.passed and body.mark_task_completed:
        completion = await complete_task(db, uid, task, source="evaluation")
        row.completed_task = completion.newly_completed
    elif not row.passed and task.status == "pending":
        task.status = "in_progress"
        await flush_sync_mutation(db)
    if session is not None:
        from app.services.study_session_service import close_active_session
        await close_active_session(db, uid, session, "evaluated")
    await db.flush()
    await db.refresh(task)
    row.assessment_meta = {**row.assessment_meta, "next_step": await evaluation_next_step(db, uid, row)}
    if not row.passed:
        # Phase 4 T4.1: auto-schedule <=2 light remediation tasks + 48h retest by default
        # unless the goal explicitly opted out (auto_schedule=False).
        from app.services.outcome_service import policy_for, schedule_bounded_remediation
        outcome_policy = await policy_for(db, uid, task.goal_id)
        if outcome_policy is None or outcome_policy.auto_schedule:
            try:
                async with db.begin_nested():
                    bounded_plan = await schedule_bounded_remediation(db, uid, row)
                row.assessment_meta = {**row.assessment_meta,
                                       "bounded_remediation": bounded_plan}
            except Exception as exc:
                logger.warning("目标驱动补学自动安排失败，保留已有评估记录: %s", type(exc).__name__)
    await db.flush()
    await db.refresh(row)
    from app.routers.goals import _task_item
    response = {
        **evaluation_item(row), "task": _task_item(task),
        "day_progress": (
            {"done": completion.day_done, "total": completion.day_total,
             "all_done_now": completion.day_all_done_now}
            if completion is not None else None
        ),
    }
    if operation is not None:
        return await finish_review_attempt(db, operation, response)
    return response


@router.get("/evaluations")
async def evaluation_history(
    task_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.services.evaluation_service import owned_task, evaluation_item
    uid = int(current_user.id)
    task, _goal = await owned_task(db, uid, task_id)
    rows = (await db.scalars(select(OutputEvaluation).where(
        OutputEvaluation.user_id == uid, OutputEvaluation.task_id == task_id,
    ).order_by(OutputEvaluation.created_at.desc(), OutputEvaluation.id.desc()).limit(20))).all()
    items = [evaluation_item(row) for row in rows]
    if items:
        # Historical evidence stays immutable; navigation uses the current schedule.
        from app.services.feedback_continuity import evaluation_next_step
        from app.routers.goals import _task_item
        items[0]["next_step"] = await evaluation_next_step(db, uid, rows[0])
        items[0]["task"] = _task_item(task)
    return {"evaluations": items}


@router.get("/chapters/{chapter_id}/mastery")
async def chapter_mastery(
    chapter_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.services.chapter_mastery_service import get_chapter_mastery
    return await get_chapter_mastery(db, int(current_user.id), chapter_id)
