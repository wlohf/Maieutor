"""Phase 4 acceptance tests: 48h auto-retest + concept lineage + variant review (T4.1) & Today primary action (T4.2)."""
from __future__ import annotations

import json
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models  # noqa: F401
from app.database import Base
from app.models.anki import AnkiCard
from app.models.chat import ChatConversation, ChatMessage
from app.models.concept import Concept, ConceptEdge, ConceptLink
from app.models.goal import Goal, Task
from app.models.material import Chapter, ChapterLearningState, Material
from app.models.outcome import GoalOutcomePolicy, OutcomeRetest
from app.models.question import Question, ReviewSchedule, WrongQuestion
from app.models.user import User
from app.routers.review import (
    ReviewCompleteRequest,
    complete_review_task,
    get_review_content,
    list_review_tasks,
    skip_review_task,
)
from app.services.outcome_attempt_service import submit_attempt
from app.services.outcome_service import policy_data, skip_retest
from app.services.review_lineage_service import (
    build_concept_lineage,
    build_two_step_variant_review,
)
from app.services.session_settlement_service import settle_conversation_session
from app.services.today_primary_action_service import resolve_today_primary_action
from app.utils.utc import utc_now_db


class FakeReviewProvider:
    def __init__(self, payload: dict):
        self.payload = payload
        self.max_output_tokens = 2048

    async def chat(self, messages, system_prompt="", temperature=0.0):
        return json.dumps(self.payload, ensure_ascii=False)


@pytest_asyncio.fixture
async def db_factory(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'phase4.db'}"
    engine = create_async_engine(url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with factory() as db:
        user = User(username="p4_learner", email="p4@test.local", hashed_password="x")
        db.add(user)
        await db.flush()
        mat = Material(
            user_id=user.id,
            title="Python 工程实战",
            file_type="md",
            content="# 第1章 作用域与闭包\n# 第2章 可变默认参数\n# 第3章 生成器与协程",
        )
        db.add(mat)
        await db.flush()
        ch1 = Chapter(material_id=mat.id, title="第1章 作用域与对象引用", content="引用与绑定", order_index=1)
        ch2 = Chapter(material_id=mat.id, title="第2章 可变默认参数陷阱", content="默认参数在定义时求值", order_index=2)
        ch3 = Chapter(material_id=mat.id, title="第3章 闭包晚绑定", content="循环变量晚绑定", order_index=3)
        db.add_all([ch1, ch2, ch3])
        await db.commit()
        ids = (user.id, mat.id, ch1.id, ch2.id, ch3.id)
    yield factory, ids
    await engine.dispose()


@pytest.mark.asyncio
async def test_t41_default_auto_schedule_true_assisted_answer_schedules_48h_and_skip_sticks(db_factory):
    """Acceptance #1: default auto_schedule=True; assisted answer auto-schedules 48h retest; explicit skip stays skipped."""
    factory, (user_id, mat_id, _ch1, ch2_id, _ch3) = db_factory
    async with factory() as db:
        goal = Goal(user_id=user_id, material_id=mat_id, title="掌握 Python 常见坑", status="active")
        db.add(goal)
        await db.flush()
        task = Task(goal_id=goal.id, chapter_id=ch2_id, title="掌握可变默认参数", status="pending")
        db.add(task)
        await db.flush()

        q1 = Question(
            user_id=user_id,
            chapter_id=ch2_id,
            question_type="choice",
            content="连续给两张订单加备注，为什么第二张里还有第一张的备注？",
            options=["A. 函数定义时默认列表只创建一次", "B. Python 缓存了返回值"],
            answer="A",
            explanation="可变默认参数在 def 执行时求值一次并跨调用共享。",
        )
        q2 = Question(
            user_id=user_id,
            chapter_id=ch2_id,
            question_type="choice",
            content="为什么下一批任务继承了上一批的计数列表？",
            options=["A. 默认列表在函数定义时绑定", "B. 多线程共享堆内存"],
            answer="A",
            explanation="同样是可变默认参数共享实例导致的。",
        )
        db.add_all([q1, q2])
        await db.commit()

        # Default policy_data reports auto_schedule=True without any manual configuration
        assert policy_data(None, goal.id)["auto_schedule"] is True
        assert policy_data(None, goal.id)["retest_delay_days"] == 2

        # Submit an assisted answer (hints="assisted") with NO manual policy configuration
        ev = await submit_attempt(
            db,
            user_id,
            task,
            goal,
            attempt_id=str(uuid.uuid4()),
            question_ref=None,
            answer_text="A",
            hint_exposure="assisted",
        )
        await db.commit()

        retest = await db.scalar(
            select(OutcomeRetest).where(OutcomeRetest.user_id == user_id, OutcomeRetest.evaluation_id == ev.id)
        )
        assert retest is not None
        assert retest.status in ("scheduled", "needs_question")
        assert retest.due_date is not None

        # Explicit skip marks status="skipped" permanently
        skipped = await skip_retest(db, user_id, retest.id)
        await db.commit()
        assert skipped is not None and skipped["status"] == "skipped"
        await db.refresh(retest)
        assert retest.status == "skipped"


@pytest.mark.asyncio
async def test_t41_lineage_bar_variant_question_honest_mastery_and_true_skip(db_factory):
    """Variant recall is practice, even with a high self-grade. Skip stays skipped."""
    factory, (user_id, _mat_id, _ch1, ch2_id, _ch3) = db_factory
    async with factory() as db:
        # Build explicit ConceptGraph lineage: 对象引用(pre) -> 可变默认参数(current) -> 闭包晚绑定(related)
        c_pre = Concept(user_id=user_id, name="对象引用与可变对象", name_normalized="对象引用与可变对象", description="可变对象被多个引用共享时修改会相互影响")
        c_cur = Concept(user_id=user_id, name="可变默认参数", name_normalized="可变默认参数", description="def 执行时只求值一次默认参数")
        c_rel = Concept(user_id=user_id, name="闭包晚绑定", name_normalized="闭包晚绑定", description="闭包在调用时而非定义时查找自由变量（晚绑定）")
        db.add_all([c_pre, c_cur, c_rel])
        await db.flush()
        db.add_all([
            ConceptEdge(
                user_id=user_id,
                from_concept_id=c_pre.id,
                to_concept_id=c_cur.id,
                edge_type="prerequisite_of",
            ),
            ConceptEdge(
                user_id=user_id,
                from_concept_id=c_cur.id,
                to_concept_id=c_rel.id,
                edge_type="related_to",
            ),
        ])
        await db.flush()

        # Settle a wrong question from Phase 3 -> auto-links into 48h ReviewSchedule!
        conv = ChatConversation(user_id=user_id, title="第2章对话", chapter_id=ch2_id)
        db.add(conv)
        await db.flush()
        m1 = ChatMessage(conversation_id=conv.id, role="user", status="completed", content="我弄错了默认列表参数的求值时机")
        db.add(m1)
        await db.commit()
        conv_id, m1_id, c_cur_id = conv.id, m1.id, c_cur.id

        settle_provider = FakeReviewProvider(
            {
                "cards": [],
                "wrong_questions": [
                    {
                        "content": "连续给两张订单加备注，为什么第二张里还有第一张的备注？",
                        "answer": "默认列表在函数定义时只创建一次，跨调用共享同一对象。",
                        "explanation": "应使用 None 作为默认值并在函数体内部新建 list。",
                        "knowledge_point": "可变默认参数",
                        "evidence_message_ids": [m1_id],
                    }
                ],
            }
        )
        settle_res = await settle_conversation_session(
            db, user_id, conv_id, trigger="manual", provider=settle_provider
        )
        await db.commit()
        assert len(settle_res["created_wrong_questions"]) == 1
        wq_id = settle_res["created_wrong_questions"][0]["id"]

        # Verify 48h ReviewSchedule was automatically scheduled!
        sched = await db.scalar(
            select(ReviewSchedule).where(
                ReviewSchedule.user_id == user_id,
                ReviewSchedule.item_type == "question",
                ReviewSchedule.item_id == wq_id,
            )
        )
        assert sched is not None
        assert sched.status == "pending"
        assert sched.interval_days == 2

        # Attach concept_id and fast-forward due time to simulate 48h elapsed
        wq = await db.get(WrongQuestion, wq_id)
        wq.concept_id = c_cur_id
        sched.scheduled_date = utc_now_db() - timedelta(hours=1)
        await db.commit()

        # Generate two-step lineage + variant review content
        variant_provider = FakeReviewProvider(
            {
                "question": "【新场景】批处理任务函数 `def enqueue(item, batch=[])` 跑完第一批后，为什么第二批里残留了第一批的任务 ID？",
                "type": "short_answer",
                "hint": "想想 `batch=[]` 是在每次调用 enqueue 时创建，还是在 def 定义时创建。",
                "reference_answer": "默认列表在 def 定义时仅初始化一次，每次不传 batch 都会复用同一个列表实例。",
                "explanation": "改写为 `batch=None`，函数内部 `if batch is None: batch = []`。",
            }
        )
        content = await build_two_step_variant_review(
            db, user_id=user_id, task=sched, provider=variant_provider
        )

        # Verify concept lineage bar contains upstream & downstream/confusable nodes + relation hints
        lineage = content["concept_lineage"]
        assert lineage["current"]["name"] == "可变默认参数"
        assert any(p["name"] == "对象引用与可变对象" and "共享" in p["relation_hint"] for p in lineage["prerequisites"])
        assert any(r["name"] == "闭包晚绑定" and "晚绑定" in r["relation_hint"] for r in lineage["related_or_next"])

        # Verify variant question is a fresh scenario, NOT verbatim original prompt
        vq = content["variant_question"]
        assert vq["is_variant"] is True
        assert vq["question"] != "连续给两张订单加备注，为什么第二张里还有第一张的备注？"
        assert "enqueue" in vq["question"]

        fallback = await build_two_step_variant_review(db, user_id=user_id, task=sched, provider=FakeReviewProvider({}))
        assert "默认列表在函数定义时只创建一次" not in fallback["variant_question"]["reference_answer"]
        assert fallback["variant_question"]["explanation"] is None

        # Complete with used_hint=True and high self-grade (quality=5) -> MUST NOT become mastered!
        actor = SimpleNamespace(id=user_id)
        assisted_res = await complete_review_task(
            task_id=sched.id,
            body=ReviewCompleteRequest(
                attempt_id=uuid.uuid4(),
                quality=5,
                user_answer="看提示后想起来是定义时创建一次",
                used_hint=True,
                lineage_explanation="与对象引用共享有关",
            ),
            db=db,
            current_user=actor,
        )
        await db.commit()
        assert assisted_res["honest_status"] == "assisted"
        assert assisted_res["mastery_status_after"] == assisted_res["mastery_status_before"] != "mastered"

        # A plausible free-text answer without a trusted rubric is not independently verified.
        indep_res = await complete_review_task(
            task_id=sched.id,
            body=ReviewCompleteRequest(
                attempt_id=uuid.uuid4(),
                quality=4,
                user_answer="默认参数表达式仅在函数定义时求值一次，因此跨调用共享同一可变列表对象。",
                used_hint=False,
            ),
            db=db,
            current_user=actor,
        )
        await db.commit()
        assert indep_res["honest_status"] == "unverified"
        assert indep_res["mastery_status_after"] == indep_res["mastery_status_before"] != "mastered"

        # Explicit skip removes task from active review list permanently
        skip_res = await skip_review_task(task_id=sched.id, db=db, current_user=actor)
        await db.commit()
        assert skip_res == {"ok": True, "task_id": sched.id, "status": "skipped"}
        remaining = await list_review_tasks(scope="all", item_type="all", skip=0, limit=50, db=db, current_user=actor)
        assert all(row["task_id"] != sched.id for row in remaining)


@pytest.mark.asyncio
async def test_t42_today_primary_action_strict_priority_and_auto_handoff(db_factory):
    """Acceptance #4: GET /api/today/primary-action enforces due_retest > continue_chapter > next_roadmap_step with automatic handoff."""
    factory, (user_id, mat_id, ch1_id, ch2_id, _ch3) = db_factory
    now = utc_now_db()

    # Case 1: Only AI dynamic roadmap exists -> picks next_roadmap_step
    async with factory() as db:
        mat = await db.get(Material, mat_id)
        mat.dynamic_roadmap_json = json.dumps(
            {
                "steps": [
                    {"chapter_id": ch2_id, "title": "第2章 可变默认参数陷阱", "reason": "高频面试坑，先立竿见影掌握"},
                    {"chapter_id": ch1_id, "title": "第1章 作用域与对象引用", "reason": "再补底层引用机制"},
                ]
            },
            ensure_ascii=False,
        )
        await db.commit()

        res_roadmap = await resolve_today_primary_action(db, user_id, now=now)
        assert res_roadmap["primary_action"]["kind"] == "next_roadmap_step"
        assert "高频面试坑" in res_roadmap["primary_action"]["handoff"]
        assert f"chapter_id={ch2_id}" in res_roadmap["primary_action"]["route"]

        # Case 2: Add ChapterLearningState (auto-maintained by Phase 3) -> continue_chapter wins over roadmap!
        conv = ChatConversation(user_id=user_id, title="第2章精学", material_id=mat_id, chapter_id=ch2_id)
        db.add(conv)
        await db.flush()
        db.add(
            ChapterLearningState(
                user_id=user_id,
                chapter_id=ch2_id,
                current_stop_point="上次靠提示区分了可变默认参数和闭包晚绑定，下次从独立判断开始",
                last_conversation_id=conv.id,
            )
        )
        await db.commit()

        res_continue = await resolve_today_primary_action(db, user_id, now=now)
        assert res_continue["primary_action"]["kind"] == "continue_chapter"
        assert "可变默认参数和闭包晚绑定" in res_continue["primary_action"]["handoff"]
        assert res_continue["primary_action"]["route"] == f"/conversations/{conv.id}"

        # Case 3: Add due ReviewSchedule -> due_retest wins over continue_chapter!
        db.add(
            ReviewSchedule(
                user_id=user_id,
                item_type="chapter",
                item_id=ch2_id,
                scheduled_date=now - timedelta(minutes=30),
                interval_days=2,
                ease_factor=250,
                repetitions=0,
                status="pending",
                is_archived=False,
            )
        )
        await db.commit()

        res_due = await resolve_today_primary_action(db, user_id, now=now)
        assert res_due["primary_action"]["kind"] == "due_retest"
        assert res_due["primary_action"]["cta"] == "用 3 分钟完成复测"
        assert res_due["primary_action"]["route"] == f"/review?start=1&task_id={res_due['primary_action']['meta']['review_id']}"
        assert "可变默认参数和闭包晚绑定" in res_due["primary_action"]["handoff"]
