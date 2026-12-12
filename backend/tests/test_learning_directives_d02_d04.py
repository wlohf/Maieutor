"""Comprehensive unit and integration tests for G1 D02-D04:
User Directive Lifecycle & Handoff Override Separation (including F7).
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models.agent import AgentJob
from app.models.anki import AnkiCard
from app.models.chat import ChatConversation, ChatMessage
from app.models.coach import CoachPreference
from app.models.goal import Goal
from app.models.learning_handoff import LearningHandoff
from app.models.material import Chapter, Material
from app.models.question import ReviewSchedule
from app.models.user import User
from app.schemas.learning_handoff import HandoffContent, HandoffNextStep, HandoffSave
from app.services.handoff_refinement import (
    apply_chat_instruction,
    change_next_step,
    consume_matching_directives,
    current_handoff,
    get_active_directives,
    invalidate_scope_directives,
    prepare_handoff,
    run_due_handoffs,
)
from app.services.learning_directives import (
    apply_directive_consumption,
    build_directive,
    cancel_directives,
    effective_directive_status,
    filter_active_directives,
    format_directive_echo,
    invalidate_directives_for_target,
    parse_user_directive,
    parse_user_directives,
    select_display_directive,
    upsert_directive,
)
from app.services.learning_handoff_service import (
    auto_sync_daily_handoff,
    read_handoff,
    save_handoff,
)


class _StubProvider:
    def __init__(self, payload: dict):
        self.payload = payload
        self.calls = 0

    async def chat(self, messages, system_prompt=None, temperature=0.2):
        self.calls += 1
        return json.dumps(self.payload, ensure_ascii=False)

    async def aclose(self):
        return None


class PureDirectiveParserAndLifecycleTests(unittest.TestCase):
    """Pure domain tests: 0 DB, 0 LLM, 0 implicit clock."""

    def test_signoff_pauses_now_and_leaves_only_the_next_lesson_instruction(self):
        from app.services.learning_intent import parse_turn_intent

        for ending in ("今天先到这里", "今天就先到这儿吧", "今天到这了"):
            text = ending + "，下次先讲异常不匹配时会去哪。"
            turn = parse_turn_intent(text)
            self.assertEqual((turn.intent, turn.allow_questions), ("stop", 0))
            self.assertEqual([(d.timing, d.target_label) for d in parse_user_directives(text)],
                             [("next_time", "异常不匹配时会去哪")])
        self.assertNotEqual(parse_turn_intent('解释“今天先到这里”这句话').intent, 'stop')
        self.assertEqual(parse_turn_intent('只查词：traceback 在 Python 里是什么意思？').intent, 'direct_answer')

    def test_d02_parses_cn_en_prefixed_multisentece_and_negations(self):
        p1 = parse_user_directive("好，那明天先做我的项目吧")
        self.assertIsNotNone(p1)
        self.assertEqual(p1.action, "directive")
        self.assertEqual(p1.kind, "prefer_next")
        self.assertEqual(p1.timing, "tomorrow")
        self.assertEqual(p1.target_kind, "project")
        self.assertEqual(p1.target_label, "我的项目")

        p2 = parse_user_directive("今天懂了。明天先别学第三章")
        self.assertIsNotNone(p2)
        self.assertEqual(p2.action, "directive")
        self.assertEqual(p2.kind, "avoid")  # Negation must NEVER invert to prefer_next!
        self.assertEqual(p2.timing, "tomorrow")
        self.assertEqual(p2.target_kind, "chapter")
        self.assertEqual(p2.target_id, 3)
        self.assertEqual(p2.target_label, "第三章")

        p3 = parse_user_directive("Tomorrow, start with my project.")
        self.assertIsNotNone(p3)
        self.assertEqual(p3.action, "directive")
        self.assertEqual(p3.kind, "start_at")
        self.assertEqual(p3.timing, "tomorrow")
        self.assertEqual(p3.target_kind, "project")
        self.assertEqual(p3.target_label, "my project")

        p4 = parse_user_directive("今天先不复习")
        self.assertIsNotNone(p4)
        self.assertEqual(p4.kind, "avoid")
        self.assertEqual(p4.timing, "today")
        self.assertEqual(p4.target_kind, "review")

        p5 = parse_user_directive("下次从第三章开始")
        self.assertIsNotNone(p5)
        self.assertEqual(p5.kind, "start_at")
        self.assertEqual(p5.timing, "next_time")
        self.assertEqual(p5.target_kind, "chapter")
        self.assertEqual(p5.target_id, 3)

        p6 = parse_user_directive("Tomorrow, don't study chapter 3.")
        self.assertIsNotNone(p6)
        self.assertEqual(p6.kind, "avoid")
        self.assertEqual(p6.timing, "tomorrow")
        self.assertEqual(p6.target_kind, "chapter")
        self.assertEqual(p6.target_id, 3)

        p7 = parse_user_directive("Skip review today.")
        self.assertIsNotNone(p7)
        self.assertEqual(p7.kind, "avoid")
        self.assertEqual(p7.timing, "today")
        self.assertEqual(p7.target_kind, "review")

        p8 = parse_user_directive("Next time, start from chapter 3.")
        self.assertIsNotNone(p8)
        self.assertEqual(p8.kind, "start_at")
        self.assertEqual(p8.timing, "next_time")
        self.assertEqual(p8.target_kind, "chapter")
        self.assertEqual(p8.target_id, 3)

    def test_d02_long_term_candidate_and_cancel_and_ambiguous_target(self):
        for msg in ("以后多用例子", "长期先给示范再出题", "From now on, always use more examples."):
            parsed = parse_user_directive(msg)
            self.assertIsNotNone(parsed, msg)
            self.assertEqual(parsed.kind, "long_term_candidate", msg)
            self.assertEqual(parsed.timing, "long_term", msg)

        for cancel_msg in (
            "取消",
            "撤销",
            "取消刚才的安排",
            "恢复自动",
            "下一步恢复自动安排",
            "Cancel that override.",
            "Undo",
            "Restore automatic schedule",
        ):
            parsed = parse_user_directive(cancel_msg)
            self.assertIsNotNone(parsed, cancel_msg)
            self.assertEqual(parsed.action, "cancel", cancel_msg)

        ambiguous_cn = parse_user_directive("明天先做那个")
        self.assertIsNotNone(ambiguous_cn)
        self.assertTrue(ambiguous_cn.needs_clarification)
        self.assertEqual(ambiguous_cn.target_kind, "unknown")

        ambiguous_en = parse_user_directive("Tomorrow, start with that.")
        self.assertIsNotNone(ambiguous_en)
        self.assertTrue(ambiguous_en.needs_clarification)
        self.assertEqual(ambiguous_en.target_kind, "unknown")

    def test_d02_excludes_quotes_questions_translations_examples_conditionals(self):
        non_directives = [
            # Quotes (all styles)
            '他说“明天先做我的项目”',
            '她说「明天先做我的项目」',
            "他写的是‘下次从第三章开始’",
            '"Tomorrow, start with my project."',
            "'Tomorrow, start with my project.'",
            '把"明天先做我的项目"记下来',
            # Questions (CN & EN, with & without ?)
            "明天先复习吗？",
            "明天先做我的项目吗",
            "明天要不要先做我的项目",
            "明天是不是先学第三章",
            "今天先不复习可以吗",
            "Can we start with my project tomorrow?",
            "Can we start with my project tomorrow",
            "Should I skip review today?",
            "Should I start with chapter 3 tomorrow",
            "Tomorrow, start with my project?",
            # Translation & example wrappers
            "翻译：明天先做我的项目",
            "把“明天先做我的项目”翻译成英文",
            "Translate: Tomorrow, start with my project.",
            'Translate "Tomorrow, start with my project." into Chinese',
            "比如明天先做我的项目",
            "例如：下次从第三章开始",
            "举个例子，今天先不复习",
            "For example, start with my project tomorrow.",
            "e.g. tomorrow start with chapter 3",
            # Conditionals / hypotheticals
            "如果明天有时间，先做我的项目",
            "假如明天不忙就先学第三章",
            "要是今天太累就不复习了",
            "If I have time tomorrow, start with my project.",
            "Suppose tomorrow we start with chapter 3.",
            "What if we skip review today",
            # Progress report / casual chat
            "今天懂了",
            "今天学了向量点积",
            "Today I learned chapter 3.",
            "周末去哪玩？",
        ]
        for msg in non_directives:
            self.assertEqual(parse_user_directives(msg), [], f"Should ignore: {msg}")

        # Mixed: excluded question + valid directive in same message
        mixed = parse_user_directives("今天先复习吗？好，那明天先做我的项目吧。")
        self.assertEqual(len(mixed), 1)
        self.assertEqual(mixed[0].kind, "prefer_next")
        self.assertEqual(mixed[0].target_label, "我的项目")

        # Multi-clause: two directives in one message
        both = parse_user_directives("明天先做A，下次从第三章开始")
        self.assertEqual(len(both), 2)
        self.assertEqual((both[0].timing, both[0].target_label), ("tomorrow", "A"))
        self.assertEqual((both[1].timing, both[1].target_id), ("next_time", 3))

    def test_d02_echo_contains_scope_window_target_and_undo_hint(self):
        now = datetime(2026, 12, 11, 12, 0)
        d_cn = build_directive(
            parse_user_directive("好，那明天先做我的项目吧"),
            user_id=1,
            scope="goal:10",
            source="chat_verbal",
            local_day=date(2026, 12, 11),
            created_at=now,
            timezone="Asia/Shanghai",
            directive_id="d1",
        )
        echo_cn = format_directive_echo(d_cn, scope_label="Agent实战")
        self.assertIn("明天", echo_cn)
        self.assertIn("2026-12-12", echo_cn)
        self.assertIn("我的项目", echo_cn)
        self.assertIn("Agent实战", echo_cn)
        self.assertIn("可撤销", echo_cn)

        d_en = build_directive(
            parse_user_directive("Tomorrow, start with my project."),
            user_id=1,
            scope="goal:10",
            source="chat_verbal",
            local_day=date(2026, 12, 11),
            created_at=now,
            timezone="UTC",
            directive_id="d2",
        )
        echo_en = format_directive_echo(d_en, scope_label="Agent Project")
        self.assertIn("Tomorrow", echo_en)
        self.assertIn("2026-12-12", echo_en)
        self.assertIn("my project", echo_en)
        self.assertIn("Agent Project", echo_en)
        self.assertIn("undo", echo_en.lower())

    def test_d03_d04_pure_lifecycle_expiry_idempotency_replay_and_timezone(self):
        # 2026-12-11T17:00:00Z == 2026-12-12 01:00 Asia/Shanghai
        created_at = datetime(2026, 12, 11, 17, 0)
        day_sh = date(2026, 12, 12)

        d_today_avoid = build_directive(
            parse_user_directive("今天先不复习"),
            user_id=1,
            scope="goal:10",
            source="chat_verbal",
            local_day=day_sh,
            created_at=created_at,
            timezone="Asia/Shanghai",
            directive_id="avoid-rev",
        )
        self.assertEqual(d_today_avoid.effective_date, "2026-12-12")
        self.assertEqual(d_today_avoid.expires_date, "2026-12-12")
        # Active at 2026-12-12 23:59 Asia/Shanghai (2026-12-12T15:59Z)
        self.assertEqual(
            effective_directive_status(
                d_today_avoid, date(2026, 12, 12), now=datetime(2026, 12, 12, 15, 59)
            ),
            "active",
        )
        # Expired at 2026-12-13 00:01 Asia/Shanghai (2026-12-12T16:01Z), EVEN IF caller moved west to LA (still 2026-12-12)!
        self.assertEqual(
            effective_directive_status(
                d_today_avoid, date(2026, 12, 12), now=datetime(2026, 12, 12, 16, 1)
            ),
            "expired",
        )

        # Tomorrow directive: pending on Day 0, active on Day 1, expired on Day 2 (never rolls over)
        d_tmrw = build_directive(
            parse_user_directive("明天先做A"),
            user_id=1,
            scope="goal:10",
            source="chat_verbal",
            local_day=date(2026, 12, 11),
            created_at=datetime(2026, 12, 11, 12, 0),
            timezone="UTC",
            directive_id="tmrw-a",
        )
        d_next = build_directive(
            parse_user_directive("下次从第三章开始"),
            user_id=1,
            scope="goal:10",
            source="chat_verbal",
            local_day=date(2026, 12, 11),
            created_at=datetime(2026, 12, 11, 12, 1),
            timezone="UTC",
            directive_id="next-ch3",
        )
        raw_list = upsert_directive([], d_tmrw, local_day=date(2026, 12, 11))
        raw_list = upsert_directive(raw_list, d_next, local_day=date(2026, 12, 11))
        snapshot_before = json.dumps(raw_list, sort_keys=True)

        # Day 0: filter_active_directives excludes pending tomorrow directive without mutating input
        act_d0 = filter_active_directives(raw_list, date(2026, 12, 11))
        self.assertEqual([d["directive_id"] for d in act_d0], ["next-ch3"])
        self.assertEqual(json.dumps(raw_list, sort_keys=True), snapshot_before)

        # Day 0 substantive event on A cannot consume tomorrow's pending directive
        pre_res = apply_directive_consumption(
            raw_list,
            scope="goal:10",
            target_kind="task",
            target_label="A",
            event_id="evt-day0",
            event_occurred_at=datetime(2026, 12, 11, 15, 0),
            local_day=date(2026, 12, 11),
        )
        self.assertFalse(pre_res.changed)

        # Day 1: both active; dated tomorrow directive takes display priority
        act_d1 = filter_active_directives(raw_list, date(2026, 12, 12))
        self.assertEqual({d["directive_id"] for d in act_d1}, {"tmrw-a", "next-ch3"})
        self.assertEqual(
            select_display_directive(raw_list, date(2026, 12, 12))["directive_id"],
            "tmrw-a",
        )

        # Stale offline replay (occurred_at < created_at) cannot consume
        stale_res = apply_directive_consumption(
            raw_list,
            scope="goal:10",
            target_kind="task",
            target_label="A",
            event_id="evt-offline-old",
            event_occurred_at=datetime(2026, 12, 11, 11, 0),
            local_day=date(2026, 12, 12),
        )
        self.assertFalse(stale_res.changed)

        # Non-substantive events (lookup, click) & unrelated target/scope never consume
        for kwargs in (
            dict(scope="goal:10", target_kind="task", target_label="A", substantive=False),
            dict(scope="goal:10", target_kind="task", target_label="A", event_type="link_click"),
            dict(scope="goal:10", target_kind="task", target_label="A", event_type="lookup"),
            dict(scope="goal:10", target_kind="task", target_label="B"),
            dict(scope="goal:20", target_kind="task", target_label="A"),
            dict(scope="goal:10", target_kind="chapter", target_id=2, target_label="第二章"),
        ):
            res = apply_directive_consumption(
                raw_list,
                event_id=f"evt-noop-{uuid4().hex[:6]}",
                event_occurred_at=datetime(2026, 12, 12, 9, 0),
                local_day=date(2026, 12, 12),
                **kwargs,
            )
            self.assertFalse(res.changed, f"Unexpected consumption for {kwargs}")

        # Substantive event for A on Day 1 consumes tmrw-a once; replay is idempotent
        c1 = apply_directive_consumption(
            raw_list,
            scope="goal:10",
            target_kind="task",
            target_label="任务A",
            event_id="evt-a-start",
            event_occurred_at=datetime(2026, 12, 12, 10, 0),
            local_day=date(2026, 12, 12),
        )
        self.assertTrue(c1.changed)
        self.assertEqual(c1.consumed_ids, ["tmrw-a"])
        consumed_item = next(d for d in c1.directives if d["directive_id"] == "tmrw-a")
        self.assertEqual(consumed_item["status"], "consumed")
        self.assertEqual(consumed_item["consumed_event_id"], "evt-a-start")
        self.assertEqual(consumed_item["version"], 2)

        c1_replay = apply_directive_consumption(
            c1.directives,
            scope="goal:10",
            target_kind="task",
            target_label="任务A",
            event_id="evt-a-start",
            event_occurred_at=datetime(2026, 12, 12, 10, 0),
            local_day=date(2026, 12, 12),
        )
        self.assertFalse(c1_replay.changed)
        self.assertEqual(c1_replay.already_consumed_ids, ["tmrw-a"])
        self.assertEqual(
            next(d for d in c1_replay.directives if d["directive_id"] == "tmrw-a")["version"],
            2,
        )

        # Day 2 & Day 7: missed tmrw-a expires; next-ch3 stays active until chapter 3 starts or invalidated
        act_d2_missed = filter_active_directives(raw_list, date(2026, 12, 13))
        self.assertEqual([d["directive_id"] for d in act_d2_missed], ["next-ch3"])
        act_d7_missed = filter_active_directives(raw_list, date(2026, 12, 18))
        self.assertEqual([d["directive_id"] for d in act_d7_missed], ["next-ch3"])

        # Chapter 3 DB PK 105 with title "第三章 线性变换" consumes next-ch3!
        c_ch3 = apply_directive_consumption(
            c1.directives,
            scope="goal:10",
            target_kind="chapter",
            target_id=105,
            target_label="第三章 线性变换",
            event_id="evt-ch3-start",
            event_occurred_at=datetime(2026, 12, 18, 9, 0),
            local_day=date(2026, 12, 18),
        )
        self.assertTrue(c_ch3.changed)
        self.assertEqual(c_ch3.consumed_ids, ["next-ch3"])
        self.assertEqual(filter_active_directives(c_ch3.directives, date(2026, 12, 18)), [])

        # Target invalidation marks open next-time directive invalidated
        inv_list, inv_ids = invalidate_directives_for_target(
            raw_list, scope="goal:10", target_kind="chapter", target_id=3, target_label="第三章"
        )
        self.assertEqual(inv_ids, ["next-ch3"])
        self.assertEqual(
            next(d for d in inv_list if d["directive_id"] == "next-ch3")["status"],
            "invalidated",
        )

        # Cancel clears pending/active without deleting history
        canc_list, canc_ids = cancel_directives(
            raw_list, scope="goal:10", local_day=date(2026, 12, 11)
        )
        self.assertEqual(set(canc_ids), {"tmrw-a", "next-ch3"})
        self.assertEqual(filter_active_directives(canc_list, date(2026, 12, 12)), [])


class DirectiveHandoffIntegrationTests(unittest.IsolatedAsyncioTestCase):
    """Async SQLite integration tests for F7, D02, D03, D04 across services."""

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = create_async_engine(
            f"sqlite+aiosqlite:///{Path(self.tmp.name) / 'directives_d02_d04.sqlite'}"
        )
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as db:
            db.add(User(id=1, username="u1", email="u1@example.com", hashed_password="h", is_active=True))
            db.add(Material(id=2, user_id=1, title="Agent Handbook"))
            await db.flush()
            db.add(Chapter(id=30, material_id=2, title="第三章 检索路由", order_index=3))
            db.add(Goal(id=10, user_id=1, material_id=2, title="Agent 项目实战", status="active"))
            db.add(Goal(id=20, user_id=1, title="法语口语", status="active"))
            await db.commit()

    async def asyncTearDown(self):
        await self.engine.dispose()
        self.tmp.cleanup()

    async def _seed_day_activity(self, db, conv_id: int, text: str, moment: datetime, *, material_id: int | None = 2):
        conv = await db.get(ChatConversation, conv_id)
        if conv is None:
            conv = ChatConversation(
                id=conv_id, user_id=1, material_id=material_id, title=text[:40], updated_at=moment
            )
            db.add(conv)
            await db.flush()
        else:
            conv.updated_at = moment
        db.add(ChatMessage(conversation_id=conv_id, role="user", content=text, created_at=moment))
        await db.flush()

    async def test_f7_prefixed_en_and_rebuild_day1_day2_day7_never_resurrects(self):
        day0 = datetime(2026, 12, 11, 12, 0)
        day1 = datetime(2026, 12, 12, 10, 0)
        day2 = datetime(2026, 12, 13, 10, 0)
        day7 = datetime(2026, 12, 18, 10, 0)

        for case_idx, (phrase, expected_kind, expected_snippet) in enumerate(
            (
                ("好，那明天先做我的项目吧", "prefer_next", "明天先做我的项目吧"),
                ("Tomorrow, start with my project.", "start_at", "Tomorrow, start with my project"),
                ("明天先做我的项目", "prefer_next", "明天先做我的项目"),
            ),
            start=1,
        ):
            base_shift = timedelta(days=20 * (case_idx - 1))
            c_day0 = day0 + base_shift
            c_day1 = day1 + base_shift
            c_day2 = day2 + base_shift
            c_day7 = day7 + base_shift
            expected_eff = c_day1.date().isoformat()
            async with self.sessions.begin() as db:
                await self._seed_day_activity(
                    db, 100 + case_idx, f"Retrieval architecture session {case_idx}", c_day0
                )
                view0 = await prepare_handoff(db, 1, goal_id=10, timezone="UTC", now=c_day0)
                res = await apply_chat_instruction(db, 1, view0, phrase, timezone="UTC", now=c_day0)
                self.assertTrue(res["applied"], phrase)
                self.assertTrue(res["echo"], phrase)
                self.assertEqual(res["directives"][-1]["kind"], expected_kind)
                self.assertEqual(res["directives"][-1]["effective_date"], expected_eff)
                self.assertEqual(res["directives"][-1]["expires_date"], expected_eff)

            # Day 1: active across current_handoff, get_active_directives, and read_handoff (MCP/Web/Chat)
            async with self.sessions() as db:
                cur1 = await current_handoff(db, 1, goal_id=10, timezone="UTC", now=c_day1)
                self.assertEqual(cur1["handoff"]["next_step"], expected_snippet)
                self.assertTrue(cur1["next_step_overridden"])
                self.assertTrue(cur1["user_edited"])
                self.assertEqual(cur1["manual_next_step"], expected_snippet)
                self.assertEqual(cur1["active_directives"][0]["raw_text"], phrase)
                self.assertNotEqual(cur1["auto_next_step"], expected_snippet)
                read1 = await read_handoff(db, 1, goal_id=10, timezone="UTC", now=c_day1)
                self.assertEqual(read1["handoff"]["next_step"], expected_snippet)
                self.assertFalse(db.dirty or db.new)  # Read-only!

            # Day 1: complete/start project -> consumed once, auto_next_step restored
            async with self.sessions.begin() as db:
                consumed = await consume_matching_directives(
                    db,
                    1,
                    "goal:10",
                    target_kind="project",
                    target_id=10,
                    target_label="我的项目",
                    event_id=f"evt-proj-{uuid4().hex[:6]}",
                    occurred_at=c_day1 + timedelta(hours=1),
                    local_day=c_day1.date(),
                )
                self.assertTrue(consumed["changed"])
                self.assertEqual(consumed["active_directives"], [])

            # Day 1, Day 2, Day 7 rebuilds with new study messages & AI refinement NEVER resurrect
            for idx, moment in enumerate((c_day1 + timedelta(hours=2), c_day2, c_day7), start=1):
                async with self.sessions.begin() as db:
                    await self._seed_day_activity(
                        db, 100 + case_idx, f"fresh study session {case_idx}-{idx}", moment
                    )
                    rebuilt = await prepare_handoff(
                        db, 1, goal_id=10, timezone="UTC", now=moment, immediate=True
                    )
                    self.assertFalse(rebuilt["next_step_overridden"])
                    self.assertNotIn("我的项目", rebuilt["handoff"]["next_step"])
                    self.assertNotIn("my project", rebuilt["handoff"]["next_step"].lower())
                provider = _StubProvider(
                    {
                        "stage": f"Stage {idx}",
                        "next_lesson": f"Lesson {idx}",
                        "completed": [f"Done {idx}"],
                        "pending_verification": [],
                        "next_step": f"Auto AI step {idx}",
                    }
                )

                async def _factory(**kwargs):
                    return provider

                await run_due_handoffs(self.sessions, now=moment, create_provider_fn=_factory)
                async with self.sessions() as db:
                    after_ai = await current_handoff(db, 1, goal_id=10, timezone="UTC", now=moment)
                    self.assertEqual(after_ai["handoff"]["next_step"], f"Auto AI step {idx}")
                    self.assertFalse(after_ai["next_step_overridden"])
                    read_after = await read_handoff(db, 1, goal_id=10, timezone="UTC", now=moment)
                    self.assertEqual(read_after["handoff"]["next_step"], f"Auto AI step {idx}")

    async def test_f7_missed_tomorrow_directive_expires_on_day2_and_day7_never_rolls_over(self):
        day0 = datetime(2026, 12, 11, 14, 0)
        day2 = datetime(2026, 12, 13, 14, 0)
        day7 = datetime(2026, 12, 18, 14, 0)

        async with self.sessions.begin() as db:
            await self._seed_day_activity(db, 101, "studied graph rag", day0)
            view0 = await prepare_handoff(db, 1, goal_id=10, timezone="UTC", now=day0)
            auto0 = view0["auto_next_step"]
            res = await apply_chat_instruction(db, 1, view0, "明天先做我的项目", timezone="UTC", now=day0)
            self.assertTrue(res["applied"])

        # User misses Day 1 completely. On Day 2 read: expired, auto_next_step restored, 0 DB writes!
        async with self.sessions() as db:
            cur2 = await current_handoff(db, 1, goal_id=10, timezone="UTC", now=day2)
            self.assertEqual(cur2["handoff"]["next_step"], auto0)
            self.assertFalse(cur2["next_step_overridden"])
            self.assertEqual(cur2["active_directives"], [])
            self.assertEqual(cur2["user_directives"][0]["status"], "expired")
            self.assertEqual(
                await get_active_directives(db, 1, "goal:10", date(2026, 12, 13), now=day2),
                [],
            )
            read2 = await read_handoff(db, 1, goal_id=10, timezone="UTC", now=day2)
            self.assertEqual(read2["handoff"]["next_step"], auto0)
            self.assertFalse(db.dirty or db.new)

        # Day 2 & Day 7 rebuild NEVER recomputes "tomorrow" from Day 2/7's study_date
        for moment in (day2, day7):
            async with self.sessions.begin() as db:
                await self._seed_day_activity(db, 101, f"back on {moment.date()}", moment)
                rebuilt = await prepare_handoff(db, 1, goal_id=10, timezone="UTC", now=moment)
                self.assertFalse(rebuilt["next_step_overridden"])
                self.assertNotIn("我的项目", rebuilt["handoff"]["next_step"])
                self.assertEqual(rebuilt["active_directives"], [])
                expired_rec = next(
                    d for d in rebuilt["user_directives"] if d["target_label"] == "我的项目"
                )
                self.assertEqual(expired_rec["effective_date"], "2026-12-12")
                self.assertEqual(expired_rec["expires_date"], "2026-12-12")
                self.assertEqual(expired_rec["status"], "expired")

    async def test_d02_avoid_today_never_deletes_reviews_and_non_directives_write_nothing(self):
        day0 = datetime(2026, 12, 11, 10, 0)
        day1 = datetime(2026, 12, 12, 10, 0)

        async with self.sessions.begin() as db:
            db.add(
                AnkiCard(
                    id=501, user_id=1, chapter_id=30, front="Q1", back="A1", due_at=day0
                )
            )
            db.add(
                ReviewSchedule(
                    id=601,
                    user_id=1,
                    item_type="chapter",
                    item_id=30,
                    scheduled_date=day0,
                    status="pending",
                )
            )
            await self._seed_day_activity(db, 102, "studied ch3", day0)
            view0 = await prepare_handoff(db, 1, goal_id=10, timezone="UTC", now=day0)
            ver0 = view0["version"]

            # Quotes, questions, translations, conditionals, long-term candidate, ambiguous -> ZERO writes!
            for ignored in (
                "明天先做我的项目吗？",
                '翻译“明天先做我的项目”',
                "如果明天有空先做我的项目",
                "以后多用例子",
                "明天先做那个",
            ):
                out = await apply_chat_instruction(db, 1, view0, ignored, timezone="UTC", now=day0)
                self.assertFalse(out["applied"], ignored)

            after_ignored = await current_handoff(db, 1, goal_id=10, timezone="UTC", now=day0)
            self.assertEqual(after_ignored["version"], ver0)
            self.assertEqual(after_ignored["user_directives"], [])

            # "今天先不复习" -> avoid directive active Day 0 only, review tasks untouched!
            avoid_res = await apply_chat_instruction(db, 1, view0, "今天先不复习", timezone="UTC", now=day0)
            self.assertTrue(avoid_res["applied"])
            self.assertIn("可撤销", avoid_res["echo"])

            # "今天懂了。明天先别学第三章" -> avoid chapter 3 tomorrow, NOT inverted!
            cur = await current_handoff(db, 1, goal_id=10, timezone="UTC", now=day0)
            avoid_ch3 = await apply_chat_instruction(
                db, 1, cur, "今天懂了。明天先别学第三章", timezone="UTC", now=day0
            )
            self.assertTrue(avoid_ch3["applied"])
            ch3_dir = next(
                d for d in avoid_ch3["directives"] if d["target_kind"] == "chapter"
            )
            self.assertEqual(ch3_dir["kind"], "avoid")
            self.assertEqual(ch3_dir["target_id"], 3)

        async with self.sessions() as db:
            # Review tasks MUST NOT be deleted
            self.assertIsNotNone(await db.get(AnkiCard, 501))
            self.assertIsNotNone(await db.get(ReviewSchedule, 601))
            # Day 0: only "今天先不复习" is active
            d0_active = await get_active_directives(db, 1, "goal:10", date(2026, 12, 11), now=day0)
            self.assertEqual(len(d0_active), 1)
            self.assertEqual((d0_active[0]["kind"], d0_active[0]["target_kind"]), ("avoid", "review"))
            # Day 1: "今天先不复习" expired; "明天先别学第三章" is active
            d1_active = await get_active_directives(db, 1, "goal:10", date(2026, 12, 12), now=day1)
            self.assertEqual(len(d1_active), 1)
            self.assertEqual((d1_active[0]["kind"], d1_active[0]["target_id"]), ("avoid", 3))

    async def test_d03_coexisting_tomorrow_and_next_time_and_invalidation(self):
        day0 = datetime(2026, 12, 11, 10, 0)
        day1 = datetime(2026, 12, 12, 10, 0)
        day7 = datetime(2026, 12, 18, 10, 0)

        async with self.sessions.begin() as db:
            await self._seed_day_activity(db, 103, "planning next steps", day0)
            view0 = await prepare_handoff(db, 1, goal_id=10, timezone="UTC", now=day0)
            r1 = await apply_chat_instruction(db, 1, view0, "明天先做A", timezone="UTC", now=day0)
            self.assertTrue(r1["applied"])
            r2 = await apply_chat_instruction(
                db, 1, r1["handoff"], "下次从第三章开始", timezone="UTC", now=day0 + timedelta(minutes=1)
            )
            self.assertTrue(r2["applied"])

        # Day 1: unrelated events, lookups, clicks, other goal -> zero consumption
        async with self.sessions.begin() as db:
            for call_kwargs in (
                dict(scope="goal:10", target_kind="topic", target_label="A", event_type="lookup"),
                dict(scope="goal:10", target_kind="topic", target_label="A", substantive=False),
                dict(scope="goal:10", target_kind="task", target_label="B"),
                dict(scope="goal:20", target_kind="chapter", target_id=3, target_label="第三章"),
            ):
                out = await consume_matching_directives(
                    db,
                    1,
                    event_id=f"evt-no-{uuid4().hex[:6]}",
                    occurred_at=day1,
                    local_day=date(2026, 12, 12),
                    **call_kwargs,
                )
                self.assertFalse(out["changed"])

        # Day 7 without consuming A: "明天先做A" expired, "下次从第三章开始" still active!
        async with self.sessions() as db:
            d7_active = await get_active_directives(db, 1, "goal:10", date(2026, 12, 18), now=day7)
            self.assertEqual(len(d7_active), 1)
            self.assertEqual(d7_active[0]["target_kind"], "chapter")
            self.assertEqual(d7_active[0]["target_id"], 3)

        # Invalidate chapter 3 -> "下次从第三章开始" invalidated and auto_next_step restored
        async with self.sessions.begin() as db:
            inv = await invalidate_scope_directives(
                db,
                1,
                "goal:10",
                target_kind="chapter",
                target_id=30,
                target_label="第三章 检索路由",
                local_day=date(2026, 12, 18),
                now=day7,
            )
            self.assertTrue(inv["changed"])
            self.assertEqual(inv["active_directives"], [])

    async def test_d04_concurrency_stale_replay_timezone_handwritten_restore_and_legacy(self):
        # Part A: Hand-written LearningHandoff body & next_step survive directive overlay + cancel/expiry
        day0_sh_utc = datetime(2026, 12, 11, 17, 0)  # 2026-12-12 01:00 Asia/Shanghai
        day1_sh_utc = datetime(2026, 12, 12, 17, 0)  # 2026-12-13 01:00 Asia/Shanghai (still 12-12 in LA!)
        day2_sh_utc = datetime(2026, 12, 13, 17, 0)  # 2026-12-14 01:00 Asia/Shanghai

        handwritten = HandoffContent(
            stage="手写阶段 · 检索架构",
            teaching_round=2,
            next_lesson="手写课节 · 路由评测",
            completed=["手写完成项"],
            pending_verification=["手写待核验项"],
            next_step="手写下一步：跑通评测基准",
            evidence_refs=[],
        )
        async with self.sessions.begin() as db:
            db.add(CoachPreference(user_id=1, time_zone="Asia/Shanghai"))
            await db.flush()
            await save_handoff(
                db, 1, HandoffSave(goal_id=10, card=handwritten), now=day0_sh_utc
            )
            cur0 = await current_handoff(db, 1, goal_id=10, now=day0_sh_utc)
            self.assertEqual(cur0["study_date"], "2026-12-12")
            self.assertEqual(cur0["generated_by"], "saved")
            res = await apply_chat_instruction(
                db, 1, cur0, "明天先做我的项目", now=day0_sh_utc
            )
            self.assertTrue(res["applied"])
            # Anchored to Asia/Shanghai creation day (2026-12-12) + 1 = 2026-12-13!
            self.assertEqual(res["directives"][0]["effective_date"], "2026-12-13")
            self.assertEqual(res["directives"][0]["expires_date"], "2026-12-13")
            self.assertEqual(res["directives"][0]["timezone"], "Asia/Shanghai")

        # On 2026-12-13 01:00 Shanghai (day1_sh_utc): active across current_handoff & read_handoff
        async with self.sessions() as db:
            cur1 = await current_handoff(db, 1, goal_id=10, now=day1_sh_utc)
            self.assertEqual(cur1["handoff"]["next_step"], "明天先做我的项目")
            self.assertEqual(cur1["handoff"]["stage"], "手写阶段 · 检索架构")
            read1 = await read_handoff(db, 1, goal_id=10, now=day1_sh_utc)
            self.assertEqual(read1["handoff"]["next_step"], "明天先做我的项目")

        # Stale offline replay event from BEFORE directive creation cannot consume it!
        async with self.sessions.begin() as db:
            stale = await consume_matching_directives(
                db,
                1,
                "goal:10",
                target_kind="project",
                target_label="我的项目",
                event_id="evt-stale-offline",
                occurred_at=day0_sh_utc - timedelta(minutes=30),
                local_day=date(2026, 12, 13),
            )
            self.assertFalse(stale["changed"])

        # Switch user's timezone to America/Los_Angeles on day2_sh_utc (2026-12-14 01:00 Shanghai = 2026-12-13 09:00 LA!)
        # Because expiry is anchored to creation TZ (Asia/Shanghai 2026-12-13), it MUST be expired everywhere!
        async with self.sessions.begin() as db:
            (await db.get(CoachPreference, 1)).time_zone = "America/Los_Angeles"
        async with self.sessions() as db:
            cur2 = await current_handoff(db, 1, goal_id=10, now=day2_sh_utc)
            self.assertFalse(cur2["next_step_overridden"])
            self.assertEqual(cur2["handoff"]["next_step"], "手写下一步：跑通评测基准")
            self.assertEqual(cur2["handoff"]["stage"], "手写阶段 · 检索架构")
            self.assertEqual(cur2["handoff"]["completed"], ["手写完成项"])
            read2 = await read_handoff(db, 1, goal_id=10, now=day2_sh_utc)
            self.assertEqual(read2["handoff"]["next_step"], "手写下一步：跑通评测基准")
            self.assertEqual(
                await get_active_directives(db, 1, "goal:10", date(2026, 12, 13), now=day2_sh_utc),
                [],
            )
            self.assertFalse(db.dirty or db.new)

        # Part B: Legacy pre-1.2 AgentJob record (no user_directives key) preserved untouched!
        legacy_moment = datetime(2026, 12, 11, 12, 0)
        async with self.sessions.begin() as db:
            db.add(ChatConversation(id=777, user_id=1, title="Legacy Chat", updated_at=legacy_moment))
            db.add(
                AgentJob(
                    id="legacy-job-777",
                    user_id=1,
                    agent="daily_handoff",
                    task="refine",
                    status="completed",
                    run_key="handoff:conversation:777",
                    payload={"fingerprint": "old-fp", "timezone": "UTC"},
                    result={
                        "status": "ready",
                        "scope_key": "conversation:777",
                        "goal_id": None,
                        "goal_title": None,
                        "study_date": "2026-12-09",
                        "is_today": False,
                        "generated_by": "heuristic",
                        "updated_at": "2026-12-09T12:00:00Z",
                        "continue_route": "/conversations/777",
                        "handoff": {
                            "stage": "Legacy stage",
                            "teaching_round": None,
                            "next_lesson": "Legacy lesson",
                            "completed": [],
                            "pending_verification": [],
                            "next_step": "旧版手工安排",
                            "evidence_refs": [],
                        },
                        "version": 3,
                        "next_step_overridden": True,
                        "automatic_step": "旧版自动建议",
                        "saved_version": None,
                    },
                )
            )
        async with self.sessions() as db:
            legacy_view = await current_handoff(
                db, 1, conversation_id=777, timezone="UTC", now=datetime(2026, 12, 15, 12, 0)
            )
            self.assertIsNotNone(legacy_view)
            self.assertEqual(legacy_view["study_date"], "2026-12-09")
            self.assertEqual(legacy_view["handoff"]["next_step"], "旧版手工安排")
            self.assertTrue(legacy_view["next_step_overridden"])
            self.assertTrue(legacy_view["user_edited"])
            self.assertEqual(legacy_view["manual_next_step"], "旧版手工安排")
            self.assertEqual(legacy_view["auto_next_step"], "旧版自动建议")
            self.assertEqual(legacy_view["user_directives"], [])
            self.assertFalse(db.dirty or db.new)

    async def test_d04_manual_edit_cancel_specific_directive_and_concurrent_refine_fencing(self):
        day0 = datetime(2026, 12, 11, 12, 0)
        day1 = datetime(2026, 12, 12, 12, 0)

        async with self.sessions.begin() as db:
            await self._seed_day_activity(db, 104, "concurrent test", day0, material_id=None)
            view0 = await auto_sync_daily_handoff(db, 1, conversation_id=104, now=day0, allow_llm=True)

        # In-flight AI refinement is fenced when user adds a directive mid-flight
        provider = _StubProvider(
            {"stage": "Late AI", "next_lesson": "Late AI", "next_step": "Late AI step"}
        )
        orig_chat = provider.chat

        async def _interleave(**kwargs):
            async with self.sessions.begin() as db:
                cur = await current_handoff(db, 1, conversation_id=104, now=day0)
                await change_next_step(
                    db,
                    1,
                    HandoffNextStep(
                        scope_key=cur["scope_key"],
                        study_date=cur["study_date"],
                        expected_version=cur["version"],
                        next_step="明天先做我的项目",
                    ),
                    now=day0,
                )
            return await orig_chat(**kwargs)

        provider.chat = _interleave

        async def _factory(**kwargs):
            return provider

        await run_due_handoffs(self.sessions, now=day0, create_provider_fn=_factory)
        self.assertEqual(provider.calls, 1)

        async with self.sessions() as db:
            on_day1 = await current_handoff(db, 1, conversation_id=104, now=day1)
            self.assertEqual(on_day1["handoff"]["next_step"], "明天先做我的项目")
            self.assertNotEqual(on_day1["handoff"]["stage"], "Late AI")
            dir_id = on_day1["active_directives"][0]["directive_id"]

        # Cancel specific directive by ID restores automatic suggestion
        async with self.sessions.begin() as db:
            restored = await change_next_step(
                db,
                1,
                HandoffNextStep(
                    scope_key=on_day1["scope_key"],
                    study_date=on_day1["study_date"],
                    expected_version=on_day1["version"],
                    next_step=None,
                    cancel_directive_id=dir_id,
                ),
                now=day1,
            )
            self.assertFalse(restored["next_step_overridden"])
            self.assertEqual(restored["handoff"]["next_step"], view0["auto_next_step"])
            self.assertEqual(restored["active_directives"], [])
            self.assertIn("撤销", restored["directive_echo"])

    async def test_d04_replacement_semantics_same_slot_and_opposite_polarity(self):
        day0 = datetime(2026, 12, 11, 10, 0)
        day1 = datetime(2026, 12, 12, 10, 0)

        async with self.sessions.begin() as db:
            await self._seed_day_activity(db, 110, "replacement test", day0)
            v0 = await prepare_handoff(db, 1, goal_id=10, timezone="UTC", now=day0)
            r1 = await apply_chat_instruction(db, 1, v0, "明天先做A", timezone="UTC", now=day0)
            r2 = await apply_chat_instruction(
                db, 1, r1["handoff"], "明天先做B", timezone="UTC", now=day0 + timedelta(minutes=1)
            )
            self.assertTrue(r2["applied"])
            all_dirs = r2["handoff"]["user_directives"]
            self.assertEqual(
                next(d for d in all_dirs if d["target_label"] == "A")["status"], "replaced"
            )
            self.assertEqual(
                next(d for d in all_dirs if d["target_label"] == "B")["status"], "pending"
            )

            # Opposite polarity on same target replaces the earlier directive
            r3 = await apply_chat_instruction(
                db, 1, r2["handoff"], "下次从第三章开始", timezone="UTC", now=day0 + timedelta(minutes=2)
            )
            r4 = await apply_chat_instruction(
                db, 1, r3["handoff"], "明天先别学第三章", timezone="UTC", now=day0 + timedelta(minutes=3)
            )
            all_after = r4["handoff"]["user_directives"]
            self.assertEqual(
                next(d for d in all_after if d["kind"] == "start_at" and d["target_id"] == 3)["status"],
                "replaced",
            )
            self.assertEqual(
                next(d for d in all_after if d["kind"] == "avoid" and d["target_id"] == 3)["status"],
                "pending",
            )

        async with self.sessions() as db:
            active_d1 = await get_active_directives(db, 1, "goal:10", date(2026, 12, 12), now=day1)
            self.assertEqual(
                {(d["kind"], d["target_label"]) for d in active_d1},
                {("prefer_next", "B"), ("avoid", "第三章")},
            )

    async def test_d02_chat_turn_enrichment_shares_learning_directives_and_skips_quotes(self):
        from unittest.mock import AsyncMock, patch
        from app.services.chat_turn_persistence import enrich_streamed_chat_turn
        from app.utils.utc import utc_now_db

        now = utc_now_db()
        async with self.sessions.begin() as db:
            await self._seed_day_activity(db, 120, "chat turn directive test", now, material_id=None)

        async def _noop(*args, **kwargs):
            return None

        with (
            patch("app.services.coach_idle_digest_worker.run_digest_job", new=AsyncMock(return_value=None)),
            patch("app.services.coach_chat_store.proactive_compact_conversation", new=AsyncMock(return_value=None)),
            patch("app.services.chat_turn_persistence.capture_realtime_self_reported_gaps", new=AsyncMock(return_value=[])),
        ):
            # 1. Quoted translation & long-term candidate -> zero directives persisted
            for msg in ('翻译“明天先做我的项目”', "以后多用例子"):
                await enrich_streamed_chat_turn(
                    conversation_id=120,
                    message=msg,
                    full_reply="好的。",
                    chat_mode="normal",
                    turn_id=f"turn-{uuid4().hex[:6]}",
                    user_id=1,
                    sessionmaker=self.sessions,
                    detect_wrong_questions_fn=_noop,
                )
            async with self.sessions() as db:
                cur = await current_handoff(db, 1, conversation_id=120, now=now)
                self.assertIsNotNone(cur)
                self.assertEqual(cur["user_directives"], [])
                self.assertFalse(cur["next_step_overridden"])

            # 2. Prefixed CN verbal directive -> persisted via learning_directives!
            await enrich_streamed_chat_turn(
                conversation_id=120,
                message="好，那明天先做我的项目吧",
                full_reply="已记下。",
                chat_mode="normal",
                turn_id=f"turn-{uuid4().hex[:6]}",
                user_id=1,
                sessionmaker=self.sessions,
                detect_wrong_questions_fn=_noop,
            )
            async with self.sessions() as db:
                tomorrow = now + timedelta(days=1)
                cur_tmrw = await current_handoff(db, 1, conversation_id=120, now=tomorrow)
                self.assertEqual(cur_tmrw["handoff"]["next_step"], "明天先做我的项目吧")
                self.assertTrue(cur_tmrw["next_step_overridden"])
                self.assertEqual(len(cur_tmrw["active_directives"]), 1)
                self.assertEqual(cur_tmrw["active_directives"][0]["source"], "chat_verbal")

    async def test_d04_router_handlers_expose_directive_fields_and_timezone_projection(self):
        from fastapi import Response
        from app.routers.learning_handoffs import auto_daily, edit_next_step, latest
        from app.utils.utc import utc_now_db

        async with self.sessions.begin() as db:
            user = await db.get(User, 1)
            await self._seed_day_activity(db, 130, "router test", utc_now_db().replace(microsecond=0))

        async with self.sessions() as db:
            user = await db.get(User, 1)
            auto_resp = await auto_daily(
                Response(), refresh=False, goal_id=10, zone="Asia/Shanghai", user=user, db=db
            )
            self.assertEqual(auto_resp["status"], "ready")
            self.assertIn("auto_next_step", auto_resp)
            self.assertEqual(auto_resp["user_directives"], [])
            self.assertFalse(auto_resp["user_edited"])

            edited = await edit_next_step(
                HandoffNextStep(
                    scope_key=auto_resp["scope_key"],
                    study_date=auto_resp["study_date"],
                    expected_version=auto_resp["version"],
                    next_step="下次从第三章开始",
                ),
                Response(),
                zone="Asia/Shanghai",
                user=user,
                db=db,
            )
            self.assertTrue(edited["user_edited"])
            self.assertEqual(edited["manual_next_step"], "下次从第三章开始")
            self.assertEqual(edited["handoff"]["next_step"], "下次从第三章开始")
            self.assertEqual(len(edited["active_directives"]), 1)
            self.assertIn("第三章", edited["directive_echo"])
            self.assertIn("可撤销", edited["directive_echo"])

            read_resp = await latest(
                Response(), goal_id=10, study_date=None, zone="Asia/Shanghai", user=user, db=db
            )
            self.assertEqual(read_resp["handoff"]["next_step"], "下次从第三章开始")

