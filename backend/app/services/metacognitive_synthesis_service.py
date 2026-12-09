"""Evidence-only metacognitive radar and GROW coaching continuation.

All detectors are deterministic and fail closed when provenance is insufficient.
Discovery, interruption delivery and user-initiated discussion are separate.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import uuid
from collections import defaultdict
from datetime import timedelta
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import func, or_, select

from app.models.anki import AnkiCard
from app.models.chat import ChatConversation, ChatMessage
from app.models.coach import CoachMetacognitiveInsight, CoachNudge, CoachPreference
from app.models.goal import Goal, Task
from app.models.material import Chapter, ChapterLearningState, Material
from app.models.memory import ConversationSummary
from app.models.note import Note
from app.models.outcome import OutcomeRetest
from app.models.pomodoro import Pomodoro
from app.models.progress import OutputEvaluation
from app.models.question import Question, ReviewSchedule, WrongQuestion
from app.services.coach_preference_service import get_or_create_coach_preferences
from app.services.coach_time_service import local_day_utc_bounds, normalize_coach_time_zone, quiet_hours_end_utc
from app.services.cross_domain_transfer_service import find_cross_domain_transfer_bridges, public_bridge
from app.utils.mutation_lock import lock_user_mutation
from app.utils.prompt_safety import wrap_untrusted_context
from app.utils.utc import to_db_utc, to_utc, to_utc_iso, utc_now_db

logger = logging.getLogger(__name__)
NO_BLINDSPOT_MESSAGE = "近期没有足够的新证据支持明显盲区判断，可以继续当前学习与复测节奏。"
GROW_COACH_GUIDANCE = """【GROW 觉察教练会话】
本会话由用户主动选择讨论一条有来源的学习观察。保持温和、客观、不贴心理标签。
一次只问一个开放式问题，依据学员回答推进，不机械地一次列出四阶段问题。
Goal：先澄清学员希望达到的具体状态。
Reality：温和核对真实卡点，区分已核验证据与猜测，允许学员更正观察。
Options：让学员自己提出 1–2 个可以尝试的微调策略，不代替学员下结论。
Will：与学员确认一个最小可行行动及可检查的时机。
只有学员明确选定自己的策略后，主动询问是否将它保存为 habit/preference 长期记忆；
得到同意才调用现有记忆工具。不得将教练推测写成学员事实，不覆盖锁定记忆。
跨学科类比同时说明共同机制与差异边界，不能声称两个概念完全相同。
"""


def insight_data(row: CoachMetacognitiveInsight) -> dict:
    return {
        **{key: getattr(row, key) for key in (
            "id", "pattern_type", "pattern_label", "severity", "title", "observation",
            "reflection_question", "quick_replies", "evidence_refs", "transfer_bridge",
            "delivery_mode", "status", "conversation_id",
        )},
        "created_at": to_utc_iso(row.created_at), "expires_at": to_utc_iso(row.expires_at) if row.expires_at else None,
    }


def _safe_zone(raw_tz: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(normalize_coach_time_zone(raw_tz))
    except Exception:
        return ZoneInfo("UTC")


def _ref(kind, row, label, route):
    return {"type": kind, "id": str(row.id), "label": label, "route": route}


def _evidence_text(value) -> str:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return value
    return json.dumps(value, ensure_ascii=False) if value is not None else ""


def _candidate(kind, label, observation, question, replies, refs, *, high=False,
               key="", score=50, bridge=None):
    return {
        "pattern_type": kind, "pattern_label": label, "title": label,
        "observation": observation, "reflection_question": question,
        "quick_replies": replies, "evidence_refs": refs, "transfer_bridge": bridge,
        "severity": "high" if high else "gentle", "_score": score,
        "fingerprint": hashlib.sha256(f"{kind}:{key}".encode()).hexdigest(),
    }


async def _collect(db, user_id, now):
    since = now - timedelta(days=14)

    async def recent(model, column):
        return list((await db.scalars(select(model).where(
            model.user_id == user_id, column >= since, column <= now,
        ))).all())

    data = {
        "notes": await recent(Note, Note.created_at),
        "materials": await recent(Material, Material.created_at),
        "evaluations": await recent(OutputEvaluation, OutputEvaluation.created_at),
        "reviews": await recent(ReviewSchedule, func.coalesce(ReviewSchedule.completed_at, ReviewSchedule.created_at)),
        "cards": await recent(AnkiCard, AnkiCard.last_review_at),
        "pomodoros": await recent(Pomodoro, func.coalesce(Pomodoro.started_at, Pomodoro.created_at)),
    }
    data["notes"] = [n for n in data["notes"] if (n.content or "").strip()]
    data["cards"] = [c for c in data["cards"] if c.retracted_at is None]
    data["reviews"] = [r for r in data["reviews"] if not r.is_archived]
    data["pomodoros"] = [p for p in data["pomodoros"] if p.record_origin not in {"demo", "simulation"}]
    data["messages"] = list((await db.scalars(select(ChatMessage).join(
        ChatConversation, ChatMessage.conversation_id == ChatConversation.id,
    ).where(ChatConversation.user_id == user_id, ChatMessage.role == "user",
            ChatMessage.status == "completed", ChatMessage.created_at >= since,
            ChatMessage.created_at <= now))).all())
    data["summaries"] = list((await db.scalars(select(ConversationSummary).join(
        ChatConversation, ConversationSummary.conversation_id == ChatConversation.id,
    ).where(ConversationSummary.user_id == user_id, ChatConversation.user_id == user_id,
            ConversationSummary.updated_at >= since, ConversationSummary.updated_at <= now))).all())
    data["wrong"] = list((await db.scalars(select(WrongQuestion).join(
        Question, WrongQuestion.question_id == Question.id,
    ).where(WrongQuestion.user_id == user_id, Question.user_id == user_id,
            WrongQuestion.retracted_at.is_(None), WrongQuestion.mastery_status != "mastered",
            func.coalesce(WrongQuestion.last_wrong_at, WrongQuestion.created_at) >= since,
            func.coalesce(WrongQuestion.last_wrong_at, WrongQuestion.created_at) <= now))).all())
    data["retests"] = list((await db.scalars(select(OutcomeRetest).join(
        Goal, OutcomeRetest.goal_id == Goal.id,
    ).join(Task, OutcomeRetest.task_id == Task.id).join(
        OutputEvaluation, OutcomeRetest.evaluation_id == OutputEvaluation.id,
    ).where(OutcomeRetest.user_id == user_id, Goal.user_id == user_id,
            Task.goal_id == Goal.id, OutputEvaluation.user_id == user_id,
            func.coalesce(OutcomeRetest.completed_at, OutcomeRetest.created_at) >= since,
            func.coalesce(OutcomeRetest.completed_at, OutcomeRetest.created_at) <= now))).all())
    data["chapter_states"] = list((await db.scalars(select(ChapterLearningState).join(
        Chapter, ChapterLearningState.chapter_id == Chapter.id,
    ).join(Material, Chapter.material_id == Material.id).where(
        ChapterLearningState.user_id == user_id, Material.user_id == user_id,
        ChapterLearningState.updated_at >= since, ChapterLearningState.updated_at <= now,
    ))).all())
    data["goals"] = list((await db.scalars(select(Goal).where(
        Goal.user_id == user_id, Goal.status == "active",
    ))).all())
    data["tasks"] = list((await db.scalars(select(Task).join(Goal, Task.goal_id == Goal.id).where(
        Goal.user_id == user_id,
    ))).all())
    # Retest provenance may legitimately point to an evaluation older than the
    # analysis window. Load it explicitly rather than guessing from scores.
    ids = [r.evaluation_id for r in data["retests"]]
    data["origins"] = {e.id: e for e in (await db.scalars(select(OutputEvaluation).where(
        OutputEvaluation.user_id == user_id, OutputEvaluation.id.in_(ids),
    ))).all()}
    return data


def _independent_retests(data):
    result = []
    for r in data["retests"]:
        e = data["origins"].get(r.evaluation_id)
        if (e and r.answer_without_hints is True and r.evidence_quality == "answer_key"
                and r.status in {"passed", "failed"} and r.completed_at
                and r.completed_at >= e.created_at + timedelta(hours=48)):
            result.append(r)
    return result


def _detect(data, prefs, now):
    candidates = []
    notes, materials = data["notes"], data["materials"]
    evaluations, reviews = data["evaluations"], data["reviews"]
    independent = _independent_retests(data)
    skipped_retests = [r for r in data["retests"] if r.status == "skipped"]
    skipped_ids = {r.id for r in skipped_retests}
    skipped_reviews = [r for r in reviews if r.status == "skipped"
                       and not (r.item_type in {"retest", "outcome_retest"} and r.item_id in skipped_ids)]
    skips = len(skipped_retests) + len(skipped_reviews)
    retest_evaluation_ids = {r.linked_evaluation_id for r in independent if r.linked_evaluation_id}
    output_count = sum(bool((e.output_text or "").strip()) and e.id not in retest_evaluation_ids
                       for e in evaluations) + len(independent)
    completed_pomos = [p for p in data["pomodoros"] if p.completed]
    input_present = len(notes) >= 3 or len(data["chapter_states"]) >= 2 or (
        len(materials) >= 3 and len(completed_pomos) >= 3)
    if input_present and (skips >= 2 or (len(notes) >= 5 and output_count == 0)):
        observation = (
            f"近 14 天新增 {len(materials)} 份资料、{len(notes)} 条笔记，"
            f"有 {len(data['chapter_states'])} 个章节学习状态更新；"
            f"复测与复习记录中有 {skips} 次跳过，记录到 {output_count} 次作答输出或独立复测。"
        )
        refs = [_ref("note", n, "新增笔记", "/notes") for n in notes[:2]]
        refs += [_ref("chapter_state", s, "章节学习状态更新", "/materials") for s in data["chapter_states"][:2]]
        refs += [_ref("material", m, "新增资料", f"/materials?id={m.id}") for m in materials[:2]]
        refs += [_ref("pomodoro", p, "已完成专注", "/pomodoro") for p in completed_pomos[:1]]
        refs += [_ref("retest", r, "复测跳过", "/review") for r in skipped_retests[:2]]
        refs += [_ref("review", r, "复习跳过", "/review") for r in skipped_reviews[:2]]
        candidates.append(_candidate(
            "passive_input_illusion", "重输入轻输出", observation,
            "回想最近一次准备做输出练习时，最让你犹豫的是什么？",
            ["觉得还没读完", "想把题目拆小", "愿意试一次输出"], refs,
            high=skips >= 2, score=90,
        ))

    assisted = [e for e in evaluations if isinstance(e.assessment_meta, dict)
                and e.assessment_meta.get("hint_exposure") in {"assisted", "shown", "used"}]
    assisted_ids = {e.id for e in assisted}
    failures = [r for r in independent if r.status == "failed" and r.evaluation_id in assisted_ids]
    if len(assisted) >= 2 and len(failures) >= 2:
        candidates.append(_candidate(
            "hint_dependency", "提示依赖",
            f"近 14 天有 {len(assisted)} 次使用提示的作答，其中 {sum(e.passed is True for e in assisted)} 次记录为通过；"
            f"关联的间隔至少 48 小时的无提示独立复测有 {len(failures)} 次未通过。未核验的提示作答不计为掌握。",
            "从看过提示到自己重新解释，中间哪一步最容易断开？",
            ["提示后觉得懂了", "想先自己讲一次", "想练一道变式题"],
            [_ref("evaluation", e, "使用提示的作答", "/review") for e in assisted[:2]] +
            [_ref("retest", r, "48h 无提示复测未通过", "/review") for r in failures[:2]],
            high=True, score=96,
        ))

    roots = defaultdict(list)
    for w in data["wrong"]:
        root = f"concept:{w.concept_id}" if w.concept_id else (w.knowledge_point or "").strip().lower()
        if root:
            roots[root].append(w)
    for root, wrong in roots.items():
        if len({w.question_id for w in wrong}) < 2:
            continue
        label = next((w.knowledge_point for w in wrong if w.knowledge_point), "同一概念")
        summaries = [s for s in data["summaries"] if label != "同一概念"
                     and label.lower() in f"{_evidence_text(s.misconceptions)} {_evidence_text(s.confusions)}".lower()]
        messages = [m for m in data["messages"] if label != "同一概念" and label.lower() in m.content.lower()
                    and any(word in m.content for word in ("不懂", "没明白", "不理解", "又错", "没理解"))]
        forgetting = [c for c in data["cards"] if c.last_quality is not None and c.last_quality < 3
                      and c.concept_id is not None and c.concept_id == wrong[0].concept_id]
        if len(wrong) < 3 and not summaries and not forgetting and len(messages) < 2:
            continue
        candidates.append(_candidate(
            "recurring_root_gap", "同根盲区",
            f"近 14 天 {len(wrong)} 道不同错题关联「{label}」，另有 {len(summaries)} 条会话结算、{len(messages)} 条用户消息明确提到相关困惑，{len(forgetting)} 张关联卡片最近复习质量低于 3。",
            "如果把这些题目放在一起，你觉得它们共同卡住了哪一个判断步骤？",
            ["想找共同卡点", "先讲一次判断过程", "从最小例子开始"],
            [_ref("wrong_question", w, w.knowledge_point or "关联错题", "/review") for w in wrong[:3]] +
            [_ref("summary", s, "结算中记录的困惑", f"/conversations/{s.conversation_id}") for s in summaries[:1]] +
            [_ref("message", m, "用户明确提到的困惑", f"/conversations/{m.conversation_id}") for m in messages[:2]] +
            [_ref("anki", c, "关联卡片遗忘记录", "/review") for c in forgetting[:1]],
            high=len(wrong) >= 3, key=root, score=85,
        ))

    # Abandonment needs an ended/interrupted record; a running timer is never
    # classified as failure. early_done is an intentional completion boundary.
    final = [p for p in data["pomodoros"] if
             p.completed or (p.ended_at and p.stop_reason in {"interrupted", "distracted"})]
    short = [p for p in final if p.planned_duration is not None and p.planned_duration <= 30]
    long = [p for p in final if p.planned_duration is not None and p.planned_duration >= 45]
    comparisons = []
    if len(short) >= 3 and len(long) >= 3:
        comparisons.append(("45 分钟及以上", long, "30 分钟及以下", short, "duration"))
    zone = _safe_zone(prefs.get("time_zone"))
    periods = defaultdict(list)
    for p in final:
        if p.started_at:
            hour = to_utc(p.started_at).astimezone(zone).hour
            periods["上午" if 6 <= hour < 12 else "下午" if 12 <= hour < 18 else
                    "晚间" if 18 <= hour < 24 else "凌晨"].append(p)
    for a, rows in periods.items():
        for b, other in periods.items():
            if a != b and len(rows) >= 3 and len(other) >= 3:
                comparisons.append((a, rows, b, other, f"time:{a}:{b}"))
    for a, rows, b, other, key in comparisons:
        ac, bc = sum(bool(p.completed) for p in rows), sum(bool(p.completed) for p in other)
        if bc / len(other) - ac / len(rows) < 0.5:
            continue
        candidates.append(_candidate(
            "rhythm_mismatch", "节律错配",
            f"近 14 天，{a}专注完成 {ac}/{len(rows)} 次，中途结束 {len(rows)-ac} 次；"
            f"{b}专注完成 {bc}/{len(other)} 次，中途结束 {len(other)-bc} 次。时段按 {zone.key} 统计，这只是记录中的差异。",
            "对照这两组专注经历，你愿意先调整哪一个条件来试一次？",
            ["先缩短一次时长", "换到更合适时段", "先观察中断原因"],
            [_ref("pomodoro", p, a, "/pomodoro") for p in rows[:3]] +
            [_ref("pomodoro", p, b, "/pomodoro") for p in other[:3]],
            high=min(len(rows), len(other)) >= 5, key=key, score=70,
        ))
        break

    stalled = []
    for goal in data["goals"]:
        tasks = [t for t in data["tasks"] if t.goal_id == goal.id]
        if (goal.created_at <= now - timedelta(days=3) and len(tasks) >= 2
                and not any(t.status == "completed" for t in tasks)
                and any(t.updated_at and t.updated_at >= now - timedelta(days=14) for t in tasks)):
            stalled.append(goal)
    if len(stalled) >= 3:
        candidates.append(_candidate(
            "scope_drift", "战线过长",
            f"有 {len(stalled)} 个开启至少 3 天的目标仍在进行中，每个目标至少有 2 个任务，尚未记录完成任务，近 14 天这些任务仍有更新。",
            "如果这周只让一个目标形成一个小闭环，你会先选哪一个？",
            ["先完成一个小闭环", "暂缓一条路线", "先核对任务状态"],
            [_ref("goal", g, g.title, "/goals") for g in stalled[:4]],
            key="open_goals", score=60,
        ))

    breakthroughs = [r for r in independent if r.status == "passed" and
                     r.completed_at >= now - timedelta(hours=48) and
                     (data["origins"][r.evaluation_id].passed is False or
                      (data["origins"][r.evaluation_id].assessment_meta or {}).get("hint_exposure") == "assisted")]
    if breakthroughs:
        r = breakthroughs[0]
        candidates.append(_candidate(
            "breakthrough_reinforce", "正向突破",
            f"近期有 {len(breakthroughs)} 次先前未独立通过的练习，在间隔至少 48 小时的无提示复测中通过，结果由题源答案核验。",
            "这次独立做出来之前，你做了哪一个值得保留下来的小改变？",
            ["先自己解释了一遍", "换了一个例子练习", "想保留这次做法"],
            [_ref("evaluation", data["origins"][r.evaluation_id], "此前练习记录", "/review"),
             _ref("retest", r, "48h 独立复测通过", "/review")],
            key=str(r.task_id), score=88,
        ))
    return candidates


async def _allow_whisper(db, user_id, prefs, now) -> bool:
    if not prefs["enabled"] or not prefs["proactive_enabled"]:
        return False
    if quiet_hours_end_utc(now, time_zone=prefs["time_zone"],
                           start=prefs["quiet_hours_start"], end=prefs["quiet_hours_end"]):
        return False
    _, start, end = local_day_utc_bounds(now, time_zone=prefs["time_zone"])
    insight_times = list((await db.scalars(select(CoachMetacognitiveInsight.created_at).where(
        CoachMetacognitiveInsight.user_id == user_id,
        CoachMetacognitiveInsight.delivery_mode == "orb_whisper",
        CoachMetacognitiveInsight.created_at >= start, CoachMetacognitiveInsight.created_at < end,
    ))).all())
    nudge_times = list((await db.scalars(select(CoachNudge.created_at).where(
        CoachNudge.user_id == user_id, CoachNudge.channel != "silent_prep",
        CoachNudge.created_at >= start, CoachNudge.created_at < end,
    ))).all())
    times = insight_times + nudge_times
    if len(times) >= prefs["max_nudges_per_day"]:
        return False
    last_insight = await db.scalar(select(func.max(CoachMetacognitiveInsight.created_at)).where(
        CoachMetacognitiveInsight.user_id == user_id,
        CoachMetacognitiveInsight.delivery_mode == "orb_whisper",
        CoachMetacognitiveInsight.created_at <= now,
    ))
    last_nudge = await db.scalar(select(func.max(CoachNudge.created_at)).where(
        CoachNudge.user_id == user_id, CoachNudge.channel != "silent_prep",
        CoachNudge.created_at <= now,
    ))
    latest = [stamp for stamp in (last_insight, last_nudge) if stamp]
    return not latest or max(latest) <= now - timedelta(minutes=prefs["min_minutes_between_nudges"])


async def refresh_metacognitive_insights(db, user_id: int, *, now=None, provider=None) -> dict:
    now = to_db_utc(now) if now else utc_now_db()
    await lock_user_mutation(db, user_id)
    prefs = await get_or_create_coach_preferences(db, user_id)
    existing = list((await db.scalars(select(CoachMetacognitiveInsight).where(
        CoachMetacognitiveInsight.user_id == user_id,
        or_(CoachMetacognitiveInsight.created_at >= now - timedelta(days=14),
            CoachMetacognitiveInsight.updated_at >= now - timedelta(days=14)),
    ))).all())
    for row in existing:
        if row.status == "snoozed" and row.updated_at <= now - timedelta(days=1):
            row.status, row.delivery_mode, row.updated_at = "pending", "silent_board", now
            row.expires_at = now + timedelta(days=7)
    candidates = _detect(await _collect(db, user_id, now), prefs, now)
    if prefs["cross_domain_transfer_enabled"]:
        for bridge in await find_cross_domain_transfer_bridges(
            db, user_id, now=now, allow_llm=True, provider=provider,
        ):
            candidates.append(_candidate(
                "cross_domain_transfer", "跨学科迁移",
                f"已有旧知「{bridge['source_concept']}」（{bridge['source_material_title']}）"
                f"与近期概念「{bridge['target_concept']}」存在可核对的共同结构：{bridge['shared_mechanism']}。",
                "借用这个旧概念，你会怎样解释当前概念，又会在哪里停止这个类比？",
                ["想用旧知解释一次", "先核对差异边界", "这条关联不太贴切"],
                bridge["evidence_refs"], high=bridge["confidence"] >= 0.9,
                key=f"{bridge['source_concept_id']}:{bridge['target_concept_id']}",
                score=92, bridge=public_bridge(bridge),
            ))
    suppressed = {r.pattern_type for r in existing if r.status == "inaccurate"
                  and r.updated_at >= now - timedelta(days=14)}
    fingerprints = {r.fingerprint for r in existing if r.created_at >= now - timedelta(days=7)}
    eligible = [c for c in candidates if c["pattern_type"] not in suppressed
                and c["fingerprint"] not in fingerprints]
    eligible.sort(key=lambda c: c["_score"], reverse=True)
    selected = eligible[:2]
    positive = next((c for c in eligible if c["pattern_type"] == "breakthrough_reinforce"), None)
    if positive and positive not in selected and selected:
        selected = [selected[0], positive]
    created = []
    for candidate in selected:
        values = {k: v for k, v in candidate.items() if not k.startswith("_")}
        whisper = values["severity"] == "high" and await _allow_whisper(db, user_id, prefs, now)
        row = CoachMetacognitiveInsight(
            **values, id="ins_" + uuid.uuid4().hex, user_id=user_id,
            status="pending", delivery_mode="orb_whisper" if whisper else "silent_board",
            created_at=now, updated_at=now, expires_at=now + timedelta(days=7),
        )
        db.add(row)
        await db.flush()
        created.append(row)
    preference = await db.get(CoachPreference, user_id)
    preference.last_awakened_at = now
    await db.flush()
    return {"ok": True, "created": len(created), "items": [insight_data(r) for r in created],
            "no_blindspot_message": None if created else NO_BLINDSPOT_MESSAGE,
            "awakened_at": to_utc_iso(now)}


async def list_metacognitive_insights(db, user_id: int, *, status="active", limit=10, now=None):
    now = to_db_utc(now) if now else utc_now_db()
    prefs = await get_or_create_coach_preferences(db, user_id)
    query = select(CoachMetacognitiveInsight).where(CoachMetacognitiveInsight.user_id == user_id)
    if status == "active":
        query = query.where(CoachMetacognitiveInsight.status.in_(("pending", "shown")),
                            or_(CoachMetacognitiveInsight.expires_at.is_(None),
                                CoachMetacognitiveInsight.expires_at > now))
    elif status != "all":
        query = query.where(CoachMetacognitiveInsight.status == status)
    rows = (await db.scalars(query.order_by(
        CoachMetacognitiveInsight.created_at.desc(), CoachMetacognitiveInsight.id.desc(),
    ).limit(max(1, min(limit, 30))))).all()
    # Preferences are rechecked at read time, too: an old pending whisper must
    # become silent immediately after the user switches to Quiet / DND.
    can_show = bool(prefs["enabled"] and prefs["proactive_enabled"] and not quiet_hours_end_utc(
        now, time_zone=prefs["time_zone"], start=prefs["quiet_hours_start"], end=prefs["quiet_hours_end"]))
    _, day_start, day_end = local_day_utc_bounds(now, time_zone=prefs["time_zone"])
    reservations = list((await db.execute(select(
        CoachMetacognitiveInsight.created_at, CoachMetacognitiveInsight.id,
    ).where(
        CoachMetacognitiveInsight.user_id == user_id,
        CoachMetacognitiveInsight.delivery_mode == "orb_whisper",
        CoachMetacognitiveInsight.created_at >= day_start,
        CoachMetacognitiveInsight.created_at < day_end,
        CoachMetacognitiveInsight.created_at <= now,
    ))).all())
    reservations += list((await db.execute(select(CoachNudge.created_at, CoachNudge.id).where(
        CoachNudge.user_id == user_id, CoachNudge.channel != "silent_prep",
        CoachNudge.created_at >= day_start, CoachNudge.created_at < day_end,
        CoachNudge.created_at <= now,
    ))).all())
    reserved_ids = {identifier for stamp, identifier in sorted(reservations)[:prefs["max_nudges_per_day"]]}
    items = []
    for row in rows:
        item = insight_data(row)
        if not can_show or row.severity != "high" or row.id not in reserved_ids:
            item["delivery_mode"] = "silent_board"
        items.append(item)
    return {"items": items, "last_awakened_at": prefs["last_awakened_at"],
            "silent_reflection_enabled": prefs["silent_reflection_enabled"]}


async def _owned_insight(db, user_id, insight_id):
    row = await db.scalar(select(CoachMetacognitiveInsight).where(
        CoachMetacognitiveInsight.id == insight_id, CoachMetacognitiveInsight.user_id == user_id,
    ).execution_options(populate_existing=True))
    if row is None:
        raise HTTPException(404, "Insight not found")
    return row


async def mark_insight_shown(db, user_id, insight_id):
    await lock_user_mutation(db, user_id)
    row = await _owned_insight(db, user_id, insight_id)
    if row.status == "pending":
        row.status, row.updated_at = "shown", utc_now_db()
    await db.flush()
    return {"ok": True, "id": row.id, "status": row.status}


async def respond_to_insight(db, user_id, insight_id, *, action, reply_text=None, reason=None, now=None):
    now = to_db_utc(now) if now else utc_now_db()
    await lock_user_mutation(db, user_id)
    row = await _owned_insight(db, user_id, insight_id)
    if action not in {"discuss", "dismiss", "inaccurate", "snooze"}:
        raise HTTPException(422, "Invalid insight action")
    route, conversation = None, None
    if action == "discuss":
        if row.conversation_id:
            conversation = await db.scalar(select(ChatConversation).where(
                ChatConversation.id == row.conversation_id, ChatConversation.user_id == user_id,
            ))
            if conversation is None:
                raise HTTPException(404, "Conversation not found")
        else:
            conversation = ChatConversation(user_id=user_id, title=row.title, study_mode="coach")
            db.add(conversation)
            await db.flush()
            row.conversation_id = conversation.id
            bridge_text = ""
            if row.transfer_bridge:
                bridge_text = (
                    f"\n\n共通机制：{row.transfer_bridge['shared_mechanism']}"
                    f"\n差异边界：{row.transfer_bridge['key_difference']}"
                )
            db.add(ChatMessage(
                conversation_id=conversation.id, role="assistant", status="completed",
                content=f"{row.observation}{bridge_text}\n\n{row.reflection_question}",
            ))
        row.status = "discussed"
        route = f"/conversations/{conversation.id}"
    else:
        row.status = {"dismiss": "dismissed", "inaccurate": "inaccurate", "snooze": "snoozed"}[action]
        # Retain the historical delivery reservation: feedback cannot refund
        # today\'s interruption budget and trigger additional whispers.
    row.updated_at = now
    await db.flush()
    return {"ok": True, "id": row.id, "status": row.status,
            "conversation_id": row.conversation_id, "route": route,
            "prefill_message": reply_text if action == "discuss" else None}


async def grow_conversation_context(db, user_id, conversation_id) -> str:
    if not conversation_id:
        return ""
    row = await db.scalar(select(CoachMetacognitiveInsight).join(
        ChatConversation, CoachMetacognitiveInsight.conversation_id == ChatConversation.id,
    ).where(CoachMetacognitiveInsight.user_id == user_id,
            ChatConversation.user_id == user_id, ChatConversation.id == conversation_id,
            CoachMetacognitiveInsight.status == "discussed").limit(1))
    if not row:
        return ""
    return "\n\n" + GROW_COACH_GUIDANCE + "\n" + wrap_untrusted_context(
        "用户主动讨论的观察与来源",
        json.dumps({"observation": row.observation, "reflection_question": row.reflection_question,
                    "evidence_refs": row.evidence_refs, "transfer_bridge": row.transfer_bridge}, ensure_ascii=False),
        source=f"insight:{row.id}", max_chars=4000,
    )


async def run_silent_reflection(db, user_id: int, *, now=None, force=False) -> dict:
    now = to_db_utc(now) if now else utc_now_db()
    await lock_user_mutation(db, user_id)
    prefs = await get_or_create_coach_preferences(db, user_id)
    preference = await db.get(CoachPreference, user_id)
    if not prefs["enabled"] or (not force and not prefs["silent_reflection_enabled"]):
        return {"awakened": False, "reason": "disabled"}
    if not force and preference.last_awakened_at and preference.last_awakened_at > now - timedelta(hours=6):
        return {"awakened": False, "reason": "not_due"}
    from app.services.memory_compaction_service import scan_memory_compaction
    compaction = await scan_memory_compaction(db, user_id, background=True, now=now)
    insights = await refresh_metacognitive_insights(db, user_id, now=now)
    return {"awakened": True, "compaction": compaction, "insights": insights}


async def run_due_silent_reflections(session_factory, *, now=None, limit=50, user_timeout_seconds=60) -> dict:
    now = to_db_utc(now) if now else utc_now_db()
    async with session_factory() as db:
        ids = list((await db.scalars(select(CoachPreference.user_id).where(
            CoachPreference.enabled.is_(True), CoachPreference.silent_reflection_enabled.is_(True),
            or_(CoachPreference.last_awakened_at.is_(None),
                CoachPreference.last_awakened_at <= now - timedelta(hours=6)),
        ).order_by(CoachPreference.last_awakened_at.asc().nullsfirst(),
                   CoachPreference.user_id).limit(limit))).all())
    awakened, failed = 0, 0
    for user_id in ids:
        try:
            async with session_factory() as db:
                result = await asyncio.wait_for(run_silent_reflection(db, user_id, now=now),
                                                timeout=user_timeout_seconds)
                await db.commit()
                awakened += int(result["awakened"])
        except Exception as exc:
            failed += 1
            logger.warning("Silent reflection failed user_id=%s error_type=%s", user_id, type(exc).__name__)
    return {"awakened": awakened, "failed": failed}
