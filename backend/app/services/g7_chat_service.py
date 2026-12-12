"""Optional, scoped teaching feedback for chat. No model calls or profile writes."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
import re

from sqlalchemy import select

from app.models.learning_event import LearningEvent
from app.services.coach_learning_service import build_teaching_feedback_loop_report
from app.services.g7_evidence_service import META, TEACHING, event_scope, load_evidence_window
from app.services.learning_event_service import record_learning_event
from app.services.prompt_assembler import MOVE_POLICY_MODULES, RESTRICTED_TOOL_MOVES
from app.services.teaching_feedback_loop_service import VALID_TASK_TYPES, evaluate_layer1_immediate_adjustment
from app.utils.prompt_safety import wrap_untrusted_context
from app.utils.utc import utc_now_db


@dataclass
class ChatTeachingTurn:
    scope: str
    goal_id: int | None
    concept_id: int | str | None
    basis_id: int | None
    task_type: str | None
    difficulty: str
    hint: str
    override: str
    prompt: str = ''
    evidence_key: str | None = None
    basis_strategy: str | None = None
    expected_strategy: str | None = None
    l1_opportunity: bool = False


_METHODS = {
    'worked_example': '先看示范', 'worked_example_first': '先看示范', 'explain_first': '先讲原理',
    'contrastive_examples': '用正反例辨析', 'try_first_then_example': '先试一步再看示范',
    'active_recall': '先自己回忆', 'fade_support': '只保留关键线索',
    'prerequisite_probe': '检查一个前置条件', 'spaced_transfer': '换情境应用',
    'question_set': '用一道相关题自测', 'practice_feedback': '针对实际作答逐点反馈',
}


def _token(value):
    return value if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_./:@#-]{1,128}', value) else None


def turn_metadata(context, message, *, conversation_id=None, material_id=None):
    context = context or {}
    move = context.get('teaching_move') or {}
    if not isinstance(move, dict):
        move = {'move': move}
    goal = (context.get('goal_summary') or {}).get('id')
    scope = (f'goal:{goal}' if goal else f'material:{material_id}' if material_id else
             f'conversation:{conversation_id}' if conversation_id else 'account')
    task = move.get('task_type') or context.get('task_type')
    if task not in VALID_TASK_TYPES:
        task = next((kind for kind, pattern in (
            ('derivation', r'推导|求证|derive\b'), ('discrimination', r'辨析|区分|区别|distinguish\b'),
            ('transfer', r'迁移|换个情境|transfer\b'), ('initial_learning', r'初学|入门|从头学'),
        ) if re.search(pattern, message, re.I)), None)
    if not task:
        task = {'contrastive_examples': 'discrimination', 'spaced_transfer': 'transfer',
                'worked_example': 'initial_learning'}.get(move.get('move'))
    cap = move.get('concept_id') or move.get('capability_id')
    basis = move.get('basis_event_id')
    return ChatTeachingTurn(
        scope, goal, cap if isinstance(cap, int) else _token(cap), basis if isinstance(basis, int) else None,
        task, _token(move.get('difficulty_band')) or 'unknown',
        _token(move.get('hint_exposure') or move.get('last_hint_exposure')) or 'unknown',
        evaluate_layer1_immediate_adjustment(user_override_text=message).action,
        expected_strategy=move.get('move') if move.get('evidence_tier') == 'L1' else None,
    )


async def prepare_feedback(db, user_id, turn, *, move, message):
    """One shared recent window; skip even that query for unrelated/restricted turns."""
    if (not turn.concept_id or turn.override != 'keep_current' or move in RESTRICTED_TOOL_MOVES
            or move in ('short_example', 'exploratory_discussion')):
        return
    from app.services.metacognitive_synthesis_service import build_g7_metacognitive_snapshot

    now = utc_now_db()
    window = await load_evidence_window(db, user_id, now - timedelta(days=28), now,
                                        types=META | TEACHING, scope_key=turn.scope, limit=192)
    if not window.rows or str(turn.basis_id) in window.revoked:
        return
    seen = set()
    for row in window.rows:
        p = row.event_data
        if row.event_type == 'teaching.execution.receipt' and str(row.id) not in window.revoked:
            if p.get('override') in ('opt_out_stopped', 'trial_revoked'):
                return
            if p.get('reply_completed'):
                seen.add(p.get('feedback_key'))
                if p.get('capability_id') == turn.concept_id and p.get('planned_in_prompt'):
                    turn.basis_strategy = p.get('planned_strategy')
        if row.id == turn.basis_id:
            basis = window.objectives.get(row.id, p)
            if str(basis.get('capability_id') or basis.get('concept_id')) == str(turn.concept_id):
                turn.difficulty = _token(basis.get('difficulty_band')) or turn.difficulty
                turn.hint = _token(basis.get('hint_exposure')) or turn.hint
                turn.l1_opportunity = row.event_type == 'practice.answered' and p.get('durable_diagnostic_allowed') is True
    snapshot = await build_g7_metacognitive_snapshot(
        db, user_id, now=now, current_task_capability_id=turn.concept_id,
        user_override_text=message, scope_key=turn.scope, evidence_window=window,
    )
    autonomy = snapshot['autonomy_progression']
    if autonomy['reflection_declined']:
        return
    mirror = snapshot['before_after_contrast']
    calibration = snapshot['calibration_gap']['suggestion']
    if mirror:
        refs = ('mirror', mirror['earlier_ref'], mirror['later_ref'])
        text = '仅在相关时用一句话指出这个具体变化，不作掌握判定。' + wrap_untrusted_context(
            '本人两次作答对比', mirror['sentence'][:180], source='learning_output')
    elif calibration:
        refs = ('calibration', *[r['pair_id'] for r in calibration['evidence_refs']])
        text = calibration['message']
    elif autonomy['coach_help_faded']:
        refs = ('autonomy', *autonomy['genuine_action_ids'])
        text = '学习者已自主选择验证方式，减少示范和重复追问，优先复核其验证依据。'
    elif turn.task_type and turn.difficulty != 'unknown' and turn.hint != 'unknown':
        report = await build_teaching_feedback_loop_report(
            db, user_id, now=now, evidence_window=window, task_type=turn.task_type,
            difficulty_band=turn.difficulty, hint_exposure=turn.hint, current_strategy=move,
            user_override_text=message,
        )
        trial = report['layer2_observation']['single_trial_suggestion']
        if not trial or trial['suggested_strategy'] not in _METHODS:
            return
        latest = max((a for a in report['pairing']['attributions']
                      if a['subsequent_event_id'] in trial['evidence_event_ids']),
                     key=lambda a: a['posttest_observed_at'], default=None)
        if not latest or not latest['passed']:
            return
        refs = ('trial', *sorted(trial['evidence_event_ids']))
        text = (f"同难度同帮助的{trial['comparable_sample_count']}次后测覆盖{trial['comparable_concepts_count']}个概念。"
                f"可提议仅本次试试「{_METHODS[trial['suggested_strategy']]}」，可随时撤销；不替用户决定，不宣称因果。")
    else:
        return
    key = sha256(repr(refs).encode()).hexdigest()[:32]
    if key not in seen:
        turn.evidence_key = key
        turn.prompt = '【可选教学观察】服从本轮指令和追问上限；用户拒绝即停，不要求反思。' + text


def _budget_diagnostics(diag):
    # Dynamic context sources can include IDs. Keep the field family only.
    result = []
    for item in diag.get('trims', []):
        layer = item.get('budget_layer')
        if layer not in ('model_total', 'local_session') or item.get('status') not in ('trimmed', 'dropped'):
            continue
        name = _token(str(item.get('field', '')).split(':')[0])
        if name:
            result.append({'field': name, 'status': item['status'], 'layer': layer, 'tier': item['tier']})
    return result


async def _verified_execution(db, user_id, turn_id, conv_id, tools):
    if not conv_id:
        return {}
    if 'record_practice_result' in tools:
        rows = (await db.scalars(select(LearningEvent).where(
            LearningEvent.user_id == user_id, LearningEvent.event_type == 'practice.answered',
            LearningEvent.source == 'coach_chat', LearningEvent.session_id == turn_id,
        ).limit(2))).all()
        if len(rows) == 1:
            row = rows[0]
            p = row.event_data or {}
            if (not p.get('revoked') and p.get('turn_id') == turn_id and p.get('conversation_id') == conv_id
                    and p.get('question_message_id') and p.get('user_message_id') and p.get('attempt_id')
                    and p.get('user_answer') and p.get('verdict')):
                return dict(strategy='practice_feedback', question_displayed=True, learner_attempted=True,
                            execution_evidence_verified=True, attempt_event_id=row.id, goal_id=row.goal_id,
                            scope_key=event_scope(row), capability_id=p.get('concept_id'),
                            hint_exposure=_token(p.get('hint_exposure')) or 'unknown',
                            answer_revealed_before_attempt=bool(p.get('answer_revealed_before_attempt')))
    # Tool success only creates a card. Its actual display and attempt are
    # independently recorded per question by chat_question_sets.
    return {}


async def record_chat_receipt(db, user_id, *, turn_id, conversation_id, turn, diag, model,
                              completed, entry, tools=(), opening_chapter=None):
    """Only allow-listed IDs, categories and counts. Never pass the prompt, answer or tool data."""
    key = f'chat-turn:{conversation_id}:{turn_id}'
    move = diag.get('teaching_move')
    included = diag.get('included_fragments', ())
    planned = 'move_policy' in included and move in MOVE_POLICY_MODULES
    proof = await _verified_execution(db, user_id, turn_id, conversation_id, tools) if completed else {}
    same = (proof.get('scope_key', turn.scope) == turn.scope
            and proof.get('capability_id', turn.concept_id) == turn.concept_id)
    receipt = dict(
        receipt_id=key, turn_id=turn_id, conversation_id=conversation_id, entry=entry,
        decision_id=_token(diag.get('decision_id')) or turn_id,
        decision_version=_token(diag.get('decision_version')) or _token(diag.get('context_version')) or 'chat-v1.2',
        context_version=_token(diag.get('context_version')),
        action_id=_token(diag.get('action_id')) or key, scope_key=turn.scope,
        basis_event_id=turn.basis_id if same else None, capability_id=turn.concept_id,
        task_type=turn.task_type if same else None, difficulty_band=turn.difficulty if same else 'unknown',
        hint_exposure='unknown', planned_in_prompt=planned, planned_strategy=move if planned else None,
        strategy=move if planned else 'unknown', reply_completed=completed, stream_interrupted=not completed,
        question_displayed=False, learner_attempted=False, execution_evidence_verified=False,
        override=turn.override, feedback_key=turn.evidence_key if 'g7_feedback' in included else None,
    )
    receipt.update(proof)
    goal_id = proof.get('goal_id', turn.goal_id)

    async def emit(kind, payload, dedupe=key):
        return await record_learning_event(db, user_id, kind, source='coach_chat', session_id=turn_id,
                                           goal_id=goal_id, dedupe_key=dedupe, payload=payload)

    await emit('teaching.execution.receipt', receipt)
    if diag.get('context_version'):
        await emit('prompt.context_budget.evaluated', dict(
            request_id=turn_id, entry=entry, model=_token(model) or 'unknown', diagnostics=_budget_diagnostics(diag),
            degraded_to_safe_fallback=bool(diag.get('degraded_to_safe_fallback')),
        ))
    # The first completed exchange in a chapter-bound conversation is an
    # interaction. An API lookup, click, or generated but interrupted opening is not.
    if (opening_chapter and completed and move != 'pause'
            and 'chapter_focus' in (*included, *diag.get('trimmed_fragments', ()))):
        material_id, chapter_id = opening_chapter
        await record_learning_event(db, user_id, 'first_lesson.interactive_started', source='coach_chat',
                                    material_id=material_id, chapter_id=chapter_id, session_id=turn_id,
                                    dedupe_key=f'first-interaction:{material_id}',
                                    payload=dict(entry=entry, interactive=True, conversation_id=conversation_id))
    if turn.l1_opportunity and turn.expected_strategy and same and completed:
        # G2 measures consumption by the next teaching decision only. An
        # included policy never grants G7 execution or outcome credit.
        status = None
        if not planned or turn.expected_strategy != move:
            status = 'signal_unconsumed'
        elif turn.basis_strategy:
            status = ('kept_unchanged_rationally' if turn.basis_strategy == move else 'changed_as_expected')
        if status:
            await emit('teaching.move.followthrough', dict(
                entry=entry, opportunity_id=str(turn.basis_id), basis_event_id=turn.basis_id,
                observation_stage='decision', followthrough_status=status), f'l1:{turn.basis_id}')
    if proof.get('attempt_event_id'):
        unit = f'conversation:{conversation_id}'
        await emit('classroom.unit.started', dict(entry=entry, unit_id=unit), unit)
        attempt = str(proof['attempt_event_id'])
        await emit('classroom.roundtrip.completed', dict(
            entry=entry, unit_id=unit, roundtrip_id=attempt, question_asked=True,
            learner_answered=True, feedback_delivered=True), f'practice:{attempt}')
