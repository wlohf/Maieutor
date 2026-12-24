"""系统相关路由：版本与更新检查"""
from __future__ import annotations
from app.services.user_today import user_today
from app.utils.utc import utc_today

from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional
import hashlib
import hmac
import json
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.demo import SEED_ZH, SEED_EN, get_seed
from app.i18n import t, user_locale
from app.config import settings
from app.database import get_db
from app.models.anki import AnkiCard
from app.models.chat import ChatConversation, ChatMessage, ChatProject, ChatProjectMaterial
from app.models.daily_plan import DailyPlan
from app.models.goal import Goal, Task
from app.models.learning_event import LearningEvent
from app.models.material import Chapter, Material
from app.models.memory import UserMemory
from app.models.motivation import MotivationQuote
from app.models.note import Note
from app.models.session import StudySession
from app.models.pomodoro import Pomodoro
from app.models.question import Question, ReviewSchedule, WrongQuestion
from app.models.user import User
from app.services.knowledge_source_service import register_material_source, register_note_source
from app.services.notification_service import record_notification
from app.utils.error_safety import safe_exception_summary
from app.utils.utc import to_utc_iso, utc_now_db

MAX_UPDATE_MANIFEST_BYTES = 256 * 1024


def _safe_https_update_url(raw: object) -> Optional[str]:
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned or len(cleaned) > 2000 or any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        return None
    try:
        parsed = urlsplit(cleaned)
    except ValueError:
        return None
    if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None or parsed.password is not None:
        return None
    return cleaned

router = APIRouter()


class PublicConfigOut(BaseModel):
    app_name: str
    source_code_url: str
    license: str
    ai_setup_guide_url: str = ""
    ai_setup_guide_name: str = ""
    ai_setup_guide_base_url: str = ""
    community_group_text: str = ""
    mcp_public_url: str = ""
    registration_mode: str = "open"
    email_enabled: bool = False
    email_reset_minutes: int = 30
    first_user: bool = False


class DemoPrefillRequest(BaseModel):
    code: str = Field(min_length=1, max_length=256)


class DemoPrefillOut(BaseModel):
    username: str
    password: str


@router.get("/public-config", response_model=PublicConfigOut)
async def public_config(db: AsyncSession = Depends(get_db)) -> PublicConfigOut:
    """Public login controls are read-only and reveal no account identities."""
    from app.services.account_service import registration_mode
    from app.services.mailer import mail_enabled
    mode, _ = await registration_mode(db)
    first_user = not bool(await db.scalar(select(User.id).limit(1)))
    return PublicConfigOut(
        registration_mode=mode, first_user=first_user,
        email_enabled=mail_enabled(),
        email_reset_minutes=settings.EMAIL_RESET_TOKEN_MINUTES,
        app_name="启问",
        source_code_url=settings.SOURCE_CODE_URL,
        license="MIT",
        ai_setup_guide_url=settings.AI_SETUP_GUIDE_URL,
        ai_setup_guide_name=settings.AI_SETUP_GUIDE_NAME,
        ai_setup_guide_base_url=settings.AI_SETUP_GUIDE_BASE_URL,
        community_group_text=settings.COMMUNITY_GROUP_TEXT,
        mcp_public_url=(settings.MCP_PUBLIC_URL or (settings.PUBLIC_BASE_URL.rstrip('/') + '/api/mcp'
                        if settings.MCP_ENABLED and settings.PUBLIC_BASE_URL.startswith('https://') else '')),
    )


@router.post("/demo-prefill", response_model=DemoPrefillOut)
async def demo_prefill(body: DemoPrefillRequest, response: Response) -> DemoPrefillOut:
    """Return showcase credentials ONLY when caller presents the exact exclusive access code."""
    response.headers["Cache-Control"] = "no-store"
    expected_key = str(settings.PUBLIC_DEMO_ACCESS_KEY or "").strip()
    demo_user = str(settings.PUBLIC_DEMO_LOGIN_USERNAME or "").strip()
    demo_pass = str(settings.PUBLIC_DEMO_LOGIN_PASSWORD or "").strip()
    submitted = body.code.strip()
    if not expected_key or not demo_user or not demo_pass or not submitted:
        raise HTTPException(status_code=404, detail="专属演示入口未开启或链接无效")
    if not hmac.compare_digest(submitted.encode("utf-8"), expected_key.encode("utf-8")):
        raise HTTPException(status_code=403, detail="专属演示链接无效或已过期")
    return DemoPrefillOut(username=demo_user, password=demo_pass)


class VersionInfoOut(BaseModel):
    app_name: str
    current_version: str
    checked_at: str


class UpdateInfoOut(BaseModel):
    has_update: bool
    current_version: str
    latest_version: Optional[str] = None
    release_notes: Optional[str] = None
    release_page: Optional[str] = None
    download_url: Optional[str] = None
    published_at: Optional[str] = None
    checked_at: str


class OnboardingStatusOut(BaseModel):
    has_content: bool
    demo_seeded: bool
    auto_show_seen: bool
    counts: dict[str, int]
    suggested_next_steps: list[str]
    stage: str
    stage_label: str
    completed_steps: list[str]


class DemoSeedOut(BaseModel):
    ok: bool
    already_seeded: bool
    message: str
    created: dict[str, int]


_DEMO_MARKER_KEY = "demo_mnemox_seeded"
_ONBOARDING_AUTO_SHOWN_KEY = "onboarding_auto_shown"
_DEMO_MATERIAL_TITLE = "Demo：主动学习与记忆方法速览"


async def _count_for_user(db: AsyncSession, model: Any, user_id: int) -> int:
    result = await db.execute(select(func.count()).select_from(model).where(model.user_id == user_id))
    return int(result.scalar() or 0)


async def _get_onboarding_counts(db: AsyncSession, user_id: int) -> dict[str, int]:
    return {
        "materials": await _count_for_user(db, Material, user_id),
        "goals": await _count_for_user(db, Goal, user_id),
        "notes": await _count_for_user(db, Note, user_id),
        "pomodoros": await _count_for_user(db, Pomodoro, user_id),
        "wrong_questions": await _count_for_user(db, WrongQuestion, user_id),
        "anki_cards": await _count_for_user(db, AnkiCard, user_id),
        "memories": await _count_for_user(db, UserMemory, user_id),
    }


async def _is_demo_seeded(db: AsyncSession, user_id: int) -> bool:
    result = await db.execute(
        select(UserMemory.id).where(UserMemory.user_id == user_id, UserMemory.memory_key == _DEMO_MARKER_KEY)
    )
    if result.scalar_one_or_none() is not None:
        return True
    material_result = await db.execute(
        select(Material.id).where(Material.user_id == user_id, Material.title.in_((SEED_ZH["material_title"], SEED_EN["material_title"])))
    )
    return material_result.scalar_one_or_none() is not None


async def _has_system_memory(db: AsyncSession, user_id: int, key: str) -> bool:
    result = await db.execute(
        select(UserMemory.id).where(UserMemory.user_id == user_id, UserMemory.memory_key == key)
    )
    return result.scalar_one_or_none() is not None


async def _mark_system_memory(db: AsyncSession, user_id: int, key: str, value: str | None = None) -> None:
    if await _has_system_memory(db, user_id, key):
        return
    now = utc_now_db()
    db.add(
        UserMemory(
            user_id=user_id,
            memory_key=key,
            memory_value=value or to_utc_iso(now),
            category="system",
            confidence=1.0,
            status="ignored",
            memory_type="semantic",
            last_seen_at=now,
            is_locked=1,
        )
    )


def _build_onboarding_stage(counts: dict[str, int]) -> tuple[str, str, list[str], list[str]]:
    completed_steps: list[str] = []
    if counts.get("materials", 0) > 0:
        completed_steps.append("已有学习资料")
    if counts.get("goals", 0) > 0:
        completed_steps.append("已有目标或任务")
    if counts.get("pomodoros", 0) > 0:
        completed_steps.append("完成过专注记录")
    if counts.get("wrong_questions", 0) > 0 or counts.get("anki_cards", 0) > 0:
        completed_steps.append("已有复习材料")
    if counts.get("notes", 0) > 0:
        completed_steps.append("已有笔记或复盘")

    if counts.get("materials", 0) == 0:
        return (
            "import_material",
            "第 1 步：先放入一份学习资料",
            completed_steps,
            [
                "导入 Demo 数据，先体验完整学习闭环。",
                "或上传一份自己的资料，让 AI 生成目标与任务。",
                "不要先配置系统，先给自己一个真实学习对象。",
            ],
        )
    if counts.get("goals", 0) == 0:
        return (
            "create_plan",
            "第 2 步：把资料变成今日任务",
            completed_steps,
            [
                "在资料列表点“学习”，生成目标和任务。",
                "进入今日概览，只执行系统给出的唯一任务。",
                "任务太大时，把它拆成 10-25 分钟可以完成的小块。",
            ],
        )
    if counts.get("pomodoros", 0) == 0:
        return (
            "start_focus",
            "第 3 步：先完成一次专注",
            completed_steps,
            [
                "打开今日概览，按唯一任务开始。",
                "先做一个 10-25 分钟番茄钟，不要继续规划。",
                "中断时如实记录原因，系统会用它调整建议。",
            ],
        )
    if counts.get("wrong_questions", 0) == 0 and counts.get("anki_cards", 0) == 0:
        return (
            "add_recall",
            "第 4 步：留下可复习的东西",
            completed_steps,
            [
                "把讲不顺的知识点变成错题或 Anki 卡片。",
                "复习时先尝试回忆，再看答案。",
                "优先处理到期复习，不要只继续学新内容。",
            ],
        )
    if counts.get("notes", 0) == 0:
        return (
            "write_reflection",
            "第 5 步：写一次费曼复盘",
            completed_steps,
            [
                "晚上打开学习计划，用自己的话写 3 句话复盘。",
                "把讲不顺的地方交给明镜追问。",
                "明天只补一个最小缺口。",
            ],
        )
    return (
        "loop_ready",
        "学习闭环已跑通",
        completed_steps,
        [
            "进入今日概览查看唯一任务。",
            "按复习、任务、专注、复盘的顺序推进。",
            "高级功能需要时再打开，不要让配置代替学习。",
        ],
    )


async def _upsert_today_demo_plan(db: AsyncSession, user_id: int, task_ids: list[int], *, locale: str = "zh-CN") -> int:
    today = (await user_today(db, user_id)).isoformat()
    seed = get_seed(locale)
    content = seed["daily_plan"].format(today=today)
    result = await db.execute(select(DailyPlan).where(DailyPlan.user_id == user_id, DailyPlan.date == today))
    row = result.scalar_one_or_none()
    if row is None:
        row = DailyPlan(user_id=user_id, date=today, content=content, task_ids=json.dumps(task_ids, ensure_ascii=False))
        db.add(row)
        return 1
    if all(marker not in (row.content or "") for marker in (SEED_ZH["plan_marker"], SEED_EN["plan_marker"])):
        row.content = f"{row.content.rstrip()}\n\n---\n\n{content}" if row.content else content
        row.task_ids = json.dumps(task_ids, ensure_ascii=False)
        return 1
    return 0



def _now_iso() -> str:
    return to_utc_iso(datetime.now(timezone.utc))


def _normalize_version(version: str) -> list[int]:
    if not version:
        return [0, 0, 0]
    v = version.strip().lower()
    if v.startswith("v"):
        v = v[1:]
    parts = []
    for seg in v.split("."):
        digits = "".join(ch for ch in seg if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    while len(parts) < 3:
        parts.append(0)
    return parts[:3]


def _is_newer(latest: str, current: str) -> bool:
    return _normalize_version(latest) > _normalize_version(current)


def _pick_download_url(platform_links: object) -> Optional[str]:
    if isinstance(platform_links, dict):
        for key in ("windows", "win", "mac", "darwin", "linux", "universal"):
            value = platform_links.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    if isinstance(platform_links, str) and platform_links.strip():
        return platform_links.strip()
    return None


def _parse_manifest(payload: Any) -> dict:
    if not isinstance(payload, dict):
        raise HTTPException(status_code=502, detail="更新源响应格式错误，应为 JSON 对象")
    return payload



@router.get("/onboarding-status", response_model=OnboardingStatusOut)
async def get_onboarding_status(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """返回首次引导所需的用户工作区状态。"""
    user_id = int(current_user.id)
    counts = await _get_onboarding_counts(db, user_id)
    demo_seeded = await _is_demo_seeded(db, user_id)
    auto_show_seen = await _has_system_memory(db, user_id, _ONBOARDING_AUTO_SHOWN_KEY)
    has_content = any(counts[key] > 0 for key in ("materials", "goals", "notes", "pomodoros", "wrong_questions", "anki_cards"))
    stage, stage_label, completed_steps, steps = _build_onboarding_stage(counts)
    locale = await user_locale(db, user_id)
    stage_label = t(stage_label, locale)
    completed_steps = [t(value, locale) for value in completed_steps]
    steps = [t(value, locale) for value in steps]

    return OnboardingStatusOut(
        has_content=has_content,
        demo_seeded=demo_seeded,
        auto_show_seen=auto_show_seen,
        counts=counts,
        suggested_next_steps=steps,
        stage=stage,
        stage_label=stage_label,
        completed_steps=completed_steps,
    )


@router.post("/onboarding-dismissed")
async def dismiss_onboarding(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """记录当前安装/用户已看过自动新手引导，避免每次启动都弹出。"""
    await _mark_system_memory(db, int(current_user.id), _ONBOARDING_AUTO_SHOWN_KEY)
    await db.commit()
    return {"ok": True}


@router.post("/demo-seed", response_model=DemoSeedOut)
async def seed_demo_workspace(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """为当前用户创建一组可体验完整学习闭环的 Demo 数据，幂等执行。"""
    user_id = int(current_user.id)
    locale = await user_locale(db, user_id)
    seed = get_seed(locale)
    if await _is_demo_seeded(db, user_id):
        counts = await _get_onboarding_counts(db, user_id)
        return DemoSeedOut(ok=True, already_seeded=True, message=seed['already_seeded'], created=counts)

    now = utc_now_db()
    today = await user_today(db, user_id)
    created = {
        "materials": 0,
        "chapters": 0,
        "projects": 0,
        "conversations": 0,
        "goals": 0,
        "tasks": 0,
        "daily_plans": 0,
        "pomodoros": 0,
        "questions": 0,
        "wrong_questions": 0,
        "review_tasks": 0,
        "notes": 0,
        "anki_cards": 0,
        "memories": 0,
        "learning_events": 0,
        "quotes": 0,
    }

    demo_content = seed['material_content']
    content_hash = hashlib.sha256(demo_content.encode("utf-8")).hexdigest()
    material = Material(
        user_id=user_id,
        title=seed["material_title"],
        file_type="md",
        content=demo_content,
        content_status="extracted",
        content_hash=content_hash,
    )
    db.add(material)
    await db.flush()
    if settings.KNOWLEDGE_V2_ENABLED:
        await register_material_source(db, user_id=int(user_id), material_id=int(material.id))
    created["materials"] += 1

    chapters = [
        Chapter(material_id=material.id, title=seed['chapter_0_title'], content=seed['chapter_0_content'], order_index=1, mastery_level=65),
        Chapter(material_id=material.id, title=seed['feynman_label'], content=seed['chapter_1_content'], order_index=2, mastery_level=45),
    ]
    db.add_all(chapters)
    await db.flush()
    created["chapters"] += len(chapters)

    project = ChatProject(
        user_id=user_id,
        name=seed['project_name'],
        description=seed['project_description'],
        default_instructions=seed['project_instructions'],
        color="#6366f1",
    )
    db.add(project)
    await db.flush()
    db.add(ChatProjectMaterial(project_id=project.id, material_id=material.id))
    created["projects"] += 1

    conversation = ChatConversation(user_id=user_id, project_id=project.id, title=seed['conversation_title'], is_pinned=True)
    db.add(conversation)
    await db.flush()
    db.add_all([
        ChatMessage(conversation_id=conversation.id, role="user", content=seed['conversation_user']),
        ChatMessage(
            conversation_id=conversation.id,
            role="assistant",
            content=seed['conversation_assistant'],
        ),
    ])
    created["conversations"] += 1

    goal = Goal(
        user_id=user_id,
        material_id=material.id,
        title=seed['goal_title'],
        description=seed['goal_description'],
        target_level=seed['goal_target_level'],
        deadline=today + timedelta(days=7),
        status="active",
        plan_total_days=7,
        plan_study_days_per_week=5,
        plan_start_date=today,
    )
    db.add(goal)
    await db.flush()
    created["goals"] += 1

    tasks = [
        Task(goal_id=goal.id, chapter_id=chapters[0].id, title=seed['task_0_title'], description=seed['task_0_description'], task_type="learn", planned_date=today, status="completed", completed_at=now - timedelta(hours=2)),
        Task(goal_id=goal.id, chapter_id=chapters[1].id, title=seed['task_1_title'], description=seed['task_1_description'], task_type="summarize", planned_date=today, status="pending"),
    ]
    db.add_all(tasks)
    await db.flush()
    created["tasks"] += len(tasks)
    # This demo chapter was ACTUALLY studied before its scheduled review.
    # The LP3 data migration must not archive it as a phantom unread chapter.
    db.add(StudySession(
        user_id=user_id, task_id=tasks[0].id, chapter_id=chapters[0].id,
        session_type="new_learning",
        started_at=now - timedelta(days=1, hours=1),
        ended_at=now - timedelta(days=1, minutes=30),
        summary="Demo: reviewed the key ideas in this chapter.",
    ))
    await db.flush()
    created["daily_plans"] += await _upsert_today_demo_plan(db, user_id, [int(t.id) for t in tasks], locale=locale)

    started = now - timedelta(hours=2)
    db.add(Pomodoro(
        user_id=user_id,
        task_id=tasks[0].id,
        chapter_id=chapters[0].id,
        task_name=tasks[0].title,
        duration=25,
        completed=True,
        stop_reason=None,
        started_at=started,
        ended_at=started + timedelta(minutes=25),
        note=seed['pomodoro_note'],
        record_origin="demo",
        time_basis="utc",
        planned_duration=25,
        actual_duration=25,
    ))
    created["pomodoros"] += 1

    question = Question(
        user_id=user_id,
        chapter_id=chapters[1].id,
        question_type="short_answer",
        content=seed['question_content'],
        answer=seed['question_answer'],
        explanation=seed['question_explanation'],
        difficulty=2,
    )
    db.add(question)
    await db.flush()
    created["questions"] += 1

    wrong = WrongQuestion(
        user_id=user_id,
        question_id=question.id,
        first_wrong_at=now - timedelta(days=1),
        last_wrong_at=now - timedelta(days=1),
        wrong_count=1,
        mastery_status="partial",
        next_review_at=now - timedelta(minutes=10),
        review_count=0,
        knowledge_point=seed['feynman_label'],
        error_type=seed['demo_error_type'],
        tags=seed['active_learning_tag'],
        tags_source="manual",
        recall_difficulty="hard",
        mastery_score=42,
    )
    db.add(wrong)
    await db.flush()
    created["wrong_questions"] += 1

    db.add_all([
        ReviewSchedule(user_id=user_id, item_type="question", item_id=wrong.id, scheduled_date=now - timedelta(minutes=5), interval_days=1, ease_factor=250, repetitions=0, status="pending"),
    ])
    created["review_tasks"] += 1

    demo_note = Note(
        user_id=user_id,
        material_id=material.id,
        chapter_id=chapters[1].id,
        title=seed['note_title'],
        note_type="summary",
        tags=json.dumps([seed['feynman_label'], seed['active_learning_tag']], ensure_ascii=False),
        content=seed['note_content'],
    )
    db.add(demo_note)
    await db.flush()
    if settings.KNOWLEDGE_V2_ENABLED:
        await register_note_source(db, user_id=int(user_id), note_id=int(demo_note.id))
    created["notes"] += 1

    db.add_all([
        AnkiCard(
            user_id=user_id,
            front=seed['anki_0_front'],
            back=seed['anki_0_back'],
            source="ai",
            category=seed['active_learning_tag'],
            tags=seed['anki_0_tags'],
            tags_source="manual",
            due_at=now,
        ),
    ])
    created["anki_cards"] += 1

    memories = [
        UserMemory(user_id=user_id, memory_key="demo_learning_goal", memory_value=seed['memory_goal'], category="goal", confidence=0.9, memory_type="semantic", last_seen_at=now),
        UserMemory(user_id=user_id, memory_key=_DEMO_MARKER_KEY, memory_value=now.isoformat(), category="system", confidence=1.0, status="ignored", memory_type="semantic", last_seen_at=now, is_locked=1),
    ]
    db.add_all(memories)
    created["memories"] += len(memories)

    db.add(MotivationQuote(user_id=user_id, content=seed['quote_content'], author=seed['quote_author'], source_type="preset"))
    created["quotes"] += 1

    events = [
        LearningEvent(user_id=user_id, event_type="material_uploaded", event_category="study", event_data={"demo": True, "material_id": material.id}, timestamp=now - timedelta(days=3), material_id=material.id),
        LearningEvent(user_id=user_id, event_type="pomodoro_complete", event_category="practice", event_data={"demo": True, "duration_minutes": 25}, timestamp=now - timedelta(days=2), duration=1500, material_id=material.id, chapter_id=chapters[0].id),
        LearningEvent(user_id=user_id, event_type="note_created", event_category="study", event_data={"demo": True, "note_type": "summary"}, timestamp=now - timedelta(hours=3), material_id=material.id, chapter_id=chapters[1].id),
    ]
    db.add_all(events)
    created["learning_events"] += len(events)

    await db.commit()

    if settings.RAG_ENABLED:
        try:
            from app.ai.rag_service import get_rag_service
            rag = get_rag_service()
            await rag.initialize()
            await rag.index_material(material.id, material.title, material.content or "", file_type="md", user_id=user_id)
        except Exception:
            pass

    try:
        from app.services.profile_service import compute_and_save_profile
        await compute_and_save_profile(db, user_id)
        await db.commit()
    except Exception:
        pass

    return DemoSeedOut(ok=True, already_seeded=False, message=seed['created_message'], created=created)


@router.get("/version", response_model=VersionInfoOut)
async def get_version(_current_user: User = Depends(get_current_user)):
    """返回当前应用版本"""
    return VersionInfoOut(
        app_name="启问",
        current_version=settings.APP_VERSION,
        checked_at=_now_iso(),
    )


@router.get("/update-check", response_model=UpdateInfoOut)
async def check_update(db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    """
    检查是否有新版本。
    需要配置 APP_UPDATE_MANIFEST_URL 指向 JSON 清单，例如：
    {
      "latest_version": "1.0.1",
      "release_notes": "修复若干问题",
      "release_page": "https://example.com/releases/1.0.1",
      "published_at": "2026-04-24T10:00:00Z",
      "downloads": {"windows": "https://example.com/app-1.0.1.exe"}
    }
    """
    checked_at = _now_iso()
    manifest_url = (settings.APP_UPDATE_MANIFEST_URL or "").strip()
    if not manifest_url:
        return UpdateInfoOut(
            has_update=False,
            current_version=settings.APP_VERSION,
            latest_version=settings.APP_VERSION,
            checked_at=checked_at,
            release_notes="未配置更新源（APP_UPDATE_MANIFEST_URL）",
        )

    try:
        # Public/server deployments keep trust_env=False; local desktop respects user/system proxy.
        trust_env = settings.ENVIRONMENT.lower() == "desktop"
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=False, trust_env=trust_env) as client:
            response = await client.get(manifest_url)
            response.raise_for_status()
            if len(response.content) > MAX_UPDATE_MANIFEST_BYTES:
                raise HTTPException(status_code=502, detail="更新源响应过大")
            payload = _parse_manifest(response.json())
    except HTTPException:
        raise
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            # A private/unpublished Maieutor manifest is expected before launch.
            # No update toast and no bell notification are warranted.
            return UpdateInfoOut(
                has_update=False, current_version=settings.APP_VERSION,
                latest_version=None, checked_at=checked_at,
            )
        raise HTTPException(status_code=502, detail=f"更新源访问失败: {safe_exception_summary(exc)}")
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"更新源访问失败: {safe_exception_summary(exc)}")
    except ValueError:
        raise HTTPException(status_code=502, detail="更新源响应不是合法 JSON")

    latest_version = str(payload.get("latest_version") or "").strip()
    if not latest_version:
        raise HTTPException(status_code=502, detail="更新源缺少 latest_version 字段")

    release_notes = payload.get("release_notes")
    release_page = _safe_https_update_url(payload.get("release_page"))
    published_at = payload.get("published_at")
    download_url = _safe_https_update_url(
        _pick_download_url(payload.get("downloads")) or _pick_download_url(payload.get("download_url"))
    )
    has_update = _is_newer(latest_version, settings.APP_VERSION)
    if has_update:
        locale = await user_locale(db, int(current_user.id))
        await record_notification(
            db, int(current_user.id), kind="app_update",
            title=t("启问 v{version} 已发布", locale, version=latest_version[:40]),
            body=t("可以在「设置 · 系统与更新」中查看更新说明并安装。", locale),
            action_label=t("查看", locale),
            dedupe_key=f"app_update:{latest_version[:60]}",
        )

    return UpdateInfoOut(
        has_update=has_update,
        current_version=settings.APP_VERSION,
        latest_version=latest_version,
        release_notes=str(release_notes) if isinstance(release_notes, str) else None,
        release_page=release_page,
        download_url=download_url,
        published_at=str(published_at) if isinstance(published_at, str) else None,
        checked_at=checked_at,
    )
