"""Tier-1 pure unit tests for learning_intent and learning_decision_kernel (v1.2).

Zero DB, zero LLM, zero network, zero wall-clock dependency (< 1s runtime).
Covers Runbook C01-C08, C14, C23-C24, D01-D04, D06-D07, F1-F4, F6, F8.
"""
from __future__ import annotations

import ast
from pathlib import Path
import pytest

from app.services.learning_decision_kernel import (
    ActionCandidate,
    DirectiveConstraint,
    EvidenceSummary,
    LearningWorldSnapshot,
    ProtectionState,
    ScopeRef,
    TurnInput,
    decide_learning_action,
    project_mcp_brief,
    project_primary_focus,
    project_session_context,
    project_today_primary_action,
    resolve_teaching_move,
)
from app.services.learning_intent import (
    TurnIntent,
    is_resume_utterance,
    parse_available_minutes,
    parse_turn_intent,
)

NOW_ISO = "2026-12-01T08:30:00Z"
TODAY = "2026-12-01"
TZ = "Asia/Shanghai"


def _retest_candidate(
    *,
    action_id: str = "cand-retest-1",
    goal_id: int = 1,
    task_id: int = 10,
    retest_id: int = 100,
    material_id: int | None = 11,
    concept_id: int | None = 501,
    concept_name: str = "Python 列表推导",
    min_minutes: int = 3,
    estimated_minutes: int = 3,
    question_ready: bool = True,
    title: str = "开始复测",
    reason: str = "换一道题，不看提示试试自己能否独立完成。",
    metadata: dict | None = None,
) -> ActionCandidate:
    return ActionCandidate(
        action_id=action_id,
        kind="take_retest",
        priority_tier="P1",
        title=title,
        reason=reason,
        label="开始复测",
        route=f"/practice/{task_id}?evaluation=1&retest_id={retest_id}",
        min_minutes=min_minutes,
        estimated_minutes=estimated_minutes,
        goal_id=goal_id,
        task_id=task_id,
        retest_id=retest_id,
        concept_id=concept_id,
        concept_name=concept_name,
        material_id=material_id,
        is_formal_retest=True,
        is_blocking=True,
        question_ready=question_ready,
        due_at="2026-12-01",
        source_version="qsrc-v1",
        evidence_label="能力承诺 · 复测",
        metadata=metadata or {},
    )


def _micro_recall_candidate(
    *,
    action_id: str = "cand-micro-1",
    goal_id: int | None = 1,
    material_id: int | None = 11,
    concept_id: int | None = 502,
    concept_name: str = "生成器表达式",
    min_minutes: int = 1,
    estimated_minutes: int = 1,
    is_micro_safe: bool = True,
    spoiler_risk: bool = False,
    is_formal_retest: bool = False,
) -> ActionCandidate:
    return ActionCandidate(
        action_id=action_id,
        kind="micro_recall",
        priority_tier="P2",
        title="1 分钟回忆：生成器与列表推导的区别",
        reason="用一句话说出两者的内存差异即可停。",
        label="1 分钟回忆",
        route="/conversations/50",
        min_minutes=min_minutes,
        estimated_minutes=estimated_minutes,
        goal_id=goal_id,
        concept_id=concept_id,
        concept_name=concept_name,
        material_id=material_id,
        is_formal_retest=is_formal_retest,
        is_micro_safe=is_micro_safe,
        spoiler_risk=spoiler_risk,
        evidence_label="1 分钟微回忆",
    )


# ---------------------------------------------------------------------------
# 0. Architectural Purity Checks (0 DB, 0 LLM, 0 network, 0 implicit clock)
# ---------------------------------------------------------------------------


def test_pure_modules_have_no_db_llm_network_or_implicit_clock():
    services_dir = Path(__file__).resolve().parents[1] / "app" / "services"
    forbidden_import_roots = {"sqlalchemy", "httpx", "aiohttp", "requests", "openai", "anthropic"}
    forbidden_attr_calls = {("datetime", "now"), ("datetime", "utcnow"), ("date", "today")}

    for filename in ("learning_intent.py", "learning_decision_kernel.py"):
        source = (services_dir / filename).read_text(encoding="utf-8")
        tree = ast.parse(source, filename=filename)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden_import_roots
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                assert mod.split(".")[0] not in forbidden_import_roots
                assert not mod.startswith("app.models")
                assert not mod.startswith("app.ai")
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if isinstance(node.func.value, ast.Name):
                    assert (node.func.value.id, node.func.attr) not in forbidden_attr_calls
                assert node.func.attr not in {"utc_now_db", "utc_now_iso", "utc_today"}


# ---------------------------------------------------------------------------
# 1. learning_intent: Parsing, Quotes, Time, Synonyms, Compound Requests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "message, expected",
    [
        ("只有十分钟，接着学。", 10),
        ("我今天临时只剩 １０ 分钟了", 10),
        ("今天还能学二十五分钟。", 25),
        ("继续，我只有两分钟", 2),
        ("现在只有半小时", 30),
        ("我只有半个小时", 30),
        ("现在只有一刻钟", 15),
        ("我只剩0分钟", 0),
        ("零分钟", 0),
        ("0分钟", 0),
        ("就一分钟", 1),
        ("只有3分钟", 3),
        ("我只有10分钟接着学", 10),
        ("今天就十分钟", 10),
        ("只有10分钟时间了，继续", 10),
        ("I only have ten minutes, let's continue.", 10),
        ("I've got 8 mins left!", 8),
        ("I have half an hour", 30),
        ("only 0 minutes", 0),
        ("他只有十分钟，怎么办？", None),
        ("明天我只有十分钟", None),
        ("一个十分钟的例子", None),
        ("翻译“我只有十分钟”", None),
        ("翻译'我只有两分钟'", None),
        ("翻译「累了先到这」", None),
        ("翻译：我只有两分钟，先停", None),
        ("Translate 'I only have 2 minutes, stop here' into Chinese", None),
        ("我有十分钟吗？", None),
        ("只有十分钟的视频", None),
        ("Explain why it takes 5 minutes.", None),
        ("我只有9999分钟", None),
        (None, None),
    ],
)
def test_parse_available_minutes_matrix(message, expected):
    assert parse_available_minutes(message) == expected


def test_quoted_and_translated_spans_never_leak_constraints():
    for text in (
        "翻译'我只有两分钟'",
        "翻译“我只有两分钟”",
        "翻译‘我只有两分钟’",
        "翻译「我只有两分钟」",
        "翻译：我只有两分钟，先停",
        "Translate 'I only have 2 minutes, stop here'",
    ):
        parsed = parse_turn_intent(text)
        assert parsed.intent == "direct_answer", text
        assert parsed.available_minutes is None, text
        assert parsed.allow_questions == 0, text
        assert parsed.no_quiz is True, text
        assert parsed.tired is False, text
        assert parsed.is_translation_or_quote is True, text

    # Outer time limit is still respected while quoted span is ignored.
    mixed = parse_turn_intent("我只有五分钟，帮我翻译 'I only have 2 minutes'")
    assert mixed.available_minutes == 5
    assert mixed.intent == "direct_answer"
    assert mixed.allow_questions == 0


def test_c05_all_resume_synonyms_normalize_identically():
    synonyms = (
        "继续学习",
        "接着学",
        "继续上次",
        "接着上次",
        "上次学到哪",
        "接下来学什么",
        "今天学什么",
        "从断点",
        "继续",
        "resume",
        "continue",
        "continue where we left off",
    )
    keys = set()
    for phrase in synonyms:
        parsed = parse_turn_intent(phrase)
        assert parsed.intent == "resume", phrase
        assert parsed.available_minutes is None, phrase
        assert parsed.allow_questions == 1, phrase
        assert parsed.no_quiz is False, phrase
        assert parsed.tired is False, phrase
        assert parsed.explicit_topic is None, phrase
        assert is_resume_utterance(phrase) is True
        keys.add(parsed.semantic_key())
    assert len(keys) == 1


def test_c04_compound_topic_time_and_no_quiz():
    p1 = parse_turn_intent("我只有十分钟，今天先讲法语发音")
    assert p1.intent == "explicit_topic"
    assert p1.explicit_topic == "法语发音"
    assert p1.available_minutes == 10
    assert p1.no_quiz is False
    assert p1.allow_questions == 1

    p2 = parse_turn_intent("只有十分钟，直接讲法语，不要考我")
    assert p2.intent == "explicit_topic"
    assert p2.explicit_topic == "法语"
    assert p2.available_minutes == 10
    assert p2.no_quiz is True
    assert p2.direct_style is True
    assert p2.allow_questions == 0

    # Time + resume MUST remain resume (NOT stop!).
    p3 = parse_turn_intent("我只有两分钟，接着学")
    assert p3.intent == "resume"
    assert p3.available_minutes == 2
    assert p3.allow_questions == 1

    # Time alone must NOT assume resume (Runbook 1.1).
    p4 = parse_turn_intent("我今天临时只剩 10 分钟了")
    assert p4.intent == "seek_advice"
    assert p4.available_minutes == 10

    # Zero minutes / explicit stop / bare fatigue -> stop.
    for stop_phrase in ("零分钟", "0分钟", "先停", "累了先到这", "stop here"):
        ps = parse_turn_intent(stop_phrase)
        assert ps.intent == "stop", stop_phrase
        assert ps.allow_questions == 0, stop_phrase

    # Ephemeral tired + continue is NOT stop!
    pt = parse_turn_intent("累了但想学")
    assert pt.intent == "resume"
    assert pt.tired is True
    assert pt.allow_questions == 0

    pt2 = parse_turn_intent("有点累，接着学")
    assert pt2.intent == "resume"
    assert pt2.tired is True
    assert pt2.allow_questions == 0

    pd = parse_turn_intent("可以深入")
    assert pd.intent == "resume"
    assert pd.tired is False
    assert pd.wants_deep_dive is True
    assert pd.allow_questions == 1


def test_explicit_parameter_overrides_intersect_cleanly():
    parsed = parse_turn_intent(
        "我只有十分钟，接着学",
        explicit_minutes=5,
        no_quiz=True,
        skip_review_today=True,
        excluded_action_ids=("action-1", "action-1", "action-2"),
    )
    assert parsed.intent == "resume"
    assert parsed.available_minutes == 5
    assert parsed.no_quiz is True
    assert parsed.allow_questions == 0
    assert parsed.skip_review_today is True
    assert parsed.excluded_action_ids == ("action-1", "action-2")


# ---------------------------------------------------------------------------
# 2. C01: Empty Goal Scope vs Account Scope (F1)
# ---------------------------------------------------------------------------


def test_c01_empty_goal_scope_never_borrows_other_goal_items():
    python_card = ActionCandidate(
        action_id="cand-py-card",
        kind="review_due",
        priority_tier="P2",
        title="Python 到期卡",
        route="/review?card_id=1",
        min_minutes=1,
        estimated_minutes=1,
        goal_id=1,
        material_id=101,
        is_due_review=True,
    )
    unscoped_card = ActionCandidate(
        action_id="cand-unscoped-card",
        kind="review_due",
        priority_tier="P2",
        title="其他资料到期卡",
        route="/review?card_id=2",
        min_minutes=1,
        estimated_minutes=1,
        goal_id=None,
        material_id=102,
        is_due_review=True,
    )
    # Goal B (French) has an explicitly scoped empty material tuple ().
    french_empty_snapshot = LearningWorldSnapshot(
        scope=ScopeRef(user_id=1, scope_kind="goal", goal_id=2, material_ids=()),
        local_date=TODAY,
        now_iso=NOW_ISO,
        timezone=TZ,
        budget_minutes=60,
        candidates=(python_card, unscoped_card),
    )
    decision = decide_learning_action(french_empty_snapshot, TurnInput(intent=parse_turn_intent(None)))
    assert decision.primary.goal_id == 2
    assert decision.primary.material_id is None
    assert decision.primary.kind == "choose_practice"
    assert decision.reason_code == "empty_goal_scope_fallback"
    reasons = {item.action_id: item.reason for item in decision.excluded_reasons}
    assert reasons["cand-py-card"] == "out_of_scope_goal"
    assert reasons["cand-unscoped-card"] == "out_of_scope_material"

    # Empty-material goal still allows its OWN goal task (material_id=None).
    french_task = ActionCandidate(
        action_id="cand-fr-task",
        kind="continue_task",
        priority_tier="P2",
        title="练习法语自我介绍",
        route="/practice/20",
        min_minutes=5,
        estimated_minutes=10,
        goal_id=2,
        task_id=20,
        material_id=None,
    )
    french_with_task = LearningWorldSnapshot(
        scope=ScopeRef(user_id=1, scope_kind="goal", goal_id=2, material_ids=()),
        local_date=TODAY,
        now_iso=NOW_ISO,
        timezone=TZ,
        budget_minutes=60,
        candidates=(python_card, french_task),
    )
    decision_task = decide_learning_action(french_with_task, TurnInput(intent=parse_turn_intent(None)))
    assert decision_task.primary.kind == "continue_task"
    assert decision_task.primary.goal_id == 2
    assert decision_task.primary.task_id == 20

    # Account-wide scope (material_ids=None) CAN legally pick account due cards.
    account_snapshot = LearningWorldSnapshot(
        scope=ScopeRef(user_id=1, scope_kind="account", goal_id=None, material_ids=None),
        local_date=TODAY,
        now_iso=NOW_ISO,
        timezone=TZ,
        budget_minutes=60,
        candidates=(unscoped_card,),
    )
    account_decision = decide_learning_action(account_snapshot, TurnInput(intent=parse_turn_intent(None)))
    assert account_decision.primary.kind == "review_due"
    assert account_decision.primary.material_id == 102


# ---------------------------------------------------------------------------
# 3. D01 (F6): Incidental Chat vs Blocking Retest vs Explicit Conversation
# ---------------------------------------------------------------------------


def test_d01_incidental_chat_vs_blocking_retest_and_explicit_conversation():
    retest = _retest_candidate()
    casual_chat_99 = ActionCandidate(
        action_id="cand-chat-99",
        kind="continue_chapter",
        priority_tier="P2",
        title="周末去哪玩？",
        route="/conversations/99",
        min_minutes=1,
        estimated_minutes=5,
        goal_id=None,
        conversation_id=99,
        metadata={"is_incidental_chat": True, "is_sustained": False},
    )

    # Global scope: incidental chat 99 MUST NOT preempt ready Python retest.
    global_snap = LearningWorldSnapshot(
        scope=ScopeRef(user_id=1, scope_kind="account", material_ids=None),
        local_date=TODAY,
        now_iso=NOW_ISO,
        timezone=TZ,
        budget_minutes=60,
        candidates=(retest, casual_chat_99),
        active_goal_has_blocking=True,
    )
    global_dec = decide_learning_action(global_snap, TurnInput(intent=parse_turn_intent(None), channel="today"))
    assert global_dec.primary.kind == "take_retest"
    assert global_dec.primary.retest_id == 100
    assert any(e.action_id == "cand-chat-99" and e.reason == "incidental_chat" for e in global_dec.excluded_reasons)

    # Explicit conversation 99: answers inside 99, never injects unrelated Python retest.
    local_dec = decide_learning_action(
        global_snap,
        TurnInput(intent=parse_turn_intent("接着学"), channel="coach", explicit_conversation_id=99),
    )
    assert local_dec.primary.conversation_id == 99
    assert local_dec.primary.retest_id is None
    assert local_dec.primary.goal_id is None

    # Formal retest with question_ready=False cannot win as a verifiable test.
    unready_retest = _retest_candidate(question_ready=False)
    sustained_77 = ActionCandidate(
        action_id="cand-chat-77",
        kind="continue_chapter",
        priority_tier="P2",
        title="线性代数点积自由学习",
        route="/conversations/77",
        min_minutes=2,
        estimated_minutes=10,
        goal_id=None,
        conversation_id=77,
        metadata={"is_resumable_position": True, "is_sustained": True},
    )
    unready_snap = LearningWorldSnapshot(
        scope=ScopeRef(user_id=1, scope_kind="account", material_ids=None),
        local_date=TODAY,
        now_iso=NOW_ISO,
        timezone=TZ,
        budget_minutes=60,
        candidates=(unready_retest, sustained_77),
    )
    unready_dec = decide_learning_action(unready_snap, TurnInput(intent=parse_turn_intent(None)))
    assert unready_dec.primary.conversation_id == 77
    assert any(e.reason == "question_not_ready" for e in unready_dec.excluded_reasons)


# ---------------------------------------------------------------------------
# 4. C02 (F2) & D02-D04: Expired Advice vs Resumable Position & Directives
# ---------------------------------------------------------------------------


def test_c02_expired_advice_vs_valid_resumable_position():
    handoff_day1 = ActionCandidate(
        action_id="cand-handoff-77",
        kind="resume_handoff",
        priority_tier="P2",
        title="昨日交接建议",
        route="/conversations/77",
        min_minutes=2,
        estimated_minutes=10,
        conversation_id=77,
        handoff_summary={"study_date": "2026-12-01", "version": "h-v1"},
        metadata={"study_date": "2026-12-01", "advice_window_days": 3},
    )
    position_77 = ActionCandidate(
        action_id="cand-pos-77",
        kind="continue_chapter",
        priority_tier="P3",
        title="上次学习对话 77",
        route="/conversations/77",
        min_minutes=2,
        estimated_minutes=10,
        conversation_id=77,
        metadata={"is_resumable_position": True, "is_archived": False},
    )
    unrelated_ch1 = ActionCandidate(
        action_id="cand-ch-1",
        kind="start_chapter",
        priority_tier="P3",
        title="无关教材第一章",
        route="/?material_id=9&chapter_id=1",
        min_minutes=5,
        estimated_minutes=15,
        material_id=9,
        chapter_id=1,
    )

    # Day 3: fresh handoff still active.
    snap_d3 = LearningWorldSnapshot(
        scope=ScopeRef(user_id=1, scope_kind="account", material_ids=None),
        local_date="2026-12-03",
        now_iso="2026-12-03T08:00:00Z",
        timezone=TZ,
        budget_minutes=60,
        candidates=(handoff_day1, position_77, unrelated_ch1),
    )
    dec_d3 = decide_learning_action(snap_d3, TurnInput(intent=parse_turn_intent("继续学习")))
    assert dec_d3.primary.kind == "resume_handoff"
    assert dec_d3.primary.route == "/conversations/77"

    # Day 4 & Day 30: dated handoff expires, valid position 77 STILL beats unrelated chapter 1!
    for later_date in ("2026-12-05", "2026-12-31"):
        snap_later = LearningWorldSnapshot(
            scope=ScopeRef(user_id=1, scope_kind="account", material_ids=None),
            local_date=later_date,
            now_iso=f"{later_date}T08:00:00Z",
            timezone=TZ,
            budget_minutes=60,
            candidates=(handoff_day1, position_77, unrelated_ch1),
        )
        dec_later = decide_learning_action(snap_later, TurnInput(intent=parse_turn_intent("继续学习")))
        assert dec_later.primary.kind == "continue_chapter"
        assert dec_later.primary.route == "/conversations/77"
        assert dec_later.reason_code == "resumable_position"
        assert any(e.action_id == "cand-handoff-77" and e.reason == "expired_advice" for e in dec_later.excluded_reasons)

    # Archived position 77 is excluded cleanly.
    archived_77 = ActionCandidate(
        action_id="cand-pos-77",
        kind="continue_chapter",
        priority_tier="P3",
        title="上次学习对话 77",
        route="/conversations/77",
        min_minutes=2,
        estimated_minutes=10,
        conversation_id=77,
        metadata={"is_resumable_position": True, "is_archived": True},
    )
    snap_archived = LearningWorldSnapshot(
        scope=ScopeRef(user_id=1, scope_kind="account", material_ids=None),
        local_date="2026-12-08",
        now_iso="2026-12-08T08:00:00Z",
        timezone=TZ,
        budget_minutes=60,
        candidates=(handoff_day1, archived_77, unrelated_ch1),
    )
    dec_archived = decide_learning_action(snap_archived, TurnInput(intent=parse_turn_intent("继续学习")))
    assert dec_archived.primary.kind == "start_chapter"
    assert any(e.action_id == "cand-pos-77" and e.reason == "invalid_target" for e in dec_archived.excluded_reasons)


def test_directive_lifecycle_prefer_next_and_avoid():
    project_task = ActionCandidate(
        action_id="cand-project-42",
        kind="prepare_task",
        priority_tier="P3",
        title="我的检索项目",
        route="/practice/42",
        min_minutes=5,
        estimated_minutes=20,
        goal_id=1,
        task_id=42,
    )
    due_review = ActionCandidate(
        action_id="cand-review-1",
        kind="review_due",
        priority_tier="P2",
        title="普通到期复习",
        route="/review?id=1",
        min_minutes=2,
        estimated_minutes=3,
        goal_id=1,
        material_id=11,
        is_due_review=True,
    )
    retest = _retest_candidate()
    dir_tomorrow = DirectiveConstraint(
        directive_id="dir-1",
        kind="prefer_next",
        target_kind="task",
        target_id=42,
        target_label="我的检索项目",
        raw_text="明天先做我的项目",
        effective_date="2026-12-02",
        expires_date="2026-12-02",
        active=True,
    )

    # Day 1 (before effective_date): directive not active yet -> due_review beats prepare_task.
    snap_d1 = LearningWorldSnapshot(
        scope=ScopeRef(user_id=1, scope_kind="goal", goal_id=1, material_ids=(11,)),
        local_date="2026-12-01",
        now_iso="2026-12-01T08:00:00Z",
        timezone=TZ,
        budget_minutes=60,
        candidates=(project_task, due_review),
        directives=(dir_tomorrow,),
    )
    dec_d1 = decide_learning_action(snap_d1, TurnInput(intent=parse_turn_intent(None)))
    assert dec_d1.primary.kind == "review_due"
    assert dec_d1.constraints.active_directive_ids == ()

    # Day 2 (effective_date): directive wins over ordinary due_review!
    snap_d2 = LearningWorldSnapshot(
        scope=ScopeRef(user_id=1, scope_kind="goal", goal_id=1, material_ids=(11,)),
        local_date="2026-12-02",
        now_iso="2026-12-02T08:00:00Z",
        timezone=TZ,
        budget_minutes=60,
        candidates=(project_task, due_review),
        directives=(dir_tomorrow,),
    )
    dec_d2 = decide_learning_action(snap_d2, TurnInput(intent=parse_turn_intent(None)))
    assert dec_d2.primary.task_id == 42
    assert dec_d2.reason_code == "user_directive_preferred"
    assert dec_d2.constraints.active_directive_ids == ("dir-1",)

    # Day 2 with ready blocking formal retest: ready formal retest still beats non-blocking prefer_next.
    snap_d2_retest = LearningWorldSnapshot(
        scope=ScopeRef(user_id=1, scope_kind="goal", goal_id=1, material_ids=(11,)),
        local_date="2026-12-02",
        now_iso="2026-12-02T08:00:00Z",
        timezone=TZ,
        budget_minutes=60,
        candidates=(retest, project_task, due_review),
        directives=(dir_tomorrow,),
    )
    dec_d2_retest = decide_learning_action(snap_d2_retest, TurnInput(intent=parse_turn_intent(None)))
    assert dec_d2_retest.primary.kind == "take_retest"

    # Day 3 (after expires_date): expired directive never rolls forward!
    snap_d3 = LearningWorldSnapshot(
        scope=ScopeRef(user_id=1, scope_kind="goal", goal_id=1, material_ids=(11,)),
        local_date="2026-12-03",
        now_iso="2026-12-03T08:00:00Z",
        timezone=TZ,
        budget_minutes=60,
        candidates=(project_task, due_review),
        directives=(dir_tomorrow,),
    )
    dec_d3 = decide_learning_action(snap_d3, TurnInput(intent=parse_turn_intent(None)))
    assert dec_d3.primary.kind == "review_due"
    assert dec_d3.constraints.active_directive_ids == ()


# ---------------------------------------------------------------------------
# 5. C03 (F3) & C14: Time-Before-Retest (0, 1, 2, 3, 10 min) + Micro Safety
# ---------------------------------------------------------------------------


def test_c03_time_before_retest_0_1_2_3_10_minutes():
    retest = _retest_candidate(min_minutes=3, estimated_minutes=3)
    micro = _micro_recall_candidate(min_minutes=1, estimated_minutes=1)
    snap = LearningWorldSnapshot(
        scope=ScopeRef(user_id=1, scope_kind="goal", goal_id=1, material_ids=(11,)),
        local_date=TODAY,
        now_iso=NOW_ISO,
        timezone=TZ,
        budget_minutes=60,
        candidates=(retest,),
        micro_candidates=(micro,),
        active_goal_has_blocking=True,
    )

    # 0 min -> pause, NEVER schedules quiz/retest.
    dec_0 = decide_learning_action(snap, TurnInput(intent=parse_turn_intent("我只剩0分钟")))
    assert dec_0.primary.kind == "pause"
    assert dec_0.lesson.move == "pause"
    assert dec_0.lesson.questions == 0
    assert dec_0.lesson.estimated_minutes == 0
    assert dec_0.primary.retest_id is None
    assert dec_0.deferred is True
    assert dec_0.verification.mode == "none"

    # 3 min & 10 min -> formal retest selected cleanly.
    dec_3 = decide_learning_action(snap, TurnInput(intent=parse_turn_intent("只有3分钟，接着学")))
    dec_10 = decide_learning_action(snap, TurnInput(intent=parse_turn_intent("我只有十分钟，接着学")))
    for dec in (dec_3, dec_10):
        assert dec.primary.kind == "take_retest"
        assert dec.primary.retest_id == 100
        assert dec.lesson.move == "independent_check"
        assert dec.lesson.questions == 1
        assert dec.lesson.help_level == "none"
        assert dec.lesson.estimated_minutes == 3
        assert dec.verification.mode == "verifiable"
        assert dec.deferred is False

    # 1 min & 2 min -> exclude formal retest (insufficient_time), pick safe micro with distinct action_id!
    for phrase, expected_mins in (("就一分钟，接着学", 1), ("我只有两分钟，接着学", 1)):
        dec_short = decide_learning_action(snap, TurnInput(intent=parse_turn_intent(phrase)))
        assert dec_short.primary.is_micro is True
        assert dec_short.primary.retest_id is None
        assert dec_short.action_id != dec_10.action_id
        assert dec_short.action_id.startswith("micro-")
        assert dec_short.verification.mode == "practice_only"
        assert dec_short.verification.grants_verified_pass is False
        assert "retest:100" in dec_short.verification.reserved_question_ids
        assert dec_short.lesson.estimated_minutes == expected_mins
        assert dec_short.deferred is False
        assert any(e.action_id == "cand-retest-1" and e.reason == "insufficient_time" for e in dec_short.excluded_reasons)


def test_c03_c14_no_spoiler_and_no_safe_micro_material_never_fabricates_test():
    retest = _retest_candidate(min_minutes=3, estimated_minutes=3)
    spoiler_micro = _micro_recall_candidate(action_id="micro-spoiler", spoiler_risk=True)
    retest_as_micro = _micro_recall_candidate(action_id="micro-fake-retest", is_formal_retest=True)
    unsafe_micro = _micro_recall_candidate(action_id="micro-unsafe", is_micro_safe=False)

    snap_unsafe = LearningWorldSnapshot(
        scope=ScopeRef(user_id=1, scope_kind="goal", goal_id=1, material_ids=(11,)),
        local_date=TODAY,
        now_iso=NOW_ISO,
        timezone=TZ,
        budget_minutes=60,
        candidates=(retest,),
        micro_candidates=(spoiler_micro, retest_as_micro, unsafe_micro),
        active_goal_has_blocking=True,
    )
    dec = decide_learning_action(snap_unsafe, TurnInput(intent=parse_turn_intent("我只有两分钟，接着学")))
    assert dec.primary.kind == "pause"
    assert dec.lesson.move == "pause"
    assert dec.lesson.questions == 0
    assert dec.lesson.estimated_minutes == 0
    assert dec.verification.mode == "none"
    assert dec.reason_code == "no_safe_micro_material"
    assert dec.deferred is True
    excl = {e.action_id: e.reason for e in dec.excluded_reasons}
    assert excl["cand-retest-1"] == "insufficient_time"
    assert excl["micro-spoiler"] == "spoiler_risk"
    assert excl["micro-fake-retest"] == "formal_retest_not_micro_safe"
    assert excl["micro-unsafe"] == "not_micro_safe"

    # Opt-out micro also pauses cleanly instead of forcing micro or retest.
    snap_opt_out = LearningWorldSnapshot(
        scope=ScopeRef(user_id=1, scope_kind="goal", goal_id=1, material_ids=(11,)),
        local_date=TODAY,
        now_iso=NOW_ISO,
        timezone=TZ,
        budget_minutes=60,
        candidates=(retest,),
        micro_candidates=(_micro_recall_candidate(),),
        opt_out_micro=True,
    )
    dec_opt_out = decide_learning_action(snap_opt_out, TurnInput(intent=parse_turn_intent("我只有两分钟，接着学")))
    assert dec_opt_out.primary.kind == "pause"
    assert dec_opt_out.reason_code == "no_safe_micro_material"


def test_review_reserve_never_double_deducts_or_swallows_explicit_time():
    # Budget is 10, review reserve is 10.
    # Selecting a ready formal retest (3 min) MUST NOT deduct review reserve from itself!
    retest = _retest_candidate(min_minutes=3, estimated_minutes=3)
    snap_retest = LearningWorldSnapshot(
        scope=ScopeRef(user_id=1, scope_kind="goal", goal_id=1, material_ids=(11,)),
        local_date=TODAY,
        now_iso=NOW_ISO,
        timezone=TZ,
        budget_minutes=10,
        review_reserve_minutes=10,
        candidates=(retest,),
    )
    dec_r = decide_learning_action(snap_retest, TurnInput(intent=parse_turn_intent(None)))
    assert dec_r.primary.kind == "take_retest"
    assert dec_r.lesson.estimated_minutes == 3

    # Non-review task with explicit user time "我只有十分钟，接着学": soft reserve cannot swallow all 10 min!
    task = ActionCandidate(
        action_id="cand-task-1",
        kind="continue_task",
        priority_tier="P2",
        title="推进章节",
        route="/practice/1",
        min_minutes=5,
        estimated_minutes=10,
        goal_id=1,
        task_id=1,
    )
    snap_task = LearningWorldSnapshot(
        scope=ScopeRef(user_id=1, scope_kind="goal", goal_id=1, material_ids=(11,)),
        local_date=TODAY,
        now_iso=NOW_ISO,
        timezone=TZ,
        budget_minutes=10,
        review_reserve_minutes=10,
        candidates=(task,),
    )
    dec_t = decide_learning_action(snap_task, TurnInput(intent=parse_turn_intent("我只有十分钟，接着学")))
    assert dec_t.primary.kind == "continue_task"
    assert dec_t.lesson.estimated_minutes == 10


# ---------------------------------------------------------------------------
# 6. C04 (F4) & C05: Unrelated Topic Override, Stop, Direct Answer, Synonyms
# ---------------------------------------------------------------------------


def test_c04_unrelated_explicit_topic_never_leaks_python_retest():
    python_retest = _retest_candidate()
    snap = LearningWorldSnapshot(
        scope=ScopeRef(user_id=1, scope_kind="goal", goal_id=1, material_ids=(11,)),
        local_date=TODAY,
        now_iso=NOW_ISO,
        timezone=TZ,
        budget_minutes=60,
        candidates=(python_retest,),
        active_goal_has_blocking=True,
    )

    # Compound: 10 min + French pronunciation (with quiz allowed -> 1 question).
    dec_fr = decide_learning_action(
        snap,
        TurnInput(intent=parse_turn_intent("我只有十分钟，今天先讲法语发音"), channel="coach"),
    )
    assert dec_fr.primary.kind == "explicit_topic"
    assert dec_fr.primary.title == "法语发音"
    assert dec_fr.primary.goal_id is None
    assert dec_fr.primary.retest_id is None
    assert "retest" not in dec_fr.primary.route
    assert dec_fr.scope.goal_id is None
    assert dec_fr.lesson.move == "worked_example"
    assert dec_fr.lesson.questions == 1
    assert dec_fr.lesson.estimated_minutes == 10
    assert dec_fr.verification.mode == "practice_only"
    assert dec_fr.primary.metadata.get("mutates_long_term_goal") is False

    # Compound: 10 min + direct French + no quiz -> questions == 0, answer_directly move.
    dec_fr_noq = decide_learning_action(
        snap,
        TurnInput(intent=parse_turn_intent("只有十分钟，直接讲法语，不要考我"), channel="coach"),
    )
    assert dec_fr_noq.primary.kind == "explicit_topic"
    assert dec_fr_noq.primary.title == "法语"
    assert dec_fr_noq.primary.goal_id is None
    assert dec_fr_noq.primary.retest_id is None
    assert dec_fr_noq.lesson.move == "answer_directly"
    assert dec_fr_noq.lesson.questions == 0
    assert dec_fr_noq.lesson.estimated_minutes == 10
    assert dec_fr_noq.verification.mode == "practice_only"

    # Quoted translation: "翻译'我只有两分钟'" -> direct_answer, 0 questions, available_minutes=None.
    dec_quote = decide_learning_action(
        snap,
        TurnInput(intent=parse_turn_intent("翻译'我只有两分钟'"), channel="coach"),
    )
    assert dec_quote.primary.kind == "answer_directly"
    assert dec_quote.lesson.move == "answer_directly"
    assert dec_quote.lesson.questions == 0
    assert dec_quote.constraints.available_minutes is None
    assert dec_quote.verification.mode == "none"
    assert dec_quote.primary.retest_id is None

    # Next turn resuming still gets unchanged Python retest (long-term goal untouched).
    dec_next = decide_learning_action(snap, TurnInput(intent=parse_turn_intent("接着学"), channel="coach"))
    assert dec_next.primary.kind == "take_retest"
    assert dec_next.primary.retest_id == 100


def test_c05_resume_synonyms_and_stop_direct_answer_decisions():
    retest = _retest_candidate()
    snap = LearningWorldSnapshot(
        scope=ScopeRef(user_id=1, scope_kind="goal", goal_id=1, material_ids=(11,)),
        local_date=TODAY,
        now_iso=NOW_ISO,
        timezone=TZ,
        budget_minutes=60,
        candidates=(retest,),
    )
    d1 = decide_learning_action(snap, TurnInput(intent=parse_turn_intent("继续学习")))
    d2 = decide_learning_action(snap, TurnInput(intent=parse_turn_intent("接着学")))
    d3 = decide_learning_action(snap, TurnInput(intent=parse_turn_intent("继续上次")))
    assert d1.action_id == d2.action_id == d3.action_id
    assert d1.decision_version == d2.decision_version == d3.decision_version
    assert d1.lesson == d2.lesson == d3.lesson
    assert d1.primary == d2.primary == d3.primary

    d_stop = decide_learning_action(snap, TurnInput(intent=parse_turn_intent("先停")))
    assert d_stop.primary.kind == "pause"
    assert d_stop.lesson.move == "pause"
    assert d_stop.lesson.questions == 0
    assert d_stop.lesson.estimated_minutes == 0
    assert d_stop.primary.route == ""
    assert d_stop.primary.retest_id is None

    d_direct = decide_learning_action(snap, TurnInput(intent=parse_turn_intent("只要答案")))
    assert d_direct.primary.kind == "answer_directly"
    assert d_direct.lesson.move == "answer_directly"
    assert d_direct.lesson.questions == 0
    assert d_direct.verification.mode == "none"
    assert d_direct.primary.retest_id is None


# ---------------------------------------------------------------------------
# 7. C06: Cross-Channel Determinism & Multi-Surface Projections
# ---------------------------------------------------------------------------


def test_c06_cross_channel_determinism_and_projections():
    retest = _retest_candidate()
    snap = LearningWorldSnapshot(
        scope=ScopeRef(user_id=1, scope_kind="goal", goal_id=1, material_ids=(11,)),
        local_date=TODAY,
        now_iso=NOW_ISO,
        timezone=TZ,
        budget_minutes=60,
        candidates=(retest,),
    )
    intent = parse_turn_intent(None)
    decisions = {
        ch: decide_learning_action(snap, TurnInput(intent=intent, channel=ch))
        for ch in ("today", "coach", "handoff", "mcp", "plans")
    }
    action_ids = {d.action_id for d in decisions.values()}
    versions = {d.decision_version for d in decisions.values()}
    assert len(action_ids) == 1
    assert len(versions) == 1

    # Changing copy (title/reason) does NOT alter action_id (Runbook 1.2).
    retest_reworded = _retest_candidate(title="换一句文案", reason="不同的解释文本")
    snap_reworded = LearningWorldSnapshot(
        scope=snap.scope,
        local_date=TODAY,
        now_iso=NOW_ISO,
        timezone=TZ,
        budget_minutes=60,
        candidates=(retest_reworded,),
    )
    dec_reworded = decide_learning_action(snap_reworded, TurnInput(intent=intent, channel="today"))
    assert dec_reworded.action_id == decisions["today"].action_id

    # Projections stay aligned; restricted MCP trims route without swapping action_id or target.
    base = decisions["today"]
    pf = project_primary_focus(base)
    sc = project_session_context(base)
    tp = project_today_primary_action(base, counts={"due_retests": 1, "total_due": 1})
    mcp_full = project_mcp_brief(base, due_count=1, time_zone=TZ, allow_routes=True)
    mcp_trimmed = project_mcp_brief(base, due_count=1, time_zone=TZ, allow_routes=False)

    assert pf["action_id"] == sc["action_id"] == tp["primary_action"]["meta"]["action_id"] == mcp_full["action_id"] == mcp_trimmed["action_id"]
    assert pf["decision_version"] == sc["decision_version"] == mcp_trimmed["decision_version"]
    assert sc["teaching_move"]["move"] == "independent_check"
    assert mcp_full["primary_focus"]["route"] != ""
    assert mcp_trimmed["primary_focus"]["route"] == ""
    assert mcp_trimmed["primary_focus"]["retest_id"] == 100
    assert base.to_dict()["action_id"] == base.action_id


# ---------------------------------------------------------------------------
# 8. C07: Ephemeral Tired State
# ---------------------------------------------------------------------------


def test_c07_ephemeral_tired_state_and_immediate_recovery():
    retest = _retest_candidate()
    familiar_ch = ActionCandidate(
        action_id="cand-familiar",
        kind="continue_chapter",
        priority_tier="P2",
        title="复习熟悉的检索例子",
        route="/conversations/50",
        min_minutes=2,
        estimated_minutes=15,
        goal_id=1,
        material_id=11,
        concept_id=501,
        concept_name="精确匹配",
    )
    snap = LearningWorldSnapshot(
        scope=ScopeRef(user_id=1, scope_kind="goal", goal_id=1, material_ids=(11,)),
        local_date=TODAY,
        now_iso=NOW_ISO,
        timezone=TZ,
        budget_minutes=60,
        candidates=(retest, familiar_ch),
    )

    # Turn 1: "累了但想学" -> lighter example, 0 questions, excludes formal retest for this turn only.
    d_tired = decide_learning_action(snap, TurnInput(intent=parse_turn_intent("累了但想学")))
    assert d_tired.constraints.tired is True
    assert d_tired.primary.kind == "continue_chapter"
    assert d_tired.lesson.move == "short_example"
    assert d_tired.lesson.questions == 0
    assert d_tired.lesson.estimated_minutes <= 5
    assert any(e.action_id == "cand-retest-1" and e.reason == "user_tired" for e in d_tired.excluded_reasons)

    # Turn 2: "可以深入" -> immediately restores formal check & depth!
    d_deep = decide_learning_action(snap, TurnInput(intent=parse_turn_intent("可以深入")))
    assert d_deep.constraints.tired is False
    assert d_deep.primary.kind == "take_retest"
    assert d_deep.lesson.move == "independent_check"
    assert d_deep.lesson.questions == 1

    # Next day with no fatigue utterance -> zero persistent tired flag.
    snap_next = LearningWorldSnapshot(
        scope=snap.scope,
        local_date="2026-12-02",
        now_iso="2026-12-02T08:00:00Z",
        timezone=TZ,
        budget_minutes=60,
        candidates=(retest, familiar_ch),
    )
    d_next = decide_learning_action(snap_next, TurnInput(intent=parse_turn_intent(None)))
    assert d_next.constraints.tired is False
    assert d_next.primary.kind == "take_retest"


# ---------------------------------------------------------------------------
# 9. C08: Excluded Action ("换一个"), Invalidation, Skip Review, Protection
# ---------------------------------------------------------------------------


def test_c08_excluded_action_invalidation_skip_review_and_protection():
    task1 = ActionCandidate(
        action_id="cand-task-1",
        kind="continue_task",
        priority_tier="P2",
        title="任务一",
        route="/practice/1",
        min_minutes=5,
        estimated_minutes=15,
        goal_id=1,
        task_id=1,
    )
    task2 = ActionCandidate(
        action_id="cand-task-2",
        kind="continue_task",
        priority_tier="P2",
        title="任务二",
        route="/practice/2",
        min_minutes=5,
        estimated_minutes=15,
        goal_id=1,
        task_id=2,
    )
    due_rev = ActionCandidate(
        action_id="cand-rev-1",
        kind="review_due",
        priority_tier="P2",
        title="到期复习卡片",
        route="/review?id=1",
        min_minutes=2,
        estimated_minutes=3,
        goal_id=1,
        material_id=11,
        is_due_review=True,
    )
    snap = LearningWorldSnapshot(
        scope=ScopeRef(user_id=1, scope_kind="goal", goal_id=1, material_ids=(11,)),
        local_date=TODAY,
        now_iso=NOW_ISO,
        timezone=TZ,
        budget_minutes=60,
        candidates=(task1, task2, due_rev),
    )

    first = decide_learning_action(snap, TurnInput(intent=parse_turn_intent(None)))
    assert first.primary.task_id in (1, 2)

    # "换一个" excludes first decision's action_id -> picks the other task!
    second = decide_learning_action(
        snap,
        TurnInput(intent=parse_turn_intent("换一个", excluded_action_ids=(first.action_id,))),
    )
    assert second.action_id != first.action_id
    assert second.primary.task_id != first.primary.task_id
    assert any(e.reason == "excluded_for_turn" for e in second.excluded_reasons)

    # When zero alternatives remain for soft "换一个", falls back gracefully.
    solo_snap = LearningWorldSnapshot(
        scope=snap.scope,
        local_date=TODAY,
        now_iso=NOW_ISO,
        timezone=TZ,
        budget_minutes=60,
        candidates=(task1,),
    )
    solo_first = decide_learning_action(solo_snap, TurnInput(intent=parse_turn_intent(None)))
    solo_swap = decide_learning_action(
        solo_snap,
        TurnInput(intent=parse_turn_intent("换一个", excluded_action_ids=(solo_first.action_id,))),
    )
    assert solo_swap.action_id == solo_first.action_id
    assert solo_swap.reason_code == "no_alternative_fallback"

    # Completed or retracted item is HARD-excluded and never resurrected.
    completed_task = ActionCandidate(
        action_id="cand-done",
        kind="continue_task",
        priority_tier="P2",
        title="已完成任务",
        route="/practice/99",
        goal_id=1,
        task_id=99,
        metadata={"is_completed": True},
    )
    snap_done = LearningWorldSnapshot(
        scope=snap.scope,
        local_date=TODAY,
        now_iso=NOW_ISO,
        timezone=TZ,
        budget_minutes=60,
        candidates=(completed_task,),
    )
    dec_done = decide_learning_action(snap_done, TurnInput(intent=parse_turn_intent(None)))
    assert dec_done.primary.task_id is None
    assert any(e.action_id == "cand-done" and e.reason == "already_completed" for e in dec_done.excluded_reasons)

    # "今天先不复习" excludes due_review and selects non-review task.
    snap_rev_only = LearningWorldSnapshot(
        scope=snap.scope,
        local_date=TODAY,
        now_iso=NOW_ISO,
        timezone=TZ,
        budget_minutes=60,
        candidates=(due_rev, task1),
    )
    dec_no_rev = decide_learning_action(snap_rev_only, TurnInput(intent=parse_turn_intent("今天先不复习")))
    assert dec_no_rev.primary.task_id == 1
    assert any(e.action_id == "cand-rev-1" and e.reason == "skip_review_today" for e in dec_no_rev.excluded_reasons)

    # ProtectionState preserves ongoing main thread and sets allow_interruption=False.
    ongoing = ActionCandidate(
        action_id="cand-conv-55",
        kind="continue_chapter",
        priority_tier="P3",
        title="注意力机制推导",
        route="/conversations/55",
        min_minutes=5,
        estimated_minutes=15,
        goal_id=1,
        conversation_id=55,
        concept_id=88,
        concept_name="注意力机制",
    )
    protected_snap = LearningWorldSnapshot(
        scope=snap.scope,
        local_date=TODAY,
        now_iso=NOW_ISO,
        timezone=TZ,
        budget_minutes=60,
        candidates=(_retest_candidate(), ongoing),
        protection=ProtectionState(
            is_protected=True,
            reason="pomodoro_running",
            active_topic="注意力机制",
            active_conversation_id=55,
            active_concept_id=88,
        ),
    )
    dec_prot = decide_learning_action(protected_snap, TurnInput(intent=parse_turn_intent("继续")))
    assert dec_prot.primary.conversation_id == 55
    assert dec_prot.allow_interruption is False
    assert dec_prot.lesson.protected is True
    assert dec_prot.reason_code == "protected_main_thread"


# ---------------------------------------------------------------------------
# 10. F8 / D06-D07 / C23-C24: L1 Textbook Evidence Teaching Move Progression
# ---------------------------------------------------------------------------


def test_f8_l1_textbook_evidence_drives_teaching_move_without_inflating_verified():
    def run_turn(evidence: EvidenceSummary | None):
        snap = LearningWorldSnapshot(
            scope=ScopeRef(user_id=1, scope_kind="goal", goal_id=1, material_ids=(11,)),
            local_date=TODAY,
            now_iso=NOW_ISO,
            timezone=TZ,
            budget_minutes=60,
            evidence_by_concept=(evidence,) if evidence is not None else (),
        )
        return decide_learning_action(snap, TurnInput(intent=parse_turn_intent("解释点积"), channel="coach"))

    # Round 0: no evidence -> worked_example.
    r0 = run_turn(EvidenceSummary(concept_id=701, concept_name="点积"))
    assert r0.lesson.move == "worked_example"
    assert r0.lesson.questions == 1
    assert r0.lesson.evidence_tier == "none"
    assert r0.verification.mode == "practice_only"
    assert r0.verification.grants_verified_pass is False

    # Round 1: 1 L1 contradiction -> contrastive_examples (still practice_only!).
    r1 = run_turn(
        EvidenceSummary(
            concept_id=701,
            concept_name="点积",
            l1_recent_contradictions=1,
            basis_event_id="evt-l1-1",
        )
    )
    assert r1.lesson.move == "contrastive_examples"
    assert r1.lesson.evidence_tier == "L1"
    assert r1.lesson.basis_event_id == "evt-l1-1"
    assert r1.verification.mode == "practice_only"
    assert r1.verification.grants_verified_pass is False

    # Round 2: 2 same-concept L1 contradictions -> prerequisite_probe (still practice_only!).
    r2 = run_turn(
        EvidenceSummary(
            concept_id=701,
            concept_name="点积",
            l1_recent_contradictions=2,
            basis_event_id="evt-l1-2",
        )
    )
    assert r2.lesson.move == "prerequisite_probe"
    assert r2.lesson.evidence_tier == "L1"
    assert r2.verification.mode == "practice_only"

    # C23: if prerequisite was already independently verified passed, switch hypothesis to contrastive_examples!
    r2_prereq_ok = run_turn(
        EvidenceSummary(
            concept_id=701,
            concept_name="点积",
            l1_recent_contradictions=2,
            prereq_verified_passed=True,
            basis_event_id="evt-l1-2b",
        )
    )
    assert r2_prereq_ok.lesson.move == "contrastive_examples"

    # Round 3: L1 covered with missing boundary facet -> fade_support targeting missing boundary.
    r3 = run_turn(
        EvidenceSummary(
            concept_id=701,
            concept_name="点积",
            l1_recent_contradictions=0,
            l1_recent_covered=1,
            l1_missing_facets=("正交向量点积为零的几何边界",),
            basis_event_id="evt-l1-3",
        )
    )
    assert r3.lesson.move == "fade_support"
    assert r3.lesson.evidence_tier == "L1"
    assert r3.lesson.missing_facets == ("正交向量点积为零的几何边界",)
    assert r3.lesson.questions == 1
    assert r3.verification.mode == "practice_only"

    # C24: already clearly demonstrated in current unit with no missing facets -> questions == 0!
    r_done = run_turn(
        EvidenceSummary(
            concept_id=701,
            concept_name="点积",
            l1_recent_covered=1,
            has_current_unit_output=True,
            basis_event_id="evt-l1-4",
        )
    )
    assert r_done.lesson.move == "fade_support"
    assert r_done.lesson.questions == 0

    # D07: newer L2 verified pass overrides older L1 contradiction.
    r_l2_newer = run_turn(
        EvidenceSummary(
            concept_id=701,
            concept_name="点积",
            verified_passes=1,
            latest_verified_status="passed",
            latest_verified_source="outcome_retest",
            latest_verified_is_newer_than_l1=True,
            l1_recent_contradictions=1,
            basis_event_id="evt-l2-9",
        )
    )
    assert r_l2_newer.lesson.move == "spaced_transfer"
    assert r_l2_newer.lesson.evidence_tier == "L2"


def test_resolve_teaching_move_direct_helper_contracts():
    intent = TurnIntent(intent="resume", allow_questions=1)
    l2_fail_2 = EvidenceSummary(
        verified_failures=2,
        verified_failure_streak=2,
        latest_verified_status="failed",
        concept_id=10,
        concept_name="闭包",
        basis_event_id=99,
    )
    spec = resolve_teaching_move(
        primary_kind="continue_task",
        intent=intent,
        evidence=l2_fail_2,
        estimated_minutes=10,
    )
    assert spec.move == "prerequisite_probe"
    assert spec.evidence_tier == "L2"
    assert spec.concept_id == 10
    assert spec.basis_event_id == 99
    assert spec.questions == 1


def test_additional_adversarial_intent_and_kernel_edge_cases():
    # Direct-explain with recipient ("直接给我讲法语") vs direct-answer ("直接给我答案").
    p_explain = parse_turn_intent("直接给我讲法语，不要考我")
    assert p_explain.intent == "explicit_topic"
    assert p_explain.explicit_topic == "法语"
    assert p_explain.no_quiz is True
    assert p_explain.allow_questions == 0

    p_ans = parse_turn_intent("直接给我答案")
    assert p_ans.intent == "direct_answer"
    assert p_ans.allow_questions == 0

    for text in (
        "请帮我把“我只有两分钟”翻译成英文",
        "把 'I only have 2 minutes' 翻译成中文",
        "“我只有两分钟”怎么翻译",
    ):
        pt = parse_turn_intent(text)
        assert pt.intent == "direct_answer", text
        assert pt.available_minutes is None, text
        assert pt.allow_questions == 0, text

    # 2 min + no_quiz + resume -> excludes formal retest, picks micro as short_example with 0 questions.
    retest = _retest_candidate(min_minutes=3, estimated_minutes=3)
    micro = _micro_recall_candidate(min_minutes=1, estimated_minutes=1)
    snap = LearningWorldSnapshot(
        scope=ScopeRef(user_id=1, scope_kind="goal", goal_id=1, material_ids=(11,)),
        local_date=TODAY,
        now_iso=NOW_ISO,
        timezone=TZ,
        budget_minutes=60,
        candidates=(retest,),
        micro_candidates=(micro,),
    )
    dec_noq_micro = decide_learning_action(snap, TurnInput(intent=parse_turn_intent("就两分钟，别考我，接着学")))
    assert dec_noq_micro.primary.is_micro is True
    assert dec_noq_micro.lesson.move == "short_example"
    assert dec_noq_micro.lesson.questions == 0
    assert dec_noq_micro.verification.mode == "practice_only"

    # avoid(chapter=3) directive excludes chapter 3 cleanly and selects chapter 4.
    ch3 = ActionCandidate(
        action_id="cand-ch-3",
        kind="start_chapter",
        title="第三章",
        route="/?material_id=11&chapter_id=3",
        goal_id=1,
        material_id=11,
        chapter_id=3,
    )
    ch4 = ActionCandidate(
        action_id="cand-ch-4",
        kind="start_chapter",
        title="第四章",
        route="/?material_id=11&chapter_id=4",
        goal_id=1,
        material_id=11,
        chapter_id=4,
    )
    avoid_ch3 = DirectiveConstraint(
        directive_id="dir-avoid-ch3",
        kind="avoid",
        target_kind="chapter",
        target_id=3,
        target_label="第三章",
        effective_date=TODAY,
        expires_date=TODAY,
        active=True,
    )
    snap_ch = LearningWorldSnapshot(
        scope=ScopeRef(user_id=1, scope_kind="goal", goal_id=1, material_ids=(11,)),
        local_date=TODAY,
        now_iso=NOW_ISO,
        timezone=TZ,
        budget_minutes=60,
        candidates=(ch3, ch4),
        directives=(avoid_ch3,),
    )
    dec_ch = decide_learning_action(snap_ch, TurnInput(intent=parse_turn_intent(None)))
    assert dec_ch.primary.chapter_id == 4
    assert any(e.action_id == "cand-ch-3" and e.reason == "avoided_by_directive" for e in dec_ch.excluded_reasons)

    # ProtectionState is immediately overridden by explicit user topic switch.
    prot_snap = LearningWorldSnapshot(
        scope=ScopeRef(user_id=1, scope_kind="goal", goal_id=1, material_ids=(11,)),
        local_date=TODAY,
        now_iso=NOW_ISO,
        timezone=TZ,
        budget_minutes=60,
        candidates=(retest,),
        protection=ProtectionState(is_protected=True, reason="pomodoro_running", active_conversation_id=55),
    )
    dec_switch = decide_learning_action(
        prot_snap,
        TurnInput(intent=parse_turn_intent("我只有十分钟，今天先讲法语发音")),
    )
    assert dec_switch.primary.kind == "explicit_topic"
    assert dec_switch.primary.title == "法语发音"
    assert dec_switch.lesson.protected is False

    # Not-unlocked formal retest is excluded cleanly.
    locked_retest = _retest_candidate(metadata={"is_unlocked": False})
    snap_locked = LearningWorldSnapshot(
        scope=ScopeRef(user_id=1, scope_kind="goal", goal_id=1, material_ids=(11,)),
        local_date=TODAY,
        now_iso=NOW_ISO,
        timezone=TZ,
        budget_minutes=60,
        candidates=(locked_retest, ch4),
    )
    dec_locked = decide_learning_action(snap_locked, TurnInput(intent=parse_turn_intent(None)))
    assert dec_locked.primary.chapter_id == 4
    assert any(e.reason == "not_unlocked" for e in dec_locked.excluded_reasons)

    # Local-day expiry calculation across timezones (zero implicit clock) & empty account fallback.
    empty_shanghai = LearningWorldSnapshot(
        scope=ScopeRef(user_id=1, scope_kind="account", material_ids=None),
        local_date="2026-12-01",
        now_iso="2026-12-01T08:30:00Z",
        timezone="Asia/Shanghai",
    )
    dec_sh = decide_learning_action(empty_shanghai, TurnInput(intent=parse_turn_intent(None)))
    assert dec_sh.primary.kind == "clarify_goal"
    assert dec_sh.expires_at == "2026-12-01T16:00:00Z"

    empty_ny = LearningWorldSnapshot(
        scope=ScopeRef(user_id=1, scope_kind="account", material_ids=None),
        local_date="2026-12-01",
        now_iso="2026-12-01T08:30:00Z",
        timezone="America/New_York",
    )
    dec_ny = decide_learning_action(empty_ny, TurnInput(intent=parse_turn_intent(None)))
    assert dec_ny.expires_at == "2026-12-02T05:00:00Z"

    # P1 internal ordering: review_failed_retest > complete_remediation > take_retest.
    failed_r = ActionCandidate(
        action_id="cand-failed",
        kind="review_failed_retest",
        priority_tier="P1",
        title="回看复测错因",
        route="/practice/10?evaluation=1",
        goal_id=1,
        task_id=10,
        retest_id=101,
        is_blocking=True,
    )
    remed = ActionCandidate(
        action_id="cand-remed",
        kind="complete_remediation",
        priority_tier="P1",
        title="完成补学",
        route="/practice/12",
        goal_id=1,
        task_id=12,
        retest_id=102,
        is_blocking=True,
    )
    snap_p1 = LearningWorldSnapshot(
        scope=ScopeRef(user_id=1, scope_kind="goal", goal_id=1, material_ids=(11,)),
        local_date=TODAY,
        now_iso=NOW_ISO,
        timezone=TZ,
        budget_minutes=60,
        candidates=(retest, remed, failed_r),
    )
    dec_p1 = decide_learning_action(snap_p1, TurnInput(intent=parse_turn_intent(None)))
    assert dec_p1.primary.kind == "review_failed_retest"
    assert dec_p1.lesson.move == "contrastive_examples"
    assert dec_p1.verification.mode == "pending_verification"

