"""G3 acceptance & regression tests: First Lesson, Micro-Habits, Hemingway Bridge,
Today Quick Adjustment, and Multi-Goal Rolling Plans (C11-C15, D11-D14).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from test_external_connector_migration import (  # noqa: F401
    isolated_database_url,
    migrated_database,
    migrated_database_url,
)
from test_first_party_outcome_loop import bank, seed_bank, site  # noqa: F401

from app.auth import get_current_user
from app.database import get_db
from app.main import app
from app.models.adaptive_schedule import LearningAvailability
from app.models.anki import AnkiCard
from app.models.daily_plan import DailyPlan
from app.models.goal import Goal, Task
from app.models.material import Chapter, ChapterLearningState, Material
from app.models.period_plan import PeriodPlan
from app.models.pomodoro import Pomodoro
from app.models.user import User
from app.services.chapter_prep_service import (
    resolve_first_lesson_entry,
    select_first_lesson_entry,
)
from app.services.coach_skills.base import CoachSkillContext
from app.services.coach_skills.low_motivation import LowMotivationSkill
from app.services.coach_skills.minimum_next_step import MinimumNextStepSkill
from app.services.coach_skills.restart_after_interruption import RestartAfterInterruptionSkill
from app.services.hierarchical_plan_service import (
    attribute_period_entry_to_goal,
    partition_period_priorities_by_goal,
    rolling_period_priorities,
)
from app.services.learning_closure import (
    build_natural_closure,
    is_real_learner_output,
    is_spoiler_leak,
    revalidate_closure_hook,
)
from app.services.learning_friction_service import (
    GLOBAL_ICEBREAKER_COMMITMENT_ID,
    counts_as_real_attempt,
    counts_as_verified_progress,
    evaluate_commitment_friction,
    friction_blocks,
    is_icebreaker_opted_out,
    record_icebreaker_opt_out,
    select_micro_start_candidate,
)
from app.services.rolling_study_service import (
    allocate_shared_goal_windows,
    compute_lesson_budget,
    rolling_study_brief,
)
from app.services.today_primary_action_service import resolve_today_primary_action
from app.utils.utc import to_db_utc

NOW = datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc)
TODAY = date(2026, 12, 12)


# ---------------------------------------------------------------------------
# Hemingway Bridge Pure Helper (C15)
# ---------------------------------------------------------------------------

def test_closure_emits_factual_progress_and_60s_hook_for_real_output():
    closure = build_natural_closure(
        real_outputs=[
            {"kind": "opened", "text": "打开了页面"},
            {"kind": "answer", "change": "发现编号相近不代表同一商品", "topic": "商品检索"},
        ],
        checkpoint_topic="商品检索",
        next_question_candidate="只有用途描述时怎么找到对应商品？",
    )
    assert closure is not None
    assert "发现编号相近不代表同一商品" in closure["progress_sentence"]
    assert "太棒了" not in closure["progress_sentence"]
    assert "真厉害" not in closure["progress_sentence"]
    assert closure["estimated_seconds"] == 60
    assert closure["next_step_hook"] is not None
    assert "只有用途描述时怎么找到对应商品" in closure["next_step_hook"]
    assert closure["withholds_current_answer"] is False
    assert closure["spoiler_filtered"] is False
    assert closure["handoff_fields"]["next_lesson"] == "商品检索"
    assert closure["handoff_fields"]["next_step"] == closure["next_step_hook"]


def test_closure_never_fabricates_praise_on_empty_or_passive_outputs():
    assert build_natural_closure(
        real_outputs=[],
        checkpoint_topic="商品检索",
        next_question_candidate="下次试试用途检索",
    ) is None

    passive_only = [
        {"kind": "opened", "text": "打开今日页"},
        {"kind": "skipped", "text": "跳过卡片"},
        {"kind": "read_only", "text": "只看例子", "read_only": True},
        {"kind": "timer_only", "text": "开了 25 分钟番茄钟"},
        {"kind": "answer", "text": "无意义标记", "is_real_output": False},
        {"kind": "answer", "text": "   "},
    ]
    for item in passive_only:
        assert is_real_learner_output(item) is False

    assert build_natural_closure(
        real_outputs=passive_only,
        checkpoint_topic="商品检索",
        next_question_candidate="下次试试用途检索",
    ) is None


def test_closure_silent_checkpoint_on_explicit_stop_or_exit():
    closure = build_natural_closure(
        real_outputs=[{"kind": "answer", "change": "区分了精确匹配与模糊匹配"}],
        checkpoint_topic="商品检索",
        next_question_candidate="下次试试混合检索",
        user_stopped_or_exited=True,
    )
    assert closure is None


def test_closure_excludes_spoiler_and_suspense_hooks():
    spoiler = "用哈希表把查找复杂度降到 O(1)"
    assert is_spoiler_leak("下次试试用哈希表把查找复杂度降到O(1)的做法", [spoiler]) is True

    closure = build_natural_closure(
        real_outputs=[{"kind": "answer", "change": "识别出线性扫描在大数据量下太慢"}],
        checkpoint_topic="查找结构",
        next_question_candidate="下次直接套用哈希表把查找复杂度降到 O(1)",
        spoiler_texts=[spoiler],
    )
    assert closure is not None
    assert closure["spoiler_filtered"] is True
    assert closure["next_step_hook"] is None
    assert closure["estimated_seconds"] == 0
    assert "哈希表" not in closure["message"]

    suspense_closure = build_natural_closure(
        real_outputs=[{"kind": "answer", "change": "提出了边界假设"}],
        checkpoint_topic="缓存一致性",
        next_question_candidate="这个问题的答案留到下次揭晓",
    )
    assert suspense_closure is not None
    assert suspense_closure["suspense_filtered"] is True
    assert suspense_closure["next_step_hook"] is None


def test_closure_revalidate_hook_scope_freshness_and_spoiler():
    closure = build_natural_closure(
        real_outputs=[{"kind": "answer", "change": "理解了 B+ 树叶子节点链表"}],
        checkpoint_topic="B+ 树范围查询",
        next_question_candidate="范围查询为什么不需要反复回到根节点？",
    )
    assert closure is not None
    assert revalidate_closure_hook(
        closure,
        current_scope_key="goal:1",
        closure_scope_key="goal:1",
        study_date=TODAY,
        current_date=TODAY + timedelta(days=1),
    ) is not None
    # Cross-scope rejected
    assert revalidate_closure_hook(
        closure,
        current_scope_key="goal:2",
        closure_scope_key="goal:1",
        study_date=TODAY,
        current_date=TODAY + timedelta(days=1),
    ) is None
    # Stale (>3 days) rejected
    assert revalidate_closure_hook(
        closure,
        current_scope_key="goal:1",
        closure_scope_key="goal:1",
        study_date=TODAY,
        current_date=TODAY + timedelta(days=5),
    ) is None
    # Newly protected spoiler rejected
    assert revalidate_closure_hook(
        closure,
        current_scope_key="goal:1",
        closure_scope_key="goal:1",
        study_date=TODAY,
        current_date=TODAY + timedelta(days=1),
        spoiler_texts=["反复回到根节点"],
    ) is None


# ---------------------------------------------------------------------------
# Micro-Habits, Coach Skills & Friction Opt-Out (C11-C14)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_c12_micro_start_offers_real_content_first_and_timer_optional():
    # Direct questioning allowed when no history exists
    empty_choice = select_micro_start_candidate([], available_minutes=1)
    assert empty_choice is not None
    assert empty_choice["source"] == "direct_question"
    assert empty_choice["timer_optional"] is True
    assert empty_choice["route"] == "/"
    assert empty_choice["counts_as_verified_progress"] is False

    # Priority: valid checkpoint > learned_case > due_short_card > prepared_check
    picked = select_micro_start_candidate([
        {"source": "prepared_check", "title": "准备题", "prompt": "补出关键步骤"},
        {"source": "due_short_card", "title": "到期短卡", "prompt": "回忆覆盖索引条件"},
        {"source": "checkpoint", "title": "上次断点", "prompt": "口述回表原因", "route": "/conversations/9"},
    ])
    assert picked is not None
    assert picked["source"] == "checkpoint"
    assert picked["route"] == "/conversations/9"
    assert picked["min_minutes"] == 1
    assert picked["timer_optional"] is True
    assert picked["chain_next_question"] is False
    assert picked["expected_output"] and picked["feedback_mode"] and picked["stop_point"]

    # All three Coach skills offer real study content first instead of pushing /pomodoro
    snapshot = {
        "handoff": {
            "continue_route": "/conversations/42",
            "handoff": {"next_lesson": "覆盖索引", "next_step": "用 1 句话说明覆盖索引何时避免回表"},
        },
        "tasks": {"today_tasks": [{"id": 5, "title": "数据库索引练习"}], "overdue_tasks": [{"id": 6, "title": "旧任务"}]},
        "review": {"due_review_count": 0},
    }
    for skill, ev_type in (
        (MinimumNextStepSkill(), "chat.overload_detected"),
        (LowMotivationSkill(), "chat.low_motivation_detected"),
        (RestartAfterInterruptionSkill(), "pomodoro.interrupted"),
    ):
        res = await skill.generate(
            CoachSkillContext(
                user_id=1,
                event={"event_type": ev_type, "payload": {"task_name": "覆盖索引"}},
                snapshot=snapshot,
                policy={},
            )
        )
        assert res.route == "/conversations/42"
        assert res.suggested_action.get("timer_optional") is True
        assert res.suggested_action.get("counts_as_verified_progress") is False
        assert "低动力" not in res.body
        assert "低动力" not in (res.explainability or {}).get("reason", "")


@pytest.mark.asyncio
async def test_c13_passive_readonly_and_cross_channel_opt_out(site, bank):
    # Opening, skipping, read-only, timer_only never count as verified progress
    for passive in ("opened", "skipped", "read_only", "timer_only", "viewed"):
        assert counts_as_real_attempt(passive) is False
        assert counts_as_verified_progress(passive, independent=True) is False
    assert counts_as_verified_progress("answer", independent=False, assisted=True) is False
    assert counts_as_verified_progress("answer", independent=True, read_only=True) is False
    assert counts_as_verified_progress("answer", independent=True, assisted=False) is True

    # "今天只看例子" / "累，但还想看" -> read-only example without independent credit
    ro_skill_res = await LowMotivationSkill().generate(
        CoachSkillContext(
            user_id=1,
            event={"event_type": "chat.low_motivation_detected", "payload": {"text": "今天有点累，但还想看，只看例子"}},
            snapshot={"learned_cases": [{"title": "聚簇索引", "example": "主键作为聚簇键的叶子节点存放整行"}]},
            policy={},
        )
    )
    assert ro_skill_res.suggested_action["read_only"] is True
    assert ro_skill_res.suggested_action["counts_as_verified_progress"] is False
    assert ro_skill_res.suggested_action["micro_start"]["counts_as_independent"] is False

    # Persist cross-channel opt-out -> respected across friction_blocks, evaluate_commitment_friction, and skills
    async with site.sessions.begin() as db:
        opt = await record_icebreaker_opt_out(db, 1, channel="chat", now=NOW)
        assert opt["opted_out"] is True
        assert await is_icebreaker_opted_out(db, 1, now=NOW) is True
        blocks = await friction_blocks(db, 1, NOW)
        assert blocks[GLOBAL_ICEBREAKER_COMMITMENT_ID] == "commitment_opted_out"

        goal = await db.get(Goal, bank.goal_id)
        task = await db.get(Task, bank.task_id)
        friction = await evaluate_commitment_friction(
            db,
            1,
            goal=goal,
            task=task,
            retest=None,
            primary={"kind": "continue_task", "title": task.title, "commitment_id": f"task:{task.id}"},
            moment=NOW,
        )
        assert friction["opted_out"] is True
        assert friction["allow_one_minute_escape"] is False
        assert "低动力" not in friction["reason"]

    # Opt-out respected in skills without labeling
    for skill in (MinimumNextStepSkill(), LowMotivationSkill(), RestartAfterInterruptionSkill()):
        res = await skill.generate(
            CoachSkillContext(
                user_id=1,
                event={"event_type": "chat.low_motivation_detected", "payload": {"text": "关闭破冰提醒"}},
                snapshot={"friction_opted_out": True, "tasks": {"today_tasks": [{"id": 1, "title": "线性代数"}]}},
                policy={},
            )
        )
        assert res.route is None
        assert res.suggested_action["opted_out"] is True
        assert "低动力" not in res.body
        assert "低动力" not in (res.explainability or {}).get("reason", "")


def test_c14_micro_start_excludes_reserved_retests_and_spoilers():
    chosen = select_micro_start_candidate(
        [
            {
                "source": "checkpoint",
                "title": "保留复测题",
                "prompt": "直接做正式复测 #99",
                "retest_id": 99,
            },
            {
                "source": "learned_case",
                "title": "同主题泄露答案",
                "prompt": "答案是用二分查找把复杂度降到 O(log n)",
                "reveals_solution": True,
            },
            {
                "source": "due_short_card",
                "title": "包含剧透短卡",
                "prompt": "提示：使用二分查找把复杂度降到 O(log n)",
            },
            {
                "source": "prepared_check",
                "title": "另一安全知识点：哈希冲突",
                "prompt": "用 1 句话区分链地址法与开放定址法",
                "route": "/coach?topic=hash",
            },
        ],
        reserved_retest_ids=[99],
        spoiler_texts=["二分查找把复杂度降到 O(log n)"],
        available_minutes=1,
    )
    assert chosen is not None
    assert chosen["title"] == "另一安全知识点：哈希冲突"
    assert chosen["verification_mode"] == "practice_only"
    assert "二分查找" not in chosen["prompt"]


@pytest.mark.asyncio
async def test_c11_seven_day_return_with_backlog_shows_single_primary_action(site, bank):
    moment = to_db_utc(NOW)
    async with site.sessions.begin() as db:
        # 36 due Anki cards + 8 overdue tasks from 7+ days ago
        for i in range(36):
            db.add(
                AnkiCard(
                    user_id=1,
                    chapter_id=bank.chapter_id,
                    front=f"到期卡 {i}",
                    back=f"答案 {i}",
                    due_at=moment - timedelta(days=7),
                )
            )
        for i in range(8):
            db.add(
                Task(
                    goal_id=bank.goal_id,
                    title=f"旧任务 {i}",
                    status="pending",
                    planned_date=TODAY - timedelta(days=7 + i),
                )
            )

    async with site.sessions() as db:
        res = await resolve_today_primary_action(db, 1, now=NOW)
        assert res["primary_action"]["title"]
        assert res["counts"]["due_anki"] == 36
        assert res["counts"]["total_due"] >= 36
        # Verify old tasks were NOT bulk-moved to today
        old_tasks = list((await db.scalars(select(Task).where(Task.goal_id == bank.goal_id, Task.title.like("旧任务%")))).all())
        assert len(old_tasks) == 8
        assert all(t.planned_date < TODAY for t in old_tasks)


# ---------------------------------------------------------------------------
# First Lesson Locator (D11)
# ---------------------------------------------------------------------------

def test_first_lesson_preserves_markdown_blocks_in_the_excerpt():
    body = '## 上下文：让模型能力用于具体任务\r\n设想一位**工程师**接手项目。\r\n\r\n- 查看 `配置`\r\n  - 确认来源'
    entry = select_first_lesson_entry([{'id': 9, 'title': '上下文：让模型能力用于具体任务', 'content': body}])
    assert entry['excerpt'] == body.replace('\r\n', '\n')


def test_d11_first_lesson_skips_copyright_toc_preface_appendix_and_picks_body():
    chapters = [
        {"id": 1, "material_id": 10, "order_index": 0, "title": "空白页", "content": "   ", "content_status": "ready"},
        {
            "id": 2,
            "material_id": 10,
            "order_index": 1,
            "title": "版权页",
            "content": "图书在版编目(CIP)数据 ISBN 978-7-111-12345-6 机械工业出版社 版权所有 翻印必究",
            "content_status": "ready",
        },
        {
            "id": 3,
            "material_id": 10,
            "order_index": 2,
            "title": "目录",
            "content": "第一章 索引原理 ...... 1\n第二章 事务与锁 ...... 24\n附录 A ...... 90",
            "content_status": "ready",
        },
        {
            "id": 4,
            "material_id": 10,
            "order_index": 3,
            "title": "前言",
            "content": "本书面向希望理解数据库底层存储结构的读者，感谢所有审校朋友的帮助与反馈。",
            "content_status": "ready",
        },
        {
            "id": 5,
            "material_id": 10,
            "order_index": 4,
            "title": "第 1 章 索引与页结构",
            "content": "B+ 树索引将所有真实数据记录放在叶子节点，并通过双向链表串联，以降低范围查询时的随机磁盘 I/O。",
            "page_start": 12,
            "page_end": 28,
            "source_start": 1200,
            "source_end": 4800,
            "content_status": "ready",
        },
        {
            "id": 6,
            "material_id": 10,
            "order_index": 5,
            "title": "第 2 章 事务隔离级别",
            "content": "多版本并发控制通过维护历史版本快照，使普通读操作在不阻塞写操作的情况下看到一致的数据视图。",
            "page_start": 29,
            "page_end": 50,
            "content_status": "ready",
        },
        {
            "id": 7,
            "material_id": 10,
            "order_index": 6,
            "title": "附录 A 参数表",
            "content": "本附录列出常用存储引擎配置参数及其默认取值范围，供查阅参考。",
            "content_status": "ready",
        },
    ]

    entry = select_first_lesson_entry(chapters, material_id=10, material_title="数据库内核")
    assert entry["status"] == "ready"
    assert entry["selection_reason"] == "first_substantive_body"
    assert entry["chapter_id"] == 5
    assert entry["section_role"] == "body"
    assert entry["source_position"]["page_start"] == 12
    assert entry["source_position"]["source_start"] == 1200
    assert "B+ 树索引" in entry["excerpt"]
    assert entry["action"]["route"] == "/materials/10?chapter_id=5"
    assert entry["action"]["auto_send"] is False
    assert entry["requires_goal"] is False
    assert entry["requires_whole_book_plan"] is False
    assert entry["recovery_options"] == []

    # Existing progress takes precedence over default chapter 1
    existing_entry = select_first_lesson_entry(chapters, existing_chapter_id=6, material_id=10)
    assert existing_entry["chapter_id"] == 6
    assert existing_entry["selection_reason"] == "existing_progress"
    assert existing_entry["action"]["kind"] == "resume_chapter"

    # Explicit requested_chapter_id overrides existing progress (even if preface/appendix)
    req_entry = select_first_lesson_entry(
        chapters, existing_chapter_id=6, requested_chapter_id=4, material_id=10
    )
    assert req_entry["chapter_id"] == 4
    assert req_entry["selection_reason"] == "requested_chapter"

    # Partial parsing: Ch1 readable while Ch2 still pending -> immediately enter Ch1
    partial_chapters = [
        chapters[3],
        chapters[4],
        {"id": 6, "material_id": 10, "order_index": 5, "title": "第 2 章", "content": "", "content_status": "pending"},
    ]
    partial_entry = select_first_lesson_entry(partial_chapters, parse_status="partial", material_id=10)
    assert partial_entry["status"] == "partial_ready"
    assert partial_entry["chapter_id"] == 5


def test_d11_scanned_or_parse_failure_returns_explicit_recovery_without_fabrication():
    scanned_chapters = [
        {"id": 1, "material_id": 22, "order_index": 0, "title": "第 1 章", "content": "", "content_status": "scanned"},
    ]
    entry = select_first_lesson_entry(scanned_chapters, parse_status="scanned", material_id=22)
    assert entry["status"] == "recovery_required"
    assert entry["parse_status"] == "scanned"
    assert entry["excerpt"] == ""
    assert entry["action"] is None
    assert entry["chapter_id"] is None
    option_ids = [opt["id"] for opt in entry["recovery_options"]]
    assert option_ids == ["retry_parse", "select_excerpt", "ask_directly"]

    failed_entry = select_first_lesson_entry([], parse_status="failed", material_id=22)
    assert failed_entry["status"] == "recovery_required"
    assert failed_entry["excerpt"] == ""
    assert [opt["id"] for opt in failed_entry["recovery_options"]] == [
        "retry_parse",
        "select_excerpt",
        "ask_directly",
    ]


@pytest.mark.asyncio
async def test_d11_no_outline_partial_original_and_scan_recovery(site):
    async with site.sessions.begin() as db:
        material = Material(user_id=1, title="教材", file_type="md", content_status="partial",
                            content="# 前言\n感谢编者\n# 幂等\n重复提交相同操作，得到的业务结果和执行一次相同。")
        scan = Material(user_id=1, title="原件", file_type="pdf", outline_status="scanned")
        db.add_all([material, scan])
    async with site.sessions() as db:
        entry = await resolve_first_lesson_entry(db, material.id, user_id=1)
        assert entry["status"] == "partial_ready" and entry["chapter_id"] is None
        assert entry["excerpt"].startswith("重复提交") and not entry["action"]["auto_send"]
        scanned = await resolve_first_lesson_entry(db, scan.id, user_id=1)
        assert scanned["status"] == "recovery_required" and not scanned["excerpt"]
        assert not await db.scalar(select(Goal.id))


@pytest.mark.asyncio
async def test_d11_placeholder_chapter_and_standalone_preface_fallback(site):
    """Placeholder 8-char chapters and standalone preface docs must still enter cleanly."""
    preface_prose = (
        "# 前言\n\n"
        "本书讨论如何用可解释、可验证、可复用的工程方法构建 AI Agent 智能体系统，"
        "从最简执行闭环出发逐步分析工具调用、上下文工程与评测机制。\n"
    )
    toc_only = "# 目录\n\n第1章 导论 .... 1\n第2章 架构 .... 15\n第3章 实践 .... 40\n"
    async with site.sessions.begin() as db:
        placeholder_doc = Material(
            user_id=1,
            title="深入理解agent / 00-前言.md",
            file_type="md",
            content_status="extracted",
            outline_status="pending",
            content=preface_prose,
        )
        toc_doc = Material(
            user_id=1,
            title="仅目录.md",
            file_type="md",
            content_status="extracted",
            outline_status="pending",
            content=toc_only,
        )
        db.add_all([placeholder_doc, toc_doc])
        await db.flush()
        db.add(Chapter(
            material_id=placeholder_doc.id,
            title="未分类",
            order_index=0,
            content="系统自动创建章节",
            content_status="ready",
        ))
        placeholder_id, toc_id = placeholder_doc.id, toc_doc.id

    async with site.sessions() as db:
        entry = await resolve_first_lesson_entry(db, placeholder_id, user_id=1)
        assert entry["status"] == "partial_ready"
        assert entry["action"] is not None
        assert entry["action"]["kind"] == "start_first_lesson"
        assert entry["section_role"] == "preface"
        assert "AI Agent" in entry["excerpt"]

        toc_entry = await resolve_first_lesson_entry(db, toc_id, user_id=1)
        assert toc_entry["status"] == "recovery_required"
        assert toc_entry["action"] is None

    # Chaptered standalone preface works, while multi-chapter book still skips preface
    standalone = select_first_lesson_entry(
        [{"id": 11, "material_id": 92, "order_index": 0, "title": "前言", "content": preface_prose, "content_status": "ready"}],
        material_id=92,
    )
    assert standalone["status"] == "ready"
    assert standalone["chapter_id"] == 11
    assert standalone["selection_reason"] == "first_substantive_preface"
    assert standalone["action"] is not None


@pytest.mark.asyncio
async def test_d11_strips_pandoc_heading_attributes_from_first_lesson_and_outline(site):
    """Trailing Pandoc/Quarto attributes like {.unnumbered} or {-} must be stripped from headings."""
    from types import SimpleNamespace
    from app.services.material_outline import find_outline

    md_text = (
        "# 前言 {.unnumbered}\n\n"
        "简短导语。\n\n"
        "## 本书的使命 {.unnumbered}\n\n"
        "设想有人把一张手机账单交给助手，请它联系运营商协商减免并说明处理依据。\n\n"
        "## 集合 {a, b}\n\n"
        "集合表示保持原样不被误删。\n\n"
        "## 附录 {-}\n\n"
        "扩展参考说明。\n"
    )
    async with site.sessions.begin() as db:
        mat = Material(
            user_id=1,
            title="00-前言.md",
            file_type="md",
            content_status="extracted",
            outline_status="pending",
            content=md_text,
        )
        db.add(mat)
        await db.flush()
        mid = mat.id

    async with site.sessions() as db:
        entry = await resolve_first_lesson_entry(db, mid, user_id=1)
        assert entry["chapter_title"] == "本书的使命"
        assert "{.unnumbered}" not in entry["action"]["prompt_preview"]

    outline = find_outline(SimpleNamespace(content=md_text, file_type="md", file_path=None))
    titles = [c.title for c in outline.chapters]
    assert "本书的使命" in titles
    assert "集合 {a, b}" in titles
    assert all("{.unnumbered}" not in t and "{-}" not in t for t in titles)


@pytest.mark.asyncio
async def test_d11_resolve_first_lesson_entry_db_wrapper(site):
    async with site.sessions.begin() as db:
        mat = Material(
            user_id=1,
            title="分布式系统导论",
            file_type="pdf",
            content_status="extracted",
            outline_status="ready",
        )
        db.add(mat)
        await db.flush()
        preface = Chapter(
            material_id=mat.id,
            title="前言",
            order_index=0,
            content="本书讨论分布式系统中的共识与容错基础问题，感谢各位读者。",
            content_status="ready",
        )
        ch1 = Chapter(
            material_id=mat.id,
            title="第 1 章 复制与日志",
            order_index=1,
            page_start=5,
            page_end=20,
            content="状态机复制要求所有副本按相同顺序执行确定性状态转移，从而在节点故障后仍保持一致。",
            content_status="ready",
        )
        ch2 = Chapter(
            material_id=mat.id,
            title="第 2 章 领导者选举",
            order_index=2,
            page_start=21,
            page_end=40,
            content="任期编号与随机超时机制共同避免多个候选者长期平票，确保集群尽快选出唯一领导者。",
            content_status="ready",
        )
        db.add_all([preface, ch1, ch2])
        await db.flush()
        mid, ch1_id, ch2_id = mat.id, ch1.id, ch2.id

    async with site.sessions() as db:
        first = await resolve_first_lesson_entry(db, mid, user_id=1)
        assert first["chapter_id"] == ch1_id
        assert first["selection_reason"] == "first_substantive_body"
        # Wrong user rejected
        with pytest.raises(ValueError):
            await resolve_first_lesson_entry(db, mid, user_id=999)

    # Record existing ChapterLearningState on ch2 -> automatically preferred
    async with site.sessions.begin() as db:
        db.add(ChapterLearningState(user_id=1, chapter_id=ch2_id, current_stop_point="随机超时边界"))

    async with site.sessions() as db:
        resumed = await resolve_first_lesson_entry(db, mid, user_id=1)
        assert resumed["chapter_id"] == ch2_id
        assert resumed["selection_reason"] == "existing_progress"

        explicit = await resolve_first_lesson_entry(db, mid, user_id=1, requested_chapter_id=ch1_id)
        assert explicit["chapter_id"] == ch1_id
        assert explicit["selection_reason"] == "requested_chapter"

    route = f"/api/materials/{mid}/first-lesson"
    assert (await site.request("GET", route)).json()["chapter_id"] == ch2_id
    assert (await site.request("GET", route, user_id=2)).status_code == 404
    assert (await site.request("GET", f"{route}?chapter_id={ch1_id}")).json()["chapter_id"] == ch1_id
    assert (await site.request("GET", f"{route}?chapter_id=99999")).status_code == 404
    today = (await site.request("GET", "/api/today/primary-action")).json()["primary_action"]
    assert today["meta"]["chapter_id"] == ch2_id


# ---------------------------------------------------------------------------
# Today Quick Adjustment (D12)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_d12_today_quick_adjustments_and_http_validation(site, bank):
    moment = to_db_utc(NOW)
    async with site.sessions.begin() as db:
        db.add(
            Task(
                goal_id=bank.goal_id,
                title="第二项可选任务：索引实战",
                status="pending",
                planned_date=TODAY,
                estimated_minutes=30,
            )
        )
        db.add(
            AnkiCard(
                user_id=1,
                chapter_id=bank.chapter_id,
                front="什么是回表？",
                back="二级索引查到主键后再查聚簇索引",
                due_at=moment - timedelta(hours=2),
            )
        )

    async with site.sessions() as db:
        base = await resolve_today_primary_action(db, 1, now=NOW)
        assert base["adjustment_applied"]["adjusted"] is False
        assert base["reason"]
        assert base["rolling_brief"] is not None
        base_id = base["primary_action"]["meta"]["action_id"]

        # 1. "只有 10 分钟"
        ten_min = await resolve_today_primary_action(db, 1, now=NOW, available_minutes=10)
        assert ten_min["adjustment_applied"]["adjusted"] is True
        assert ten_min["adjustment_applied"]["available_minutes"] == 10
        assert ten_min["primary_action"]["estimated_minutes"] <= 10

        # 2. "换一个" excludes base_id for this turn only, without permanent skip
        swapped = await resolve_today_primary_action(db, 1, now=NOW, exclude_action_id=base_id)
        assert swapped["adjustment_applied"]["adjusted"] is True
        assert swapped["primary_action"]["meta"]["action_id"] != base_id
        assert swapped["adjustment_applied"]["fallback_to_original"] is False

        # Reverting returns exact original action
        restored = await resolve_today_primary_action(db, 1, now=NOW)
        assert restored["primary_action"]["meta"]["action_id"] == base_id

        # 3. "先不复习" pauses proactive review for today without deleting due items
        no_review = await resolve_today_primary_action(db, 1, now=NOW, skip_review_today=True)
        assert no_review["adjustment_applied"]["skip_review_today"] is True
        assert no_review["adjustment_applied"]["scope"] == "today"
        assert no_review["primary_action"]["meta"]["reason_code"] != "review_due"
        assert no_review["counts"]["due_anki"] == 1

        # Server validation rejects invalid minutes / malformed action_id
        with pytest.raises(ValueError):
            await resolve_today_primary_action(db, 1, now=NOW, available_minutes=-5)
        with pytest.raises(ValueError):
            await resolve_today_primary_action(db, 1, now=NOW, exclude_action_id="invalid-id")

    # 4. HTTP endpoint round-trip with server-validated query params
    async def override_db():
        async with site.sessions() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=1, username="learner")
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get(
                "/api/today/primary-action",
                params={
                    "available_minutes": 10,
                    "exclude_action_id": base_id,
                    "skip_review_today": "true",
                    "goal_id": bank.goal_id,
                },
            )
            assert resp.status_code == 200
            payload = resp.json()
            assert payload["adjustment_applied"]["adjusted"] is True
            assert payload["adjustment_applied"]["available_minutes"] == 10
            assert payload["adjustment_applied"]["skip_review_today"] is True
            assert payload["primary_action"]["estimated_minutes"] <= 10

            bad = await client.get("/api/today/primary-action", params={"available_minutes": 9999})
            assert bad.status_code == 422

            bad_id = await client.get("/api/today/primary-action", params={"exclude_action_id": "bad"})
            assert bad_id.status_code == 422

            # Launching an adjusted action records launch (never marks completion!)
            launch_id = payload["primary_action"]["meta"]["action_id"]
            start_resp = await client.post(
                "/api/today/primary-action/start",
                json={
                    "action_id": launch_id,
                    "request_id": "11111111-1111-4111-8111-111111111111",
                    "available_minutes": 10,
                    "exclude_action_id": base_id,
                    "skip_review_today": True,
                    "goal_id": bank.goal_id,
                },
            )
            assert start_resp.status_code == 200
            assert start_resp.json()["recorded"] is True
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_d12_exclude_action_falls_back_gracefully_when_no_alternative(site):
    # Pure new user with no goals/tasks/reviews -> only clarify_goal exists
    async with site.sessions() as db:
        base = await resolve_today_primary_action(db, 1, now=NOW)
        base_id = base["primary_action"]["meta"]["action_id"]
        fallback = await resolve_today_primary_action(db, 1, now=NOW, exclude_action_id=base_id)
        assert fallback["primary_action"]["meta"]["action_id"] == base_id
        assert fallback["adjustment_applied"]["adjusted"] is True
        assert fallback["adjustment_applied"]["fallback_to_original"] is True
        assert fallback["adjustment_applied"]["fallback_note"]


# ---------------------------------------------------------------------------
# Multi-Goal Rolling Plans & Shared Capacity Windows (D13, D14)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_d14_period_priorities_unambiguous_goal_attribution_no_leak(site, bank):
    async with site.sessions.begin() as db:
        goal_a = await db.get(Goal, bank.goal_id)
        goal_a.title = "Python 后端"
        goal_b = Goal(user_id=1, title="法语阅读", status="active")
        db.add(goal_b)
        await db.flush()
        goal_b_id = goal_b.id

        month_content = "\n".join([
            "- [ ] 整理本周通用错题本",
            "- [ ] [Python 后端] 完成索引与执行计划实验",
            f"- [ ] goal:{goal_b_id} 精读两篇法语新闻长难句",
            "- [ ] Python 后端与法语阅读双目标联调",
        ])
        db.add(
            PeriodPlan(
                user_id=1,
                period_type="month",
                period_key="2026-12",
                content=month_content,
                version=1,
            )
        )

    # Pure partition check
    goals_list = [(bank.goal_id, "Python 后端"), (goal_b_id, "法语阅读")]
    assert attribute_period_entry_to_goal("整理本周通用错题本", goals_list) is None
    assert attribute_period_entry_to_goal("[Python 后端] 完成索引实验", goals_list) == bank.goal_id
    assert attribute_period_entry_to_goal(f"goal:{goal_b_id} 精读两篇法语", goals_list) == goal_b_id
    assert attribute_period_entry_to_goal("Python 后端与法语阅读双目标联调", goals_list) is None

    part = partition_period_priorities_by_goal(month_content, goals_list)
    assert len(part["by_goal"][bank.goal_id]) == 1
    assert len(part["by_goal"][goal_b_id]) == 1
    assert len(part["global"]) == 2

    async with site.sessions() as db:
        prio_a = await rolling_period_priorities(
            db, 1, TODAY, goal_id=bank.goal_id, goal_title="Python 后端"
        )
        prio_b = await rolling_period_priorities(
            db, 1, TODAY, goal_id=goal_b_id, goal_title="法语阅读"
        )
        assert "完成索引与执行计划实验" in prio_a["month"]
        assert "法语" not in prio_a["month"]
        assert "通用错题本" not in prio_a["month"]

        assert "精读两篇法语新闻长难句" in prio_b["month"]
        assert "Python" not in prio_b["month"]
        assert "通用错题本" not in prio_b["month"]

        # Multi-goal rolling_study_brief uses ONLY goal B's unambiguous priority (never leaks A or ambiguous!)
        brief_b = await rolling_study_brief(
            db, 1, primary={"goal_id": goal_b_id, "kind": "choose_practice", "title": "法语阅读"}, now=NOW
        )
        assert "精读两篇法语新闻长难句" in brief_b["month"]
        assert "Python" not in brief_b["month"]
        assert "通用错题本" not in brief_b["month"]


@pytest.mark.asyncio
async def test_d14_allocate_shared_goal_windows_no_double_count_and_unknown_budget(site, bank):
    moment = to_db_utc(NOW)
    async with site.sessions.begin() as db:
        goal_a = await db.get(Goal, bank.goal_id)
        goal_a.title = "算法训练"
        goal_b = Goal(user_id=1, title="系统设计", status="active")
        db.add(goal_b)
        await db.flush()
        goal_b_id = goal_b.id

        # Locked task on Goal A (60 min today) + 30 min actual Pomodoro today
        locked_task = Task(
            goal_id=bank.goal_id,
            title="锁定任务：动态规划复盘",
            status="pending",
            planned_date=TODAY,
            date_locked=True,
            estimated_minutes=60,
        )
        task_b = Task(
            goal_id=goal_b_id,
            title="阅读分布式缓存章节",
            status="pending",
            planned_date=TODAY + timedelta(days=1),
            planner_origin="roadmap",
            estimated_minutes=45,
        )
        db.add_all([locked_task, task_b])
        await db.flush()
        db.add(
            Pomodoro(
                user_id=1,
                task_id=bank.task_id,
                duration=30,
                actual_duration=30,
                completed=True,
                record_origin="recorded",
                time_basis="utc",
                started_at=moment - timedelta(minutes=45),
                ended_at=moment - timedelta(minutes=15),
            )
        )

    async with site.sessions() as db:
        goal_a = await db.get(Goal, bank.goal_id)
        goal_b = await db.get(Goal, goal_b_id)

        # Case 1: Overlapping daytime (13:00-17:00 = 240m) and evening (16:00-19:00 = 180m)
        # Overlap 16:00-17:00 (60m) MUST be counted ONCE -> union = 360m (NOT 420m!)
        res = await allocate_shared_goal_windows(
            db,
            1,
            [goal_a, goal_b],
            today=TODAY,
            now=NOW,
            goal_windows={
                goal_a.id: [("13:00", "17:00")],
                goal_b.id: [("16:00", "19:00")],
            },
            time_zone="UTC",
        )
        assert res["total_budget_known"] is True
        assert res["total_capacity_minutes"] == 360
        assert res["overlap_minutes"] == 60
        assert res["actual_minutes"] == 30.0
        assert res["fixed_minutes"] == 60
        assert res["shared_free_minutes"] == 270
        assert res["total_allocated_minutes"] == 270
        assert (
            res["by_goal"][goal_a.id]["allocated_minutes"]
            + res["by_goal"][goal_b.id]["allocated_minutes"]
            == res["shared_free_minutes"]
        )
        assert (
            res["total_allocated_minutes"] + res["fixed_minutes"] + res["actual_minutes"]
            <= res["total_capacity_minutes"]
        )

        # Case 2: Exhausted budget (total window = 90m, actual 30m + locked 60m = 90m -> 0 free)
        exhausted = await allocate_shared_goal_windows(
            db,
            1,
            [goal_a, goal_b],
            today=TODAY,
            now=NOW,
            goal_windows={
                goal_a.id: [("18:00", "19:00")],
                goal_b.id: [("18:30", "19:30")],
            },
            time_zone="UTC",
        )
        assert exhausted["total_capacity_minutes"] == 90
        assert exhausted["overlap_minutes"] == 30
        assert exhausted["shared_free_minutes"] == 0
        assert exhausted["total_allocated_minutes"] == 0
        assert exhausted["by_goal"][goal_a.id]["deferred"] is True
        assert exhausted["by_goal"][goal_b.id]["deferred"] is True
        assert exhausted["by_goal"][goal_b.id]["next_step"] == "阅读分布式缓存章节"

        # Case 3: No windows and no availability configured -> unknown budget, never fabricate global remaining time
        unknown = await allocate_shared_goal_windows(
            db,
            1,
            [goal_a, goal_b],
            today=TODAY,
            now=NOW,
            time_zone="UTC",
        )
        assert unknown["total_budget_known"] is False
        assert unknown["total_capacity_minutes"] is None
        assert unknown["shared_free_minutes"] is None
        assert unknown["total_allocated_minutes"] is None
        assert unknown["by_goal"][goal_a.id]["allocated_minutes"] is None
        assert unknown["by_goal"][goal_b.id]["allocated_minutes"] is None
        assert unknown["by_goal"][goal_a.id]["next_step"]
        assert unknown["by_goal"][goal_b.id]["next_step"] == "阅读分布式缓存章节"


@pytest.mark.asyncio
async def test_d14_real_day_plan_windows_locked_primary_and_preload(site, bank, monkeypatch):
    from app.models.adaptive_schedule import ManualStudyTimeEntry
    from app.services import rolling_study_service as rolling

    async with site.sessions.begin() as db:
        other = Goal(user_id=1, title="法语阅读")
        db.add(other)
        await db.flush()
        task = await db.get(Task, bank.task_id)
        task.estimated_minutes, task.date_locked, task.planned_date = 40, True, TODAY
        db.add_all([
            DailyPlan(user_id=1, date=TODAY.isoformat(), content=(
                f"- [ ] [goal:{bank.goal_id}] 13:00-17:00 阅读\n"
                f"- [ ] [goal:{other.id}] 16:00-19:00 听写\n"
                "- [ ] 09:00-13:00 暂无归属\n- [x] 法语阅读 20:00-23:00 已完成")),
            ManualStudyTimeEntry(user_id=1, goal_id=bank.goal_id, task_id=task.id,
                                 local_date=TODAY, minutes=10, client_record_id="primary"),
        ])
    async with site.sessions() as db:
        primary = {"kind": "continue_task", "goal_id": bank.goal_id, "task_id": bank.task_id, "counts": {}}
        snap = await compute_lesson_budget(db, 1, primary=primary, now=NOW)
        assert snap["capacity_minutes"] == 360 and snap["overlap_minutes"] == 60
        assert snap["actual_minutes"] == 10 and snap["fixed_minutes"] == 0
        assert snap["shared_free_minutes"] == 320 and snap["task_remaining_minutes"] == 30
        assert snap["free_minutes"] == snap["allocated_minutes"] + 30
        scoped = await rolling_study_brief(db, 1, primary={"goal_id": other.id}, now=NOW)
        assert scoped["budget"]["fixed_minutes"] == 30
        assert scoped["budget"]["free_minutes"] + snap["allocated_minutes"] == 320
        switched = await rolling_study_brief(db, 1, primary={**primary, "task_id": None}, now=NOW, preloaded_budget=snap)
        assert switched["budget"]["free_minutes"] == snap["allocated_minutes"]
        assert switched["budget"]["task_remaining_minutes"] is None
        unrelated = await rolling_study_brief(db, 1, primary={"kind": "explicit_topic", "title": "语音"},
                                               now=NOW, preloaded_budget=snap)
        assert not unrelated["month"] and not unrelated["week"] and "next_step" not in unrelated["budget"]

        async def no_recompute(*args, **kwargs):
            pytest.fail("a preloaded decision must not re-read capacity")

        monkeypatch.setattr(rolling, "compute_lesson_budget", no_recompute)
        brief = await rolling_study_brief(db, 1, primary=primary, now=NOW, preloaded_budget=snap)
        assert "法语阅读" not in str(brief) and "review_minutes" not in snap
        account = await rolling_study_brief(db, 1, primary={**primary, "include_goal_allocations": True},
                                             now=NOW, preloaded_budget=snap)
        assert sum(a["allocated_minutes"] for a in account["budget"]["allocations"]) == 320
