"""Phase 3 acceptance tests: lossless 30-min settlement (T3.1) & 3-layer chapter continuation (T3.2)."""
from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models  # noqa: F401
from app.ai.model_profile import resolve_profile
from app.database import Base
from app.models.anki import AnkiCard
from app.models.chat import ChatConversation, ChatMessage
from app.models.coach import CoachPreference
from app.models.material import Chapter, ChapterLearningState, Material
from app.models.memory import ConversationSummary, UserMemory
from app.models.question import Question, ReviewSchedule, WrongQuestion
from app.models.user import User
from app.services.chapter_continuation_service import (
    build_chapter_continuation_context,
    continue_chapter_in_new_window,
    get_conversation_chapter_handoff,
)
from app.services.coach_conversation_search import read_conversation
from app.services.coach_idle_digest_worker import (
    idle_digest_candidates,
    idle_settlement_candidates,
    run_idle_settlement_iteration,
)
from app.services.conversation_digest import digest_history_slice
from app.services.conversation_digest_service import (
    MemoryCandidate,
    _apply_memory_candidate,
)
from app.services.session_settlement_service import (
    get_conversation_settlement,
    settle_conversation_session,
)
from app.utils.utc import utc_now_db


class FakeProvider:
    def __init__(self, handler):
        self.handler = handler
        self.calls: list[str] = []
        self.max_output_tokens = 2048
        self.model = "fake-settlement-model"
        self.model_profile = resolve_profile("", "fake-settlement-model", user={"context_window": 32000})

    async def chat(self, *, messages, system_prompt="", temperature=0.0):
        prompt = messages[-1]["content"]
        self.calls.append(prompt)
        result = self.handler(prompt, len(self.calls))
        return json.dumps(result, ensure_ascii=False) if isinstance(result, dict) else str(result)


@pytest_asyncio.fixture
async def db_factory(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'phase3.db'}"
    engine = create_async_engine(url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with factory() as db:
        user = User(username="p3_learner", email="p3@test.local", hashed_password="x")
        db.add(user)
        await db.flush()
        mat = Material(user_id=user.id, title="深度学习原理", file_type="md", content="# 第3章 反向传播")
        db.add(mat)
        await db.flush()
        chap = Chapter(material_id=mat.id, title="第3章 反向传播与梯度", content="梯度传播与链式法则", order_index=1)
        db.add(chap)
        await db.commit()
        user_id, mat_id, chap_id = user.id, mat.id, chap.id
    yield factory, user_id, mat_id, chap_id
    await engine.dispose()


@pytest.mark.asyncio
async def test_t31_misjudgment_corrected_in_later_turn_creates_zero_cards(db_factory):
    """Acceptance #1: AI misjudges at turn 3 -> user corrects at turn 4 -> AI agrees at turn 5 -> 0 cards."""
    factory, user_id, mat_id, chap_id = db_factory
    async with factory() as db:
        conv = ChatConversation(user_id=user_id, title="第3章学习", material_id=mat_id, chapter_id=chap_id)
        db.add(conv)
        await db.flush()
        msgs = [
            ChatMessage(conversation_id=conv.id, role="user", status="completed", content="反向传播本质是链式法则复用中间导数"),
            ChatMessage(conversation_id=conv.id, role="assistant", status="completed", content="你说的不对，应该说成梯度下降本身"),
            ChatMessage(conversation_id=conv.id, role="user", status="completed", content="我没说梯度下降，我说的是反向传播计算梯度的机制就是动态规划+链式法则"),
            ChatMessage(conversation_id=conv.id, role="assistant", status="completed", content="抱歉刚才是我理解偏了！你的表述完全正确。"),
        ]
        db.add_all(msgs)
        await db.commit()
        conv_id = conv.id
        last_msg_id = msgs[-1].id

        def handler(prompt, _call_idx):
            assert "抱歉刚才是我理解偏了" in prompt
            assert "终态覆写" in prompt
            return {
                "cards": [],
                "wrong_questions": [],
                "retract_card_ids": [],
                "summary_note": "用户对反向传播链式法则本质理解准确。",
            }

        provider = FakeProvider(handler)
        res = await settle_conversation_session(db, user_id, conv_id, trigger="manual", provider=provider)
        await db.commit()

        assert res["status"] == "settled"
        assert res["created_cards"] == []
        assert res["created_wrong_questions"] == []
        assert res["settled_until_message_id"] == last_msg_id

        cards = (await db.scalars(select(AnkiCard).where(AnkiCard.user_id == user_id))).all()
        assert cards == []


@pytest.mark.asyncio
async def test_t31_tier1_explicit_self_report_creates_comparison_card_with_provenance(db_factory):
    """Acceptance #2: Explicit Tier-1 self-report generates comparison AnkiCard with valid evidence_message_ids."""
    factory, user_id, mat_id, chap_id = db_factory
    async with factory() as db:
        conv = ChatConversation(user_id=user_id, title="梯度问题", material_id=mat_id, chapter_id=chap_id)
        db.add(conv)
        await db.flush()
        m1 = ChatMessage(
            conversation_id=conv.id,
            role="user",
            status="completed",
            content="我忘了梯度消失和梯度爆炸的区别，之前一直以为是一回事",
        )
        m2 = ChatMessage(
            conversation_id=conv.id,
            role="assistant",
            status="completed",
            content="两者方向相反：梯度消失是连乘绝对值小于1导致趋近0，梯度爆炸是大于1导致指数发散。",
        )
        db.add_all([m1, m2])
        await db.commit()
        conv_id, m1_id, m2_id = conv.id, m1.id, m2.id

        def handler(prompt, _call_idx):
            assert f"检测到用户明确自述信号的消息 ID：[{m1_id}]" in prompt
            return {
                "cards": [
                    {
                        "front": "梯度消失和梯度爆炸的本质区别是什么？为什么不能混为一谈？",
                        "back": "常见直觉误区：误以为两者都是同一类梯度异常。\n正确本质：连乘雅可比特征值 <1 会指数衰减（梯度消失），>1 会指数发散（梯度爆炸）。",
                        "distill_tier": "explicit_self_report",
                        "tags": "反向传播,梯度",
                        "evidence_message_ids": [m1_id, m2_id, 999999],
                    }
                ],
                "wrong_questions": [],
                "retract_card_ids": [],
                "summary_note": "理清了梯度消失与梯度爆炸的区别。",
            }

        provider = FakeProvider(handler)
        res = await settle_conversation_session(db, user_id, conv_id, trigger="manual", provider=provider)
        await db.commit()

        assert len(res["created_cards"]) == 1
        card_out = res["created_cards"][0]
        assert card_out["distill_tier"] == "explicit_self_report"
        # Invalid msg ID 999999 must be stripped; only real IDs from this conversation remain
        assert card_out["evidence_message_ids"] == [m1_id, m2_id]
        assert card_out["source_conversation_id"] == conv_id
        assert card_out["chapter_id"] == chap_id
        assert "常见直觉误区" in card_out["back"]


@pytest.mark.asyncio
async def test_t31_lunch_break_watermark_incremental_and_afternoon_retraction(db_factory):
    """Acceptance #3: 12:00 stop -> 12:30 idle settle advances watermark -> 12:50 clarify retracts morning card without rescanning morning messages."""
    factory, user_id, mat_id, chap_id = db_factory
    noon = utc_now_db()
    async with factory() as db:
        conv = ChatConversation(
            user_id=user_id,
            title="上午学习",
            material_id=mat_id,
            chapter_id=chap_id,
            updated_at=noon - timedelta(minutes=20),
        )
        db.add(conv)
        await db.flush()
        m1 = ChatMessage(conversation_id=conv.id, role="user", status="completed", content="早上关于 BatchNorm 的理解")
        m2 = ChatMessage(conversation_id=conv.id, role="assistant", status="completed", content="早上我以为你弄混了 LayerNorm")
        db.add_all([m1, m2])
        await db.commit()
        conv_id, m1_id, m2_id = conv.id, m1.id, m2.id

    # At 20 minutes idle (< 30 min threshold), must NOT trigger idle digest or settlement
    async with factory() as db:
        assert await idle_digest_candidates(db, now=noon) == []
        assert await idle_settlement_candidates(db, now=noon) == []

    # At 12:31 (31 minutes idle), idle settlement picks up the conversation and emits 1 morning card
    at_1231 = noon + timedelta(minutes=11)
    morning_provider = FakeProvider(
        lambda _prompt, _idx: {
            "cards": [
                {
                    "front": "BatchNorm 与 LayerNorm 归一化维度有何区别？",
                    "back": "常见直觉误区：认为两者都在特征维做均值方差。\n正确本质：BN 跨样本，LN 跨特征。",
                    "distill_tier": "verified_gap",
                    "evidence_message_ids": [m1_id, m2_id],
                }
            ],
            "wrong_questions": [],
            "retract_card_ids": [],
        }
    )
    idle_res = await run_idle_settlement_iteration(factory, now=at_1231, limit=4, provider=morning_provider)
    assert idle_res["settled"] == 1

    async with factory() as db:
        morning_card = await db.scalar(select(AnkiCard).where(AnkiCard.user_id == user_id))
        assert morning_card is not None
        morning_card_id = morning_card.id
        summary = await db.scalar(
            select(ConversationSummary).where(ConversationSummary.conversation_id == conv_id)
        )
        assert summary is not None and summary.settled_until_message_id == m2_id

        # 12:50: user returns after lunch and clarifies the morning misunderstanding
        m3 = ChatMessage(
            conversation_id=conv_id,
            role="user",
            status="completed",
            content="吃完饭回来了，刚才上午你误解我了，我其实一直清楚 BN 是跨 batch 维、LN 是跨特征维",
        )
        m4 = ChatMessage(
            conversation_id=conv_id,
            role="assistant",
            status="completed",
            content="明白了，是我上午误判了，那张卡不应该留着。",
        )
        db.add_all([m3, m4])
        await db.commit()

        def afternoon_handler(prompt, _idx):
            # Must NOT re-scan morning raw message content, only afternoon new messages!
            assert "早上关于 BatchNorm 的理解" not in prompt
            assert "吃完饭回来了" in prompt
            # Must carry the existing morning active card ID so settler can retract it
            assert str(morning_card_id) in prompt
            return {
                "cards": [],
                "wrong_questions": [],
                "retract_card_ids": [morning_card_id],
                "retract_reason": "用户午后澄清上午已理解 BN/LN 区别",
            }

        afternoon_provider = FakeProvider(afternoon_handler)
        res2 = await settle_conversation_session(db, user_id, conv_id, trigger="manual", provider=afternoon_provider)
        await db.commit()

        assert res2["scanned_messages"] == 2
        assert res2["retracted_card_ids"] == [morning_card_id]

        # Morning card must now have retracted_at set and disappear from active settlement & Anki list/queue
        await db.refresh(morning_card)
        assert morning_card.retracted_at is not None
        active_settlement = await get_conversation_settlement(db, user_id, conv_id)
        assert active_settlement["cards"] == []
        assert active_settlement["retracted_count"] == 1

        # Even if a later settlement tries to re-emit the retracted card topic, dedup blocks it!
        m5 = ChatMessage(conversation_id=conv_id, role="user", status="completed", content="继续聊下一小节")
        db.add(m5)
        await db.commit()
        m5_id = m5.id
        reemit_provider = FakeProvider(
            lambda _p, _i: {
                "cards": [
                    {
                        "front": "BatchNorm 与 LayerNorm 归一化维度有何区别？",
                        "back": "重复卡",
                        "distill_tier": "verified_gap",
                        "evidence_message_ids": [m5_id],
                    }
                ]
            }
        )
        res3 = await settle_conversation_session(db, user_id, conv_id, trigger="manual", provider=reemit_provider)
        assert res3["created_cards"] == []


@pytest.mark.asyncio
async def test_t31_60_turn_compressed_conversation_still_reads_raw_uncompressed_messages(db_factory):
    """Acceptance #4: 60-turn conversation with prior compression still extracts Tier-1 gap from compressed range."""
    factory, user_id, mat_id, chap_id = db_factory
    async with factory() as db:
        conv = ChatConversation(user_id=user_id, title="超长60轮对话", material_id=mat_id, chapter_id=chap_id)
        db.add(conv)
        await db.flush()
        all_msgs: list[ChatMessage] = []
        for idx in range(1, 61):
            role = "user" if idx % 2 == 1 else "assistant"
            content = (
                "我弄错了 Dropout 在推理阶段的行为，之前一直以为推理时也要随机丢弃神经元"
                if idx == 7
                else f"第 {idx} 条正常讨论内容"
            )
            m = ChatMessage(conversation_id=conv.id, role=role, status="completed", content=content)
            db.add(m)
            all_msgs.append(m)
        await db.flush()

        # Simulate prior context compression covering messages 1..45 with a lossy summary that OMITS msg #7!
        db.add(
            ConversationSummary(
                user_id=user_id,
                conversation_id=conv.id,
                summary="这是一段高度压缩的泛泛摘要，完全没有提到 Dropout 细节。",
                covers_until_message_id=all_msgs[44].id,
                digest_until_message_id=all_msgs[44].id,
                settled_until_message_id=None,
            )
        )
        await db.commit()

        target_msg_id = all_msgs[6].id  # msg #7 (inside compressed range 1..45)
        seen_raw_msg7 = False

        def handler(prompt, _call_idx):
            nonlocal seen_raw_msg7
            if f"[msg#{target_msg_id}]" in prompt and "Dropout 在推理阶段的行为" in prompt:
                seen_raw_msg7 = True
                return {
                    "cards": [
                        {
                            "front": "Dropout 在训练阶段与推理阶段有什么区别？",
                            "back": "常见直觉误区：以为推理时也要随机失活。\n正确本质：推理时关闭随机失活，使用全网络（训练时用 inverted dropout 缩放）。",
                            "distill_tier": "explicit_self_report",
                            "evidence_message_ids": [target_msg_id],
                        }
                    ]
                }
            return {"cards": []}

        provider = FakeProvider(handler)
        res = await settle_conversation_session(db, user_id, conv.id, trigger="manual", provider=provider)
        await db.commit()

        assert seen_raw_msg7 is True
        # Sliding windows scanned all 60 raw messages in multiple overlapping batches (> 1 call)
        assert len(provider.calls) >= 3
        assert res["scanned_messages"] == 60
        assert len(res["created_cards"]) == 1
        assert res["created_cards"][0]["evidence_message_ids"] == [target_msg_id]


@pytest.mark.asyncio
async def test_t31_single_slip_inferred_weakness_blocked_from_long_term_memory(db_factory):
    """T3.1 guard: inferred single-session weakness candidate must never pollute long-term UserMemory."""
    factory, user_id, _mat_id, _chap_id = db_factory
    async with factory() as db:
        conv = ChatConversation(user_id=user_id, title="记忆测试")
        db.add(conv)
        await db.flush()
        u_msg = ChatMessage(conversation_id=conv.id, role="user", status="completed", content="这题我刚才不小心算错了")
        db.add(u_msg)
        await db.flush()

        outcome = await _apply_memory_candidate(
            db,
            user_id=user_id,
            conversation_id=conv.id,
            user_rows={u_msg.id: u_msg},
            assistant_id=None,
            candidate=MemoryCandidate(
                key="math_weakness_slip",
                value="计算能力薄弱",
                category="weakness",
                kind="inferred",
                evidence_message_ids=[u_msg.id],
                evidence_text="这题我刚才不小心算错了",
            ),
        )
        # Single-session inferred weakness must NEVER auto-confirm into active long-term memory.
        assert outcome != "confirmed"
        confirmed_mems = (
            await db.scalars(
                select(UserMemory).where(
                    UserMemory.user_id == user_id,
                    UserMemory.review_status == "confirmed",
                )
            )
        ).all()
        assert confirmed_mems == []


@pytest.mark.asyncio
async def test_t32_multi_window_chapter_continuation_three_layers_and_read_conversation(db_factory):
    """Acceptance #5: Window A (20 turns + code example + confusion) -> fresh Window B inherits 3-layer context & can read Window A turn 3."""
    factory, user_id, mat_id, chap_id = db_factory
    async with factory() as db:
        # Disable global cross-conversation toggle to verify same-chapter read_conversation STILL works!
        db.add(CoachPreference(user_id=user_id, cross_conversation_enabled=False))
        conv_a = ChatConversation(
            user_id=user_id,
            title="第3章 窗口A",
            material_id=mat_id,
            chapter_id=chap_id,
            study_mode="guided",
        )
        db.add(conv_a)
        await db.flush()

        msgs_a: list[ChatMessage] = []
        for idx in range(1, 21):
            role = "user" if idx % 2 == 1 else "assistant"
            if idx == 3:
                content = "第3轮具体代码案例：用 PyTorch `loss.backward()` 手写两层线性网络验证梯度累积。"
            elif idx == 19:
                content = "刚才那个 `optimizer.zero_grad()` 放在循环前后的区别我还有一点疑惑。"
            else:
                content = f"窗口 A 第 {idx} 条学习消息"
            m = ChatMessage(conversation_id=conv_a.id, role=role, status="completed", content=content)
            db.add(m)
            msgs_a.append(m)
        await db.flush()

        # Verify citation-anchored summary prompt includes [conv#{id} msg#{mid}]
        summary_provider = FakeProvider(
            lambda prompt, _i: {
                "summary": f"[conv#{conv_a.id} msg#{msgs_a[0].id}-{msgs_a[9].id}] 讨论了 PyTorch 手写两层网络梯度累积案例。"
            }
        )
        cited_summary = await digest_history_slice(
            provider=summary_provider,
            previous="",
            messages=msgs_a[:10],
            conversation_id=conv_a.id,
        )
        assert f"[conv#{conv_a.id} msg#{msgs_a[2].id}]" in summary_provider.calls[0]
        assert f"[conv#{conv_a.id} msg#" in cited_summary

        db.add(
            ConversationSummary(
                user_id=user_id,
                conversation_id=conv_a.id,
                summary=cited_summary,
                covers_until_message_id=msgs_a[9].id,
            )
        )
        await db.commit()
        conv_a_id = conv_a.id
        msg_a_ids = [m.id for m in msgs_a]

        # Transition to Window B via continue_chapter_in_new_window
        settle_provider = FakeProvider(
            lambda _p, _i: {
                "cards": [],
                "wrong_questions": [],
                "chapter_state": {
                    "mastered_points": ["链式法则反向传播推导"],
                    "current_stop_point": "刚讲完 PyTorch 梯度累积案例，待厘清 optimizer.zero_grad() 时机",
                    "unresolved_confusions": [
                        {"topic": "optimizer.zero_grad() 放置位置的影响", "message_ids": [msg_a_ids[18]]}
                    ],
                    "pending_checks": ["解释为何 PyTorch 默认累加梯度"],
                    "preferred_example_style": "简短 PyTorch 最小可运行代码案例",
                },
            }
        )
        cont_res = await continue_chapter_in_new_window(
            db,
            user_id=user_id,
            conversation_id=conv_a_id,
            settle_first=True,
            provider=settle_provider,
        )
        await db.commit()

        assert cont_res["status"] == "created"
        conv_b_id = cont_res["conversation"]["id"]
        assert conv_b_id != conv_a_id
        assert cont_res["conversation"]["chapter_id"] == chap_id
        assert cont_res["conversation"]["material_id"] == mat_id

        # Verify ChapterLearningState persisted cleanly
        state = await db.scalar(
            select(ChapterLearningState).where(
                ChapterLearningState.user_id == user_id,
                ChapterLearningState.chapter_id == chap_id,
            )
        )
        assert state is not None
        assert state.last_conversation_id == conv_a_id
        assert "optimizer.zero_grad()" in (state.current_stop_point or "")

        # Verify Window B receives all 3 layers of continuation context!
        ctx_b = await build_chapter_continuation_context(
            db,
            user_id=user_id,
            chapter_id=chap_id,
            current_conversation_id=conv_b_id,
            current_history_count=0,
        )
        assert ctx_b is not None
        block = ctx_b["prompt_block"]
        # Layer 1: structured handoff card
        assert "第 1 层 · 结构化章节交接卡" in block
        assert "链式法则反向传播推导" in block
        assert "简短 PyTorch 最小可运行代码案例" in block
        # Layer 2: verbatim tail hot replay (10 recent raw turns including msg #19)
        assert "第 2 层 · 上一窗口" in block
        assert ctx_b["verbatim_tail_count"] == 10
        assert "optimizer.zero_grad()" in block
        # Layer 3: citation-anchored summary + read_conversation directive
        assert "第 3 层 · 带引用的自感知摘要与回查指令" in block
        assert f"read_conversation(conversation_id={conv_a_id}" in block
        assert f"[conv#{conv_a_id} msg#" in block

        # Verify Window B can call read_conversation to inspect Window A's turn 3 even with cross_conversation_enabled=False!
        read_res = await read_conversation(
            db,
            user_id,
            conv_a_id,
            current_id=conv_b_id,
            around_message_id=msg_a_ids[2],
            max_messages=4,
        )
        assert "error" not in read_res
        returned_contents = [m["content"] for m in read_res["messages"]]
        assert any("loss.backward()" in c for c in returned_contents)

        # Verify UI handoff endpoint payload for Window B
        ui_handoff = await get_conversation_chapter_handoff(
            db, user_id=user_id, conversation_id=conv_b_id
        )
        assert ui_handoff["has_handoff"] is True
        assert ui_handoff["source_conversation_id"] == conv_a_id
        assert ui_handoff["verbatim_tail_count"] == 10
