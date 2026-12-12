"""Real chat entry points, bounded Tier 3 and event replay (no network)."""
import json
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.models.chat import ChatConversation
from app.models.learning_event import LearningEvent
from app.routers.chat import ChatRequest, _ChatPromptParts, assemble_chat_prompt_with_budget, chat_send, chat_send_sync
from app.services.context_builder import ContextBuilder
from app.services.g7_chat_service import prepare_feedback, record_chat_receipt, turn_metadata
from app.services.coach_learning_service import build_teaching_feedback_loop_report
from app.services.learning_event_service import record_learning_event
from app.services.teaching_feedback_loop_service import pair_execution_receipts
from app.utils.utc import utc_now_db
from scripts.coach_persona_eval_context import evaluation_account
from test_g2_prompt_assembler_chat import _RecordingStreamProvider, _make_sync_provider, _sample_session_context
from test_g7_metacognition_and_metrics import _posttest, _receipt
from test_external_connector_migration import isolated_database_url, migrated_database, migrated_database_url  # noqa: F401
from test_first_party_outcome_loop import BASE, bank, clock, finish_remediation, site  # noqa: F401


def test_unverified_replies_and_assisted_checks_do_not_earn_credit():
    r = _receipt('r')
    for receipt, posttest in (
        (replace(r, question_displayed=False, execution_evidence_verified=None), _posttest('p')),
        (r, _posttest('p', is_independent=False)),
        (r, _posttest('p', hint_exposure='light')),
        (replace(r, answer_revealed_before_attempt=True), _posttest('p')),
        (r, _posttest('p', goal_id=None)),
    ):
        assert not pair_execution_receipts([receipt], [posttest]).attributions
    report = pair_execution_receipts([r], [_posttest('hard', difficulty_band='hard'),
                                           _posttest('easy', offset_hours=25)])
    assert not report.attributions


def test_record_practice_policy_survives_final_prompt_verification():
    ctx = _sample_session_context(move='worked_example')
    parts = _ChatPromptParts(chat_mode='coach', message='继续', session_context=ctx, practice_instructions='enabled')
    prompt, _, diag = assemble_chat_prompt_with_budget(
        parts=parts, context_builder=ContextBuilder(), provider=_make_sync_provider(),
        current_message={'role': 'user', 'content': '继续'}, supports_tools=True,
        enabled_tool_names=['record_practice_result'])
    assert not diag['degraded_to_safe_fallback']
    assert 'record_practice_result' in prompt and 'hint_exposure' not in prompt


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['stream', 'cancel', 'truncated', 'sync'])
async def test_terminal_chat_receipt_and_budget_are_content_free(mode):
    ctx = _sample_session_context(move='contrastive_examples')
    ctx['teaching_move'].update(concept_id=42, basis_event_id=5, private='private-material')
    ctx['classroom_review'] = {'candidate': 'private-server-only', 'unit_id': 'private-unit', 'timing': 'later'}
    provider = (_make_sync_provider(reply='private-reply') if mode == 'sync' else
                _RecordingStreamProvider(chunks=['private-reply']))
    provider.last_response_truncated = mode == 'truncated'
    async with evaluation_account('zh-CN', 'kind-mentor', 'fixture') as (db, uid):
        body = ChatRequest(message='private-question', chat_mode='coach')
        with (
            patch('app.database.async_session_maker', async_sessionmaker(db.bind, expire_on_commit=False)),
            patch('app.routers.chat.AIProviderFactory.create_provider', AsyncMock(return_value=provider)),
            patch('app.routers.chat.build_learning_session_context', AsyncMock(return_value=ctx)),
            patch('app.routers.chat.detect_progress_feedback', AsyncMock(return_value=None)),
        ):
            if mode == 'sync':
                for _ in range(2):
                    await chat_send_sync(body, db, SimpleNamespace(id=uid))
                assert 'private-server-only' not in provider.chat.call_args.kwargs['system_prompt']
            else:
                response = await chat_send(body, db, SimpleNamespace(id=uid))
                async for frame in response.body_iterator:
                    assert 'private-server-only' not in frame
                    if mode == 'cancel' and 'private-reply' in frame:
                        await response.body_iterator.aclose()
                        break
                assert 'private-server-only' not in provider.captured_system_prompt
        rows = (await db.scalars(select(LearningEvent).where(LearningEvent.event_type.in_(
            ['teaching.execution.receipt', 'prompt.context_budget.evaluated'])))).all()
        assert len(rows) == 2
        events = {e.event_type: e.event_data for e in rows}
        assert 'private-' not in json.dumps(events)
        receipt = events['teaching.execution.receipt']
        assert receipt['reply_completed'] == (mode in ('stream', 'sync'))
        assert receipt['stream_interrupted'] == (mode in ('cancel', 'truncated'))
        assert not receipt['execution_evidence_verified']
        assert receipt['action_id'] == 'act-g2-001' and receipt['basis_event_id'] == 5
        report = await build_teaching_feedback_loop_report(db, uid)
        assert report['pairing']['stages']['planned_only' if receipt['reply_completed'] else 'interrupted']['count'] == 1


@pytest.mark.asyncio
async def test_genuine_output_difference_reaches_model_once_and_only_in_scope():
    async with evaluation_account('zh-CN', 'kind-mentor', 'fixture') as (db, uid):
        ctx = _sample_session_context(move='worked_example')
        ctx['teaching_move'].update(concept_id=42)
        for index, labels in enumerate([['读取'], ['读取', '更新一致性'], ['其他目标']]):
            await record_learning_event(db, uid, 'practice.answered', source='coach_chat',
                goal_id=11 if index < 2 else 22, occurred_at=utc_now_db() - timedelta(hours=4-index),
                payload={'concept_id': 42, 'attempt_id': f'a{index}', 'user_answer': 'private-output',
                         'hint_exposure': 'none', 'criterion_version': 'v1', 'durable_diagnostic_allowed': True,
                         'rubric_points': [{'label': label, 'status': 'covered', 'source_ref': 'ref',
                                            'counts_as_understood': True} for label in labels]})
        await db.commit()
        provider = _make_sync_provider()
        with (patch('app.routers.chat.AIProviderFactory.create_provider', AsyncMock(return_value=provider)),
              patch('app.routers.chat.build_learning_session_context', AsyncMock(return_value=ctx))):
            for first in [True, False]:
                await chat_send_sync(ChatRequest(message='继续学', chat_mode='coach'), db, SimpleNamespace(id=uid))
                prompt = provider.chat.call_args.kwargs['system_prompt']
                assert ('更新一致性' in prompt) == first
                assert '其他目标' not in prompt and 'private-output' not in prompt


@pytest.mark.asyncio
async def test_comparable_trial_is_optional_bounded_and_revocable():
    async with evaluation_account('zh-CN', 'kind-mentor', 'fixture') as (db, uid):
        ctx = _sample_session_context(move='worked_example')
        ctx['teaching_move'].update(concept_id=42, difficulty_band='medium', hint_exposure='none',
                                    task_type='discrimination')
        for cid in (1, 2):
            common = dict(capability_id=cid, difficulty_band='medium', hint_exposure='none')
            await record_learning_event(db, uid, 'teaching.execution.receipt', source='coach_chat', goal_id=11,
                occurred_at=utc_now_db() - timedelta(days=3), payload={**common, 'task_type': 'discrimination',
                    'strategy': 'contrastive_examples', 'reply_completed': True, 'question_displayed': True,
                    'learner_attempted': True})
            await record_learning_event(db, uid, 'teaching.posttest.verified', source='outcome', goal_id=11,
                occurred_at=utc_now_db() - timedelta(days=1), payload={**common, 'passed': True,
                    'subsequent_event_id': f'post-{cid}'})
        turn = turn_metadata(ctx, '继续')
        queries = []
        def capture(_conn, _cursor, sql, *_args):
            queries.append(sql)
        event.listen(db.bind.sync_engine, 'before_cursor_execute', capture)
        try:
            await prepare_feedback(db, uid, turn, move='worked_example', message='继续')
            await prepare_feedback(db, uid, turn_metadata(ctx, '先给示范'), move='worked_example', message='先给示范')
            await prepare_feedback(db, uid, turn_metadata(ctx, '继续'), move='independent_check', message='继续')
        finally:
            event.remove(db.bind.sync_engine, 'before_cursor_execute', capture)
        assert len(queries) == 1 and 'LIMIT' in queries[0] and 'event_type' in queries[0]
        assert '仅本次' in turn.prompt and '撤销' in turn.prompt
        parts = _ChatPromptParts(chat_mode='coach', message='继续', session_context=ctx, g7_turn=turn)
        kwargs = dict(parts=parts, context_builder=ContextBuilder(), provider=_make_sync_provider(),
                      current_message={'role': 'user', 'content': '继续'})
        full, _, diag = assemble_chat_prompt_with_budget(**kwargs)
        assert turn.prompt in full
        small, _, tight = assemble_chat_prompt_with_budget(**kwargs, token_budget_override=diag['estimated_tokens']-20)
        assert 'g7_feedback' in tight['dropped_fragments'] and '仅本次' not in small
        assert 'move_policy' in tight['included_fragments']
        await record_learning_event(db, uid, 'teaching.evidence.revoked', source='coach_chat',
                                    payload={'subsequent_event_id': 'post-2'})
        turn = turn_metadata(ctx, '继续')
        await prepare_feedback(db, uid, turn, move='worked_example', message='继续')
        assert not turn.prompt


@pytest.mark.asyncio
async def test_real_classroom_item_and_later_independent_retest_pair_once(site, bank, clock):
    from app.services.chat_question_sets import (SubmitQuestionSetRequest, create_submittable_question_set,
                                                  submit_question_set_answers)
    async with site.sessions() as db:
        conversation = ChatConversation(user_id=1, title='G7')
        db.add(conversation)
        await db.flush()
        created = await create_submittable_question_set(db, 1, conversation.id, title='练习', questions=[{
            'id': 1, 'text': "int('abc') 会抛出哪一种异常？", 'format': 'single_choice',
            'options': ['A. TypeError', 'B. ValueError'],
            'binding': {'kind': 'formal_outcome', 'goal_id': bank.goal_id, 'task_id': bank.task_id,
                        'question_id': bank.initial_id, 'hint_exposure': 'none'},
        }])
        await db.commit()
        created.pop('block')
        request = SubmitQuestionSetRequest(**created, items=[{'question_id': 1, 'attempt_id': str(uuid4()),
                                                              'answer_text': 'A', 'hint_exposure': 'none'}])
        await submit_question_set_answers(db, 1, request)
        await submit_question_set_answers(db, 1, request)
        original = await db.scalar(select(LearningEvent).where(LearningEvent.event_type == 'outcome.objective_assessed'))
        report = await build_teaching_feedback_loop_report(db, 1)
        assert report['pairing']['stages']['attempted_no_posttest']['count'] == 1
        assert not report['pairing']['attributions']
    plan = await site.remediate(original.event_data['evaluation_id'])
    await finish_remediation(site, plan)
    clock.advance(3)
    result = await site.request('POST', f"{BASE}/retests/{plan['retest']['id']}/answer",
                                json={'answer_text': 'TypeError', 'without_hints': True})
    assert result.status_code == 200, result.text
    async with site.sessions() as db:
        report = await build_teaching_feedback_loop_report(db, 1, now=clock.now())
        attrs = report['pairing']['attributions']
        assert len(attrs) == 1 and attrs[0]['passed'] is True and attrs[0]['strategy'] == 'question_set'
        assert attrs[0]['outcome_type'] == 'independent_retest'


@pytest.mark.asyncio
async def test_cold_start_final_assembly_and_own_chapter_interaction():
    from app.services.north_star_metrics_service import build_cold_start_diagnostics

    async with evaluation_account('zh-CN', 'kind-mentor', 'fixture') as (db, uid):
        ctx = _sample_session_context(move='worked_example')
        ctx['teaching_move'].update(concept_id=12, evidence_tier='L1')
        first = turn_metadata(ctx, '学习')
        diag = dict(teaching_move='worked_example', included_fragments=['move_policy', 'chapter_focus'],
                    context_version='ctx1', decision_version='dec-001', trims=[
                        dict(field='g7_feedback', tier=3, status='dropped', budget_layer='model_total')])
        await record_learning_event(db, uid, 'material.readable', source='materials', material_id=71)
        await record_chat_receipt(db, uid, turn_id=str(uuid4()), conversation_id=77, turn=first,
            diag=diag, model='mock', completed=True, entry='coach_chat', opening_chapter=(71, 1))
        row = await record_learning_event(db, uid, 'practice.answered', source='coach_chat', goal_id=11,
            payload=dict(concept_id=12, durable_diagnostic_allowed=True, hint_exposure='none', attempt_id='a1'))
        ctx['teaching_move'].update(basis_event_id=row['id'], move='contrastive_examples')
        second = turn_metadata(ctx, '继续')
        await prepare_feedback(db, uid, second, move='contrastive_examples', message='继续')
        await record_chat_receipt(db, uid, turn_id=str(uuid4()), conversation_id=77, turn=second,
            diag={**diag, 'teaching_move': 'contrastive_examples'}, model='mock', completed=True, entry='coach_chat')
        signals = (await build_cold_start_diagnostics(db, uid, now=utc_now_db()+timedelta(minutes=1)))['signals']
        assert signals['g3_first_lesson']['interactive_within_3m_count'] == 1
        assert signals['g2_open_answer_l1']['changed_as_expected_count'] == 1
        assert not (await build_teaching_feedback_loop_report(db, uid))['pairing']['attributions']


@pytest.mark.asyncio
async def test_committed_practice_is_distinct_from_planned_contrast_and_undoable():
    async with evaluation_account('zh-CN', 'kind-mentor', 'fixture') as (db, uid):
        ctx = _sample_session_context(move='contrastive_examples')
        ctx['teaching_move'].update(concept_id=42, difficulty_band='medium')
        turn_id = str(uuid4())
        practice = await record_learning_event(db, uid, 'practice.answered', source='coach_chat', goal_id=11,
            session_id=turn_id, payload=dict(conversation_id=77, turn_id=turn_id, concept_id=42,
                question_message_id=4, user_message_id=5, attempt_id='a', hint_exposure='none',
                user_answer='private-answer', verdict='wrong'))
        await record_chat_receipt(db, uid, turn_id=turn_id, conversation_id=77, turn=turn_metadata(ctx, '继续'),
            diag={'teaching_move': 'contrastive_examples', 'included_fragments': ['move_policy']},
            model='mock', completed=True, entry='coach_chat', tools={'record_practice_result'})
        await record_learning_event(db, uid, 'ai.question.asked', source='event_tracker',
            dedupe_key=f'chat-turn:77:{turn_id}', payload={'teaching_move': ctx['teaching_move']})
        await record_learning_event(db, uid, 'teaching.posttest.verified', source='outcome', goal_id=11,
            payload=dict(capability_id=42, difficulty_band='medium', passed=False, hint_exposure='none'))
        report = await build_teaching_feedback_loop_report(db, uid)
        assert list(report['pairing']['strategy_outcomes']) == ['practice_feedback']
        assert not report['pairing']['stages']['planned_only']['count']
        await record_learning_event(db, uid, 'practice.revoked', source='coach_chat', payload={'event_id': practice['id']})
        report = await build_teaching_feedback_loop_report(db, uid)
        assert not report['pairing']['attributions']
