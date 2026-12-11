"""Grounding, idle execution, invalidation and reversible memory-tier contracts."""
import json
import tempfile
import unittest
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models
from app.ai.base import AIProvider
from app.config import settings
from app.database import Base
from app.models.agent import AgentJob
from app.models.chat import ChatConversation, ChatTurn
from app.models.coach import CoachPreference
from app.models.learning_event import LearningEvent
from app.models.notification import UserNotification
from app.models.pomodoro import Pomodoro
from app.models.session import StudySession
from app.models.understanding import UnderstandingPreference, BehavioralHypothesis, HypothesisRevision
from app.models.user import User
from app.schemas.understanding import Candidate, CandidateBatch, HypothesisReview
from app.services.experience_service import refresh_experiences, fingerprint
from app.services.hypothesis_service import grounded, save_candidates, review_hypothesis
from app.services.memory_consolidation_service import schedule_consolidation_once, is_idle
from app.services.memory_retention_service import project_experience
from app.services.understanding_context_service import understanding_context
from app.services.understanding_runtime import run_understanding_once
from app.utils.utc import utc_now_db


class RuleProvider(AIProvider):
    def __init__(self, callback=None):
        super().__init__('test', 'memory-rule-test', max_output_tokens=1000)
        self.callback = callback
        self.calls = 0

    async def chat(self, messages, system_prompt=None, temperature=0.1):
        self.calls += 1
        data = json.loads(messages[0]['content'])
        row = data['experiences'][0]
        if self.callback:
            await self.callback()
        self.record_last_usage(input_tokens=100, output_tokens=60)
        return json.dumps({'candidates': [{
            'statement': '矩阵乘法任务中先画图可能有帮助', 'context': '仅限这类已记录任务',
            'support': [{'id': row['id'], 'version': row['version'], 'quote': 'completed'}],
            'unknowns': ['没有验证因果，其他情境未知'], 'next_signal': '后续同类任务结果',
            'experience_rule': {'when': '矩阵乘法学习', 'attempted_action': '先画图',
                'observed_result': '记录为完成', 'core': {
                    'id': row['id'], 'version': row['version'], 'quote': '先画图'},
                'reported_feelings': [{'field': 'note', 'evidence': {
                    'id': row['id'], 'version': row['version'], 'quote': '我感觉很轻松'}}]}}]})

    async def chat_stream(self, *args, **kwargs):
        yield ''


class MemoryConsolidationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.engine = create_async_engine(f'sqlite+aiosqlite:///{Path(self.temp.name) / "memory.db"}')
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.factory = async_sessionmaker(self.engine, expire_on_commit=False)
        self.now = utc_now_db()
        self.flags = patch.multiple(settings, MEMORY_CONSOLIDATION_ENABLED=True,
            MEMORY_CONSOLIDATION_IDLE_SECONDS=1800, MEMORY_CONSOLIDATION_INTERVAL_SECONDS=43200,
            MEMORY_TIERS_ENABLED=True, UNDERSTANDING_ENABLED=True,
            MEMORY_SEMANTIC_ENABLED=False)
        self.flags.start()
        async with self.factory() as db:
            users = [User(username=n, email=n+'@test.invalid', hashed_password='x') for n in ['owner', 'other']]
            db.add_all(users)
            await db.flush()
            self.uid, self.other = [u.id for u in users]
            db.add_all([CoachPreference(user_id=self.uid, time_zone='UTC'),
                UnderstandingPreference(user_id=self.uid, analysis_enabled=True, consume_enabled=True)])
            await db.commit()

    async def asyncTearDown(self):
        self.flags.stop()
        await self.engine.dispose()
        self.temp.cleanup()

    async def seed(self, days=4):
        at = self.now - timedelta(days=days)
        async with self.factory() as db:
            p = Pomodoro(user_id=self.uid, time_basis='utc', record_origin='recorded',
                started_at=at-timedelta(minutes=25), ended_at=at, created_at=at,
                duration=25, planned_duration=25, actual_duration=25, completed=True,
                note='先画图理解矩阵乘法，我感觉很轻松')
            db.add(p)
            await db.flush()
            live, _ = await refresh_experiences(db, self.uid, now=self.now)
            await db.commit()
            self.pomo_id = p.id
            self.source = live[0]
            return live

    def candidate(self):
        ref = {'id': self.source.id, 'version': self.source.source_version, 'quote': 'completed'}
        return Candidate(statement='矩阵乘法任务中先画图可能有帮助', context='仅限这类已记录任务',
            support=[ref], unknowns=['其他情境未知'], next_signal='后续同类任务结果',
            experience_rule={'when': '矩阵乘法学习', 'attempted_action': '先画图',
                'observed_result': '记录为完成', 'core': {**ref, 'quote': '先画图'},
                'reported_feelings': [{'field': 'note', 'evidence': {**ref, 'quote': '我感觉很轻松'}}]})

    async def propose(self):
        live = await self.seed()
        async with self.factory() as db:
            result = await save_candidates(db, self.uid, CandidateBatch(candidates=[self.candidate()]),
                live, cutoff=self.now, model='test')
            await db.commit()
            return result['accepted'][0]

    async def test_rule_grounding_rejects_inferred_feelings_hidden_and_stale_sources(self):
        await self.seed()
        good = self.candidate()
        grounded(good, {self.source.id: self.source})
        for field, value, error in [
            ('quote', '我很焦虑', 'rule_quote_not_in_source'),
            ('version', 'stale', 'rule_reference_not_declared'),
            ('id', 'hidden-source', 'rule_reference_not_declared')]:
            with self.subTest(field=field):
                candidate = good.model_copy(deep=True)
                setattr(candidate.experience_rule.reported_feelings[0].evidence, field, value)
                with self.assertRaisesRegex(ValueError, error):
                    grounded(candidate, {self.source.id: self.source})
        candidate = good.model_copy(deep=True)
        candidate.experience_rule.reported_feelings[0].field = 'text'
        with self.assertRaisesRegex(ValueError, 'feeling_requires_original_user_quote'):
            grounded(candidate, {self.source.id: self.source})
        old = good.model_copy(deep=True)
        old.support[0].version = 'stale'
        with self.assertRaisesRegex(ValueError, 'ungrounded_or_stale_reference'):
            grounded(old, {self.source.id: self.source})

    async def test_legacy_candidate_contract_and_versioned_rule(self):
        ident = await self.propose()
        legacy = self.candidate().model_dump()
        legacy.pop('experience_rule')
        self.assertIsNone(Candidate.model_validate(legacy).experience_rule)
        async with self.factory() as db:
            row = await db.get(BehavioralHypothesis, ident)
            self.assertEqual(row.details['epistemic_type'], 'conditional_experience_rule')
            revision = await db.scalar(select(HypothesisRevision).where(HypothesisRevision.hypothesis_id == ident))
            self.assertEqual(revision.snapshot['details']['experience_rule']['core']['quote'], '先画图')
            context = await understanding_context(db, self.uid, '矩阵乘法')
            rule = context['hypotheses'][0]['details']['experience_rule']
            self.assertEqual(rule['reported_feelings'][0]['evidence']['quote'], '我感觉很轻松')
            self.assertFalse(context['hypotheses'][0]['derived_memory']['confirmed_fact'])

    async def test_source_edit_and_deletion_invalidate_rules_without_worker(self):
        await self.propose()
        async with self.factory() as db:
            p = await db.get(Pomodoro, self.pomo_id)
            p.note = '后来发现这个方法不适用'
            await db.commit()
            context = await understanding_context(db, self.uid, '矩阵乘法')
            self.assertEqual(context['hypotheses'], [])
            await db.delete(p)
            await db.commit()
            context = await understanding_context(db, self.uid, '矩阵乘法')
            self.assertEqual(context['hypotheses'], [])

    async def test_user_correction_supersedes_rule_and_records_revision(self):
        ident = await self.propose()
        async with self.factory() as db:
            h = await db.get(BehavioralHypothesis, ident)
            await review_hypothesis(db, self.uid, ident, HypothesisReview(
                version=h.version, action='correct', correction='这次轻松是因为题目简单'))
            await db.commit()
            context = await understanding_context(db, self.uid, '矩阵乘法')
            self.assertEqual(context['hypotheses'], [])
            self.assertEqual(context['user_corrections'][0]['text'], '这次轻松是因为题目简单')
            self.assertEqual(await db.scalar(select(func.count()).select_from(HypothesisRevision)
                .where(HypothesisRevision.hypothesis_id == ident)), 2)

    async def test_disabled_and_empty_history_never_schedule(self):
        with patch.object(settings, 'MEMORY_CONSOLIDATION_ENABLED', False):
            self.assertEqual((await schedule_consolidation_once(None))['scheduled'], 0)
        self.assertEqual((await schedule_consolidation_once(self.factory))['scheduled'], 0)

    async def test_idle_schedule_executes_once_is_silent_and_deduplicates_unchanged_evidence(self):
        await self.seed()
        first = await schedule_consolidation_once(self.factory)
        self.assertEqual(first['scheduled'], 1)
        self.assertEqual((await schedule_consolidation_once(self.factory))['scheduled'], 0)
        provider = RuleProvider()
        with patch('app.services.understanding_runtime.load_understanding_provider', return_value=provider):
            self.assertEqual(await run_understanding_once(self.factory), 1)
        async with self.factory() as db:
            job = await db.scalar(select(AgentJob).where(AgentJob.task == 'consolidate'))
            self.assertEqual(job.status, 'completed', job.result)
            self.assertEqual(len(job.result['accepted']), 1)
            self.assertEqual(len(job.checkpoint['calls']), 1)
            self.assertEqual(await db.scalar(select(func.count()).select_from(UserNotification)), 0)
            job.created_at = self.now - timedelta(days=2)
            await db.commit()
        self.assertEqual(provider.calls, 1)
        self.assertEqual((await schedule_consolidation_once(self.factory))['scheduled'], 0)

    async def test_new_evidence_gets_new_run_after_interval_and_tenant_opt_in(self):
        await self.seed()
        self.assertEqual((await schedule_consolidation_once(self.factory))['scheduled'], 1)
        async with self.factory() as db:
            job = await db.scalar(select(AgentJob))
            job.status, job.created_at = 'completed', self.now - timedelta(days=2)
            p = await db.get(Pomodoro, self.pomo_id)
            p.note += '，有了新的补充'
            await db.commit()
        self.assertEqual((await schedule_consolidation_once(self.factory))['scheduled'], 1)
        async with self.factory() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(AgentJob).where(AgentJob.user_id == self.other)), 0)

    async def test_recent_record_chat_event_and_active_study_defer_schedule(self):
        await self.seed()
        async with self.factory() as db:
            p = await db.get(Pomodoro, self.pomo_id)
            p.created_at = self.now
            await db.commit()
        self.assertEqual((await schedule_consolidation_once(self.factory))['scheduled'], 0)
        async with self.factory() as db:
            p = await db.get(Pomodoro, self.pomo_id)
            p.created_at = self.now - timedelta(days=4)
            db.add(ChatConversation(user_id=self.uid, updated_at=self.now))
            await db.commit()
            self.assertFalse(await is_idle(db, self.uid))
            c = await db.scalar(select(ChatConversation))
            c.updated_at = self.now - timedelta(days=4)
            event = LearningEvent(user_id=self.uid, event_type='test', timestamp=self.now)
            db.add(event)
            await db.commit()
            self.assertFalse(await is_idle(db, self.uid))
            await db.delete(event)
            db.add(StudySession(user_id=self.uid, started_at=self.now))
            await db.commit()
            self.assertFalse(await is_idle(db, self.uid))

    async def test_inactive_user_and_streaming_turn_never_consolidate(self):
        await self.seed()
        async with self.factory() as db:
            turn = ChatTurn(id='turn', user_id=self.uid, request_hash='x', status='streaming', updated_at=self.now-timedelta(days=1))
            db.add(turn)
            await db.commit()
            self.assertTrue(await is_idle(db, self.uid))
            turn.updated_at = utc_now_db()
            await db.commit()
            self.assertFalse(await is_idle(db, self.uid))
            await db.delete(turn)
            user = await db.get(User, self.uid)
            user.is_active = False
            await db.commit()
        self.assertEqual((await schedule_consolidation_once(self.factory))['scheduled'], 0)

    async def test_activity_after_enqueue_pauses_without_model_or_attempt_penalty(self):
        await self.seed()
        await schedule_consolidation_once(self.factory)
        async with self.factory() as db:
            db.add(ChatConversation(user_id=self.uid, updated_at=utc_now_db()))
            await db.commit()
        with patch('app.services.understanding_runtime.load_understanding_provider') as load:
            await run_understanding_once(self.factory)
            load.assert_not_called()
        async with self.factory() as db:
            job = await db.scalar(select(AgentJob))
            self.assertEqual((job.status, job.attempt_count), ('pending', 0))
            self.assertEqual(job.result['error'], 'understanding_consolidation_user_active')

    async def test_new_activity_during_model_prevents_publication(self):
        await self.seed()
        await schedule_consolidation_once(self.factory)
        async def became_active():
            async with self.factory() as db:
                db.add(ChatConversation(user_id=self.uid, updated_at=utc_now_db()))
                await db.commit()
        provider = RuleProvider(became_active)
        with patch('app.services.understanding_runtime.load_understanding_provider', return_value=provider):
            await run_understanding_once(self.factory)
        async with self.factory() as db:
            job = await db.scalar(select(AgentJob))
            self.assertEqual(job.status, 'pending')
            self.assertEqual(await db.scalar(select(func.count()).select_from(BehavioralHypothesis)), 0)
            self.assertEqual(len(job.checkpoint['calls']), 1)

    async def test_source_change_after_enqueue_cancels_stale_job_before_provider(self):
        await self.seed()
        await schedule_consolidation_once(self.factory)
        async with self.factory() as db:
            p = await db.get(Pomodoro, self.pomo_id)
            p.note += '补充反例'
            await db.commit()
        with patch('app.services.understanding_runtime.load_understanding_provider') as load:
            await run_understanding_once(self.factory)
            load.assert_not_called()
        async with self.factory() as db:
            job = await db.scalar(select(AgentJob))
            self.assertEqual(job.status, 'cancelled')
            self.assertEqual(job.result['error'], 'understanding_consolidation_sources_changed')

    async def test_tiers_reach_real_context_and_explicit_recall_expands_cold_text(self):
        await self.seed(days=200)
        async with self.factory() as db:
            p = await db.get(Pomodoro, self.pomo_id)
            p.note += '补充细节' * 600
            await db.flush()
            live, _ = await refresh_experiences(db, self.uid, now=self.now)
            self.source = live[0]
            candidate = self.candidate()
            await save_candidates(db, self.uid, CandidateBatch(candidates=[candidate]),
                live, cutoff=self.now, model='test')
            original = deepcopy(self.source.payload)
            await db.commit()
            context = await understanding_context(db, self.uid, '矩阵乘法')
            item = context['continuous_memory']['experiences'][0]
            self.assertEqual(item['retention']['tier'], 'cold')
            self.assertLessEqual(len(item['note']), 240)
            self.assertEqual(item['retention']['core_quotes'], ['先画图'])
            expanded = await understanding_context(db, self.uid, '回顾矩阵乘法的细节')
            self.assertGreater(len(expanded['continuous_memory']['experiences'][0]['note']), 240)
            self.assertEqual(self.source.payload, original)

    async def test_consolidation_cannot_bypass_existing_daily_token_budget(self):
        await self.seed()
        await schedule_consolidation_once(self.factory)
        provider = RuleProvider()
        with patch.object(settings, 'UNDERSTANDING_DAILY_TOKENS', 1024), patch(
            'app.services.understanding_runtime.load_understanding_provider', return_value=provider):
            await run_understanding_once(self.factory)
        self.assertEqual(provider.calls, 0)
        async with self.factory() as db:
            job = await db.scalar(select(AgentJob))
            self.assertEqual(job.status, 'failed')
            self.assertEqual(job.result['error'], 'understanding_call_exceeds_daily_budget')

    async def test_scheduler_failure_does_not_block_existing_queue(self):
        from app.services.agent_job_recovery_service import AgentJobRecoveryWorker
        worker = AgentJobRecoveryWorker(self.factory)
        with patch('app.services.memory_consolidation_service.schedule_consolidation_once',
                   side_effect=RuntimeError('test scheduling failure')), patch(
            'app.services.understanding_runtime.run_understanding_once') as run:
            await worker.run_once()
            await worker.stop()
            run.assert_awaited_once_with(self.factory)

    async def test_opt_out_after_enqueue_cancels_before_provider(self):
        await self.seed()
        await schedule_consolidation_once(self.factory)
        async with self.factory() as db:
            pref = await db.get(UnderstandingPreference, self.uid)
            pref.analysis_enabled, pref.graph_enabled, pref.revision = False, True, pref.revision + 1
            await db.commit()
        with patch('app.services.understanding_runtime.load_understanding_provider') as load:
            await run_understanding_once(self.factory)
            load.assert_not_called()
        async with self.factory() as db:
            job = await db.scalar(select(AgentJob))
            self.assertEqual(job.status, 'cancelled')


class MemoryTierTests(unittest.TestCase):
    def test_tiers_preserve_outcome_provenance_and_expand_history(self):
        now = utc_now_db()
        for days, tier, cap in [(1, 'hot', 5000), (20, 'warm', 700), (200, 'cold', 240)]:
            with self.subTest(tier=tier):
                item = {'id': 'source', 'version': 'original', 'kind': 'pomodoro',
                    'recorded_at': (now-timedelta(days=days)).isoformat(),
                    'note': '原文' * 2000, 'outcome': 'interrupted', 'stop_reason': 'fatigue',
                    'time_zone': 'UTC', 'quality_flags': ['self_report']}
                original = deepcopy(item)
                digest = fingerprint(item)
                view = project_experience(item, now=now, core_quotes=['真实核心片段'])
                self.assertEqual(view['retention']['tier'], tier)
                self.assertLessEqual(len(view['note']), cap)
                self.assertEqual(view['outcome'], 'interrupted')
                self.assertEqual(view['stop_reason'], 'fatigue')
                self.assertEqual(view['version'], 'original')
                self.assertEqual(item, original)
                self.assertEqual(fingerprint(item), digest)
                expanded = project_experience(item, now=now, query='回顾之前的具体细节')
                self.assertEqual(expanded['note'], item['note'])
                self.assertTrue(expanded['retention']['original_available'])

    def test_unknown_dates_unresolved_and_protected_records_stay_detailed(self):
        now = utc_now_db()
        for item, protected in [
            ({'text': '内容' * 1000}, False),
            ({'text': '内容' * 1000, 'recorded_at': 'invalid'}, False),
            ({'text': '内容' * 1000, 'recorded_at': '2020-01-01', 'outcome': 'pending'}, False),
            ({'text': '内容' * 1000, 'recorded_at': '2020-01-01'}, True)]:
            with self.subTest(item=item.get('recorded_at'), protected=protected):
                view = project_experience(item, now=now, protected=protected)
                self.assertEqual(view['retention']['tier'], 'hot')
                self.assertEqual(view['text'], item['text'])
