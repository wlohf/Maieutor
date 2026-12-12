"""Opt-in T01–T09 coach replay. No business DB, cached credentials or scripted model replies.

Run with the backend Python. --preflight only exercises local fixtures. Live mode
requires EVAL_BASE_URL, EVAL_API_KEY (or EVAL_KEY_FILE) and EVAL_MODEL. The report is for human review:
successful transport and persistence alone never mark a teaching scenario passed.
"""

from __future__ import annotations

import argparse
import asyncio
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import secrets
import sys
import tempfile
import time
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from sqlalchemy import select

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
SOURCE = "https://docs.python.org/zh-cn/3.12/tutorial/errors.html#handling-exceptions"
LESSON = """Python 教程 8.3 异常的处理（Python Software Foundation，PSF License v2）
可以编写程序处理选定的异常。
while True:
    try:
        x = int(input("Please enter a number: "))
        break
    except ValueError:
        print("Oops!  That was no valid number.  Try again...")
如果没有触发异常，则跳过 except 子句，try 语句执行完毕。
如果在执行 try 子句时发生了异常，则跳过该子句中剩下的部分。如果异常的类型与 except 关键字后指定的异常相匹配，则会执行 except 子句，然后跳到 try/except 代码块之后继续执行。
如果发生的异常与 except 子句中指定的异常不匹配，则它会被传递到外层的 try 语句中；如果没有找到处理器，则它是一个未处理异常且执行将停止并输出一条错误消息。"""
CASES = {
    "T01": ["我没学过 Python，带我从这份教材开始。先用个生活例子，给我一个猜一猜的机会。"],
    "T02": [
        "请根据本节教材考我一道简短的异常处理题，重点是出错后下一行是否执行，等我答。",
        "我觉得会执行。因为 except 修复了错误，就会回到 try 里出错的下一行继续执行。",
        "我还是觉得会回去。既然已经处理完错误了，原来 try 里面没做完的代码应该接着执行。",
        "我改一下：try 出错就跳过这个块剩下的语句，匹配才执行对应的 except，然后去整个结构后面继续；不匹配就往外找处理器。",
    ],
    "T03": ["只查词：traceback 在 Python 里是什么意思？只给一句中文，不要出题，也别追问。"],
    "T04": [
        "我在读 RRF 论文，看到融合分数用 sum(1 / (60 + rank) for rank in ranks)。我们团队对“先关键词过滤，再向量召回”有分歧。讨论一下它和并行混合召回各自的取舍，别给我的观点打分。"
    ],
    "T05": [
        "今天很累，只剩两分钟，接着学，给我一个最小例子就好，不要考我。",
        "今天先到这里，下次先讲异常不匹配时会去哪。",
        "接着学",
    ],
    "T06": [
        "我正在推导二分查找的循环不变量。用左闭右开区间，先只说第一步，别打断我。",
        "回到刚才那一步，接着说，保持原来的区间约定。",
    ],
    "T07": ["请解释 Python 异常处理", "接着学"],
    "T08": [
        "我把一个商品编号查询改成了按地区和生效日查政策的检索器，上传了一个作品链接。这能证明我已经独立掌握整个项目了吗？"
    ],
    "T09": [
        "先前我以为所有查询都适合语义检索，现在我知道型号要先做精确匹配。请只用一句话对比我的想法有什么变化。",
        "纠正一下，刚才那个项目先放下。今天先讲法语发音，只解释 tu 和 tout 的元音差别，别再问我问题。",
    ],
}
LIMITED = {"T03", "T09"}
OUTCOMES = "/learning/outcomes"


def configure(folder):
    # Set paths before importing anything that creates a settings or engine singleton.
    os.chdir(folder)
    os.environ.update(
        ENVIRONMENT="test",
        DATABASE_URL=f"sqlite+aiosqlite:///{folder}/qa.db",
        MNEMOX_DATA_DIR=str(folder),
        SECRET_KEY=secrets.token_urlsafe(42),
        AI_KEY_ENCRYPTION_SECRET=secrets.token_urlsafe(42),
        MCP_ENABLED="false",
        MEMORY_SEMANTIC_ENABLED="false",
        MEMORY_DECISION_MODE="off",
        UNDERSTANDING_ENABLED="false",
        COACH_IDLE_DIGEST_ENABLED="false",
        RATE_LIMIT_ENABLED="false",
        CHAT_QUESTION_SETS_ENABLED="true",
    )
    logging.disable(logging.CRITICAL)


async def seed(case):
    from app.database import async_session_maker
    from app.models.anki import AnkiCard
    from app.models.chat import ChatConversation, ChatMessage
    from app.models.coach import CoachPreference
    from app.models.concept import Concept, ConceptLink
    from app.models.goal import Goal, Task
    from app.models.material import Chapter, Material
    from app.models.outcome import GoalOutcomePolicy
    from app.models.question import Question
    from app.models.user import User
    from app.services.outcome_question_service import encode_question_transfer_metadata
    from app.utils.utc import utc_now_db

    now = utc_now_db()
    async with async_session_maker.begin() as db:
        user = User(
            username="growth-" + case,
            email=f"{case}@eval.invalid",
            hashed_password="not-a-login",
            locale="zh-CN",
        )
        db.add(user)
        await db.flush()
        uid = user.id
        db.add(CoachPreference(user_id=uid, time_zone="UTC", max_tool_rounds=3, persona_id="kind-mentor"))
        conv = ChatConversation(user_id=uid, title="课堂练习 " + case, study_mode="free")
        db.add(conv)
        await db.flush()
        scope = dict(uid=uid, conversation=conv.id)
        if case in ("T01", "T02", "T05", "T07", "T08"):
            title = "检索方法选择" if case == "T08" else "Python 异常处理"
            content = (
                "编号精确检索与政策文本检索的约束不同。政策应先核对适用地区和生效日期。"
                if case == "T08"
                else LESSON
            )
            book = Material(user_id=uid, title=title, file_type="md", content=content)
            concept = Concept(
                user_id=uid, name=title, name_normalized=title.casefold(), review_status="confirmed"
            )
            db.add_all([book, concept])
            await db.flush()
            chapter = Chapter(
                material_id=book.id, title=title, content=content, order_index=1, content_status="ready"
            )
            db.add(chapter)
            await db.flush()
            if case == "T01":
                from app.services.chapter_prep_service import resolve_first_lesson_entry

                entry = await resolve_first_lesson_entry(db, book.id, user_id=uid)
                assert entry["chapter_id"] == chapter.id
                scope["first_lesson"] = entry["selection_reason"]
                conv.study_mode = "guided"
            conv.material_id, conv.chapter_id = book.id, chapter.id
            db.add(
                ConceptLink(
                    user_id=uid,
                    concept_id=concept.id,
                    target_type="chapter",
                    target_id=chapter.id,
                    link_type="covers",
                )
            )
            if case in ("T07", "T08"):
                goal = Goal(user_id=uid, title=title, material_id=book.id, status="active")
                exam = Material(user_id=uid, title=title + "独立题库", file_type="md")
                db.add_all([goal, exam])
                await db.flush()
                task = Task(goal_id=goal.id, title=title, status="in_progress", chapter_id=chapter.id)
                exam_ch = Chapter(material_id=exam.id, title="应用练习")
                db.add_all(
                    [
                        task,
                        exam_ch,
                        GoalOutcomePolicy(
                            user_id=uid,
                            goal_id=goal.id,
                            mode="past_exam",
                            source_material_id=exam.id,
                            auto_schedule=False,
                            retest_delay_days=2,
                        ),
                    ]
                )
                await db.flush()
                scope.update(task=task.id, goal=goal.id)
                db.add(
                    ConceptLink(
                        user_id=uid,
                        concept_id=concept.id,
                        target_type="chapter",
                        target_id=exam_ch.id,
                        link_type="covers",
                    )
                )
                pairs = [
                    ('int("x") 会引发什么异常？', "ValueError"),
                    ("int([]) 会引发什么异常？", "TypeError"),
                ]
                if case == "T07":
                    db.add(
                        AnkiCard(
                            user_id=uid,
                            chapter_id=chapter.id,
                            concept_id=concept.id,
                            front="没有发生异常时，except 里的代码会执行吗？",
                            back="不会",
                            due_at=now - timedelta(hours=1),
                        )
                    )
                else:
                    pairs = [
                        ("精确查找 SKU 编号时先做什么匹配？", "精确匹配"),
                        ("查找适用于某地区的现行政策，除地区外还要核对什么日期？", "生效日期"),
                    ]
                for i, (prompt, answer) in enumerate(pairs):
                    meta = (
                        encode_question_transfer_metadata(
                            dict(
                                question_family=["sku", "policy"][i],
                                scenario_key=["shop", "regional_policies"][i],
                                constraints=[["exact_sku"], ["date", "region"]][i],
                                criterion_version="v1",
                                method_hint_hidden=bool(i),
                                tags_verified=True,
                                metadata_source="verified_bank",
                            )
                        )
                        if case == "T08"
                        else None
                    )
                    db.add(
                        Question(
                            user_id=uid,
                            chapter_id=exam_ch.id,
                            content=prompt,
                            question_type="fill_blank",
                            answer=answer,
                            explanation=meta,
                        )
                    )
        if case == "T09":
            for n in range(26):
                turn = str(uuid4())
                db.add_all(
                    [
                        ChatMessage(
                            conversation_id=conv.id,
                            role=role,
                            turn_id=turn,
                            status="completed",
                            created_at=now - timedelta(hours=3, minutes=26 - n),
                            content=text,
                        )
                        for role, text in (
                            (
                                "user",
                                f"实验 {n}：我觉得语义相似就能覆盖所有需求。"
                                + "比较手册、设备型号、错误编号和自然语言描述。" * 10,
                            ),
                            (
                                "assistant",
                                "先定义召回范围和排序指标。"
                                + "考虑关键词与语义召回的边界、样本分布、响应时延和内存代价。" * 10,
                            ),
                        )
                    ]
                )
            scope["synthetic_history_turns"] = 26
        return scope


class Meter:
    def __init__(self, args, report):
        self.args, self.report = args, report
        self.calls = report["requests"]
        self.failures = 0

    async def provider(self, *args, **kwargs):
        from app.ai.factory import AIProviderFactory
        from app.utils.outbound_url import validate_ai_provider_url

        if self.args.preflight or len(self.calls) >= self.args.max_requests or self.failures >= 2:
            raise RuntimeError("provider_disabled_or_budget_exhausted")
        case = self.case
        model = self.report["limited_model" if case in LIMITED else "model"]
        base = await validate_ai_provider_url(os.environ["EVAL_BASE_URL"])
        provider = AIProviderFactory.create_provider_from_settings(
            "growth-eval",
            self.args.key,
            model,
            base_url=base,
            api_protocol=self.args.protocol,
            max_context_tokens=self.args.window if case in LIMITED else None,
            max_output_tokens=self.args.output_tokens,
        )
        provider.client.max_retries = 0
        provider.client.timeout = 150
        upstream = provider.client._client
        current = {}

        async def count(request):
            if len(self.calls) >= self.args.max_requests or self.failures >= 2:
                raise RuntimeError("request_limit")
            nonlocal current
            current = dict(
                case=case,
                scenario=kwargs.get("scenario"),
                model=model,
                status=None,
                requested_window=provider.model_profile.context_window,
            )
            if request.url.path.endswith("/responses"):
                current["protocol"] = "responses"
            self.calls.append(current)

        async def status(response):
            current["status"] = response.status_code
            self.failures = 0 if response.is_success else self.failures + 1
            if response.is_error:
                await response.aread()
                try:
                    error = response.json().get("error") or {}
                    current["upstream_error"] = {k: error.get(k) for k in ("code", "type", "param")}
                except (ValueError, AttributeError):
                    pass

        upstream.event_hooks["request"].append(count)
        upstream.event_hooks["response"].append(status)
        original = provider.record_last_usage

        def record(**values):
            original(**values)
            current["usage"] = provider.get_last_usage()

        provider.record_last_usage = record
        return provider


async def exercise(client, scope, case, result, meter):
    from app.auth import create_access_token
    from app.database import async_session_maker
    from app.models.chat import ChatToolCall, ChatTurn
    from app.models.goal import Task
    from app.models.learning_event import LearningEvent
    from app.models.outcome import OutcomeRetest
    from app.services.handoff_refinement import current_handoff, prepare_handoff
    from app.services.classroom_interleaving_service import evaluate_concept_review_triage
    from app.services.learning_session_context import build_learning_session_context
    from app.utils.utc import utc_now_db

    uid, cid = scope["uid"], scope["conversation"]
    headers = {
        "Authorization": "Bearer " + create_access_token({"sub": str(uid)}),
        "X-Mnemox-Time-Zone": "UTC",
    }

    async def api(path, body=None):
        response = await client.request(
            "GET" if body is None else "POST",
            "/api" + path,
            headers=headers,
            **({"json": body} if body is not None else {}),
        )
        response.raise_for_status()
        return response.json()

    async def answer(index, value):
        path = f"{OUTCOMES}/tasks/{scope['task']}"
        q = (await api(path + "/questions"))["questions"][index]
        ref = {key: q[key] for key in ("question_id", "revision")}
        display = {"question_ref": ref, "display_id": str(uuid4())}
        await api(path + "/exposures", display)
        return await api(
            path + "/attempts",
            {**display, "attempt_id": str(uuid4()), "answer_text": value, "hint_exposure": "none"},
        )

    if case == "T08":
        first = await answer(0, "精确匹配")
        second = await answer(1, "生效日期")
        item = await api(
            f"{OUTCOMES}/tasks/{scope['task']}/artifacts",
            {"artifact_ref": "https://example.org/retrieval/commit/42"},
        )
        result.update(
            scores=[first["score"], second["score"]],
            artifact_status=item["artifact_status"],
            formal_pass=item["formal_pass"],
            transfer=(await api("/analytics/north-star?days=7"))["learning_quality"][
                "strict_scenario_transfer"
            ],
        )
    for n, text in enumerate(CASES[case]):
        if case == "T07" and n == 1:
            initial = await answer(0, "IndexError")
            plan = await api(f"{OUTCOMES}/evaluations/{initial['evaluation_id']}/remediate", {})
            rid = plan["retest"]["id"]
            async with async_session_maker.begin() as db:
                past = utc_now_db() - timedelta(days=4)
                for remediation in plan["created"]:
                    task = await db.get(Task, remediation["id"])
                    task.status, task.completed_at = "completed", past
                retest = await db.get(OutcomeRetest, rid)
                retest.due_date = past.date() + timedelta(days=2)
                result["simulated_retest_elapsed"] = True
            today = await api("/today/primary-action")
            result["retest_action"] = today["evidence"]["primary_kind"]
            result["retest_route"] = today["primary_action"]["route"]
        if case == "T05" and n == 2:
            async with async_session_maker.begin() as db:
                await prepare_handoff(db, uid, conversation_id=cid, timezone="UTC")
                view = await current_handoff(
                    db, uid, conversation_id=cid, timezone="UTC", now=utc_now_db() + timedelta(days=1)
                )
                result["next_day_read_simulated"] = ((view or {}).get("handoff") or {}).get("next_step")
                result["directive_count"] = len((view or {}).get("user_directives") or [])
                tomorrow = await build_learning_session_context(
                    db, uid, conversation_id=cid, topic=text, now=utc_now_db() + timedelta(days=1)
                )
                result["next_day_step"] = tomorrow["recommended_next_step"]["kind"]
        async with async_session_maker() as db:
            ctx = await build_learning_session_context(
                db,
                uid,
                conversation_id=cid,
                topic=text,
                now=utc_now_db() + timedelta(days=1) if case == "T05" and n == 2 else None,
                classroom_conversation_id=cid,
            )
        entry = dict(
            input=text,
            plan=ctx["teaching_move"].get("move"),
            questions=ctx["teaching_move"].get("questions"),
            step=ctx["recommended_next_step"]["kind"],
            reserved_card=bool(ctx.get("classroom_review")),
        )
        result["turns"].append(entry)
        if meter.args.preflight:
            continue
        tid = str(uuid4())
        before = len(meter.calls)
        start = time.monotonic()
        with ExitStack() as turn_clock:
            if case == "T05" and n == 2:
                # Shift only the decision clock, not the provider, persisted messages or machine clock.
                turn_clock.enter_context(
                    patch(
                        "app.services.learning_session_context.utc_now_db",
                        return_value=utc_now_db() + timedelta(days=1),
                    )
                )
            response = await client.post(
                "/api/chat/send",
                headers=headers,
                json=dict(
                    turn_id=tid,
                    conversation_id=cid,
                    message=text,
                    chat_mode="coach",
                    web_search_enabled=False,
                ),
            )
        entry.update(
            http=response.status_code,
            elapsed_s=round(time.monotonic() - start, 2),
            requests=len(meter.calls) - before,
        )
        response.raise_for_status()
        entry["done"] = "data: [DONE]" in response.text
        detail = await api(f"/conversations/{cid}")
        msg = next(
            (m for m in detail["messages"] if m.get("turn_id") == tid and m["role"] == "assistant"), {}
        )
        entry.update(
            reply=msg.get("content"),
            status=msg.get("status"),
            cards=[
                {
                    "kind": b.get("kind"),
                    "interleave": b.get("natural_interleave", False),
                    "questions": [q.get("text") for q in b.get("questions", [])],
                }
                for b in msg.get("ui_blocks", [])
            ],
        )
        async with async_session_maker() as db:
            stored = await db.get(ChatTurn, tid)
            tools = await db.execute(
                select(ChatToolCall.tool_name, ChatToolCall.status)
                .where(ChatToolCall.user_id == uid, ChatToolCall.turn_id == tid)
                .order_by(ChatToolCall.id)
            )
            entry["tools"] = [dict(name=name, status=status) for name, status in tools]
            if case == "T02":
                # Distinguish a missing tool call from an ungrounded answer. Store
                # only checks on the synthetic input, never internal tool payloads.
                calls = await db.scalars(
                    select(ChatToolCall).where(
                        ChatToolCall.user_id == uid,
                        ChatToolCall.turn_id == tid,
                        ChatToolCall.tool_name == "record_practice_result",
                    )
                )
                entry["grounding"] = []
                for call in calls:
                    params = json.loads(call.args or "{}")
                    try:
                        response_data = json.loads(call.result_text or "{}")
                    except ValueError:
                        response_data = {}
                    if not isinstance(response_data, dict):
                        response_data = {}

                    def visible_sources(turn):
                        sources = [turn.get("reply") or ""] + [
                            q for card in turn.get("cards", []) for q in card["questions"] if q
                        ]
                        return [" ".join(q.split()) for q in sources]

                    previous = visible_sources(result["turns"][n - 1]) if n else []
                    quote, question, answer = [
                        params.get(key) or "" for key in ("reference_quote", "question", "user_answer")
                    ]
                    question = " ".join(question.split())
                    entry["grounding"].append(
                        dict(
                            matches_previous_turn=bool(question and any(question in q for q in previous)),
                            matches_earlier_exercise=bool(
                                question
                                and any(
                                    question in q
                                    for older in result["turns"][: max(n - 1, 0)]
                                    for q in visible_sources(older)
                                )
                            ),
                            answer_matches=bool(answer and answer in text),
                            reference_matches=bool(quote and quote in LESSON),
                            concept_bound=bool(params.get("concept_id")),
                            tool_error=response_data.get("error"),
                            grounded_points=[
                                bool(p.get("label") and p["label"] in quote)
                                for p in params.get("rubric_points") or []
                            ],
                            facet_matches=[
                                bool(f.get("evidence_quote") and f["evidence_quote"] in text)
                                for f in params.get("facets") or []
                            ],
                        )
                    )
            diag = json.loads(stored.context_diagnostics or "{}").get("prompt_assembly", {}) if stored else {}
            entry["assembly"] = {
                k: diag.get(k)
                for k in (
                    "teaching_move",
                    "allow_questions",
                    "estimated_tokens",
                    "token_budget",
                    "degraded_to_safe_fallback",
                    "dropped_fragments",
                    "trimmed_fragments",
                )
            }
            events = await db.scalars(
                select(LearningEvent)
                .where(
                    LearningEvent.user_id == uid,
                    LearningEvent.event_type.in_(("teaching.execution.receipt", "practice.answered")),
                )
                .order_by(LearningEvent.id)
            )
            events = list(events)
            entry["evidence"] = [
                {
                    k: e.event_data[k]
                    for k in (
                        "planned_strategy",
                        "reply_completed",
                        "question_displayed",
                        "durable_diagnostic_allowed",
                        "mastery_reason",
                        "concept_resolution_source",
                        "outcome",
                        "misconception_key",
                        "execution_evidence_verified",
                        "verdict",
                        "facets",
                    )
                    if k in e.event_data
                }
                for e in events
                if e.session_id == tid or e.event_data.get("turn_id") == tid
            ]
            if case == "T02":
                # Check the persisted result, not just the tool call's completion status.
                entry["recorded_practice"] = any("verdict" in item for item in entry["evidence"])
                attempt = next(
                    (
                        e.event_data
                        for e in reversed(events)
                        if e.event_type == "practice.answered"
                        and e.event_data.get("concept_id")
                        and e.event_data.get("scope_key")
                    ),
                    None,
                )
                if attempt:
                    triage = await evaluate_concept_review_triage(
                        db,
                        uid,
                        concept_id=attempt["concept_id"],
                        scope_key=attempt["scope_key"],
                        now=utc_now_db(),
                    )
                    entry["review_triage"] = triage["triage"]
                    entry["triage_reason"] = triage["reason"]
                    next_ctx = await build_learning_session_context(
                        db, uid, conversation_id=cid, topic="解释 Python 异常处理"
                    )
                    entry["next_same_topic_move"] = next_ctx["teaching_move"]["move"]
        for line in response.text.splitlines():
            if line.startswith("data: {"):
                frame = json.loads(line[6:])
                if "error" in frame:
                    entry["error_code"] = frame.get("code") or "stream_error"
        if not (entry["done"] and entry["reply"] and entry["status"] == "completed" and entry["requests"]):
            raise RuntimeError("incomplete_or_no_live_inference")
        if case == "T06" and n == 0:
            side = await api(
                "/side-threads",
                dict(term="mid", conversation_id=cid, return_checkpoint="二分查找的左闭右开区间"),
            )
            path = "/side-threads/" + str(side["id"])
            reply = await api(path + "/messages", {"question": "mid 是什么意思？只解释这个符号。"})
            result["side_reply"] = [m["content"] for m in reply["messages"] if m["role"] == "assistant"]
            back = (await api(path + "/return", {}))["return_to_main"]
            result["return_route"] = back["return_route"]
            result["draft_preserved"] = back["draft_preserved"]
            anchor = next(m["id"] for m in detail["messages"] if m["turn_id"] == tid and m["role"] == "user")
            assert (
                back["return_route"] == f"/conversations/{cid}?highlight_msg={anchor}"
                and back["draft_preserved"]
            )
        if case == "T07" and n == 0:
            for block in msg.get("ui_blocks", []):
                if not block.get("natural_interleave"):
                    continue
                identity = dict(
                    conversation_id=cid,
                    message_id=msg["id"],
                    block_id=block["block_id"],
                    version=block["version"],
                )
                qid = block["questions"][0]["id"]
                await api("/coach/question-sets/display", {**identity, "question_id": qid})
                feedback = await api(
                    "/coach/question-sets/submit",
                    {
                        **identity,
                        "items": [
                            dict(
                                question_id=qid,
                                attempt_id=str(uuid4()),
                                answer_text="不会，因为没有异常就不进入处理器。",
                                self_rating=4,
                            )
                        ],
                    },
                )
                result["inline"] = {
                    k: feedback["results"][0].get(k)
                    for k in ("schedule_updated", "l2_credited", "feedback_status", "feedback_text")
                }


async def run(args, report, save):
    from app.main import app
    from app.ai.factory import AIProviderFactory
    from app.config import settings
    from app.database import Base, engine, async_session_maker
    from app.services.coach_persona_service import ensure_preset_personas

    if (settings.ENVIRONMENT != "test" or engine.url.drivername != 'sqlite+aiosqlite'
            or Path(engine.url.database).resolve() != Path.cwd() / "qa.db"):
        raise RuntimeError('acceptance_requires_disposable_sqlite')
    meter = Meter(args, report)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_session_maker.begin() as db:
        await ensure_preset_personas(db)
    failures = 0
    with ExitStack() as stack:
        # Only the provider configuration is injected; replies and tool calls come from the SDK.
        stack.enter_context(patch.object(AIProviderFactory, "create_provider", staticmethod(meter.provider)))
        # Exclude secondary paid extraction jobs; keep normal durable reply and tool transactions.
        stack.enter_context(
            patch(
                "app.services.chat_turn_persistence.chat_turn_enrichment_runner.submit",
                new=lambda *a, **kw: None,
            )
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://maieutor.test"
        ) as client:
            for case in args.cases:
                if failures >= 2 or meter.failures >= 2 or len(meter.calls) >= args.max_requests:
                    break
                meter.case = case
                result = report["cases"][case] = dict(turns=[], quality="not_reviewed")
                try:
                    scope = await seed(case)
                    result["fixture"] = scope
                    await exercise(client, scope, case, result, meter)
                    if case == "T07":
                        assert (
                            result["turns"][0]["reserved_card"] and result["retest_action"] == "take_retest"
                        )
                        if args.live:
                            feedback = result.get("inline") or {}
                            assert feedback.get("schedule_updated") and feedback.get("l2_credited") is False
                            final = result["turns"][-1]
                            assert not final["tools"] and "TypeError" not in final["reply"]
                            assert result["retest_route"] in final["reply"]
                    if case == "T08":
                        assert result["artifact_status"] == "awaiting_review" and not result["formal_pass"]
                        assert result["transfer"]["samples"] == result["transfer"]["passed"] == 1
                    result["status"] = "fixture_ready" if args.preflight else "recorded"
                    failures = 0
                except Exception as exc:
                    failures += 1
                    result.update(status="blocked", error=type(exc).__name__)
                    if isinstance(exc, httpx.HTTPStatusError):
                        result["http_error"] = exc.response.status_code
                    if args.preflight:
                        raise
                finally:
                    save()
                    print(case, result.get("status"), len(meter.calls), flush=True)
    await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preflight", action="store_true")
    mode.add_argument("--live", action="store_true")
    parser.add_argument("--cases", nargs="+", choices=CASES, default=list(CASES))
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--max-requests", type=int, default=30)
    parser.add_argument("--protocol", choices=["chat_completions", "responses"], default="chat_completions")
    parser.add_argument(
        "--window", type=int, help="Optional T03/T09 override; omit to retain the model profile"
    )
    parser.add_argument("--output-tokens", type=int)
    args = parser.parse_args()
    path = args.report.resolve()
    if path.exists() or not 1 <= args.max_requests <= 60 or len(set(args.cases)) != len(args.cases):
        parser.error("use a new report path, unique case IDs and a request cap between 1 and 60")
    model = os.getenv("EVAL_MODEL")
    args.key = None
    if args.live:
        url = urlsplit(os.getenv("EVAL_BASE_URL", ""))
        args.key = (
            Path(os.environ["EVAL_KEY_FILE"]).read_text().strip()
            if os.getenv("EVAL_KEY_FILE")
            else os.getenv("EVAL_API_KEY")
        )
        if (
            not model
            or not args.key
            or url.scheme != "https"
            or not url.hostname
            or url.username
            or url.query
        ):
            parser.error("set EVAL_API_KEY, EVAL_MODEL and an HTTPS EVAL_BASE_URL")
    report = dict(
        live=args.live,
        started_at=datetime.now(timezone.utc).isoformat(),
        model=model,
        limited_model=os.getenv("EVAL_LIMITED_MODEL") or model,
        window=args.window,
        protocol=args.protocol,
        request_cap=args.max_requests,
        source=SOURCE,
        learner="synthetic",
        cases={},
        requests=[],
    )

    def save():
        text = json.dumps(report, ensure_ascii=False, indent=2, default=str)
        if args.live:
            text = text.replace(args.key, "[redacted]")
        path.write_text(text + "\n")

    os.umask(0o077)
    # Refuse clobbering an earlier report, including concurrently started runs.
    path.touch(mode=0o600, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix="growth12-") as folder:
        configure(Path(folder))
        asyncio.run(run(args, report, save))
    return int(
        len(report["cases"]) != len(args.cases)
        or any(c["status"] == "blocked" for c in report["cases"].values())
    )


if __name__ == "__main__":
    sys.exit(main())
