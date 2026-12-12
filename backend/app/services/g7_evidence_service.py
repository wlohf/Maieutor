"""Read the existing practice and objective ledgers, without creating shadow answers."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select, union_all

from app.models.learner_model import LearnerEvidence
from app.models.learning_event import LearningEvent
from app.models.question import Question


REVOKED = {'practice.revoked', 'teaching.evidence.revoked', 'evidence.revoked'}
TEACHING = {'teaching.execution.receipt', 'teaching.strategy.planned', 'teaching.posttest.verified',
            'ai.question.asked', 'classroom.question_set.submitted', 'outcome.objective_assessed'}
META = {'metacognition.calibration.pair', 'metacognition.autonomy.action',
        'metacognition.learner_output.snapshot'}


def event_scope(row: LearningEvent) -> str:
    data = row.event_data or {}
    goal = row.goal_id or data.get('goal_id')
    if goal:
        return f'goal:{goal}'
    if data.get('scope_key'):
        return str(data['scope_key'])
    for kind in ('material', 'chapter', 'conversation'):
        value = getattr(row, f'{kind}_id', None) or data.get(f'{kind}_id')
        if value:
            return f'{kind}:{value}'
    return 'account'


def event_goal(row: LearningEvent) -> int | None:
    """Old event envelopes sometimes carried only a canonical goal scope."""
    scope = event_scope(row)
    if scope.startswith('goal:') and scope[5:].isdigit():
        return int(scope[5:])
    return None


def revoked_ids(rows):
    ids = set()
    for row in rows:
        p = row.event_data or {}
        if row.event_type in REVOKED:
            keys = ('event_id', 'receipt_id', 'subsequent_event_id', 'target_event_id',
                    'attempt_id', 'pair_id', 'action_event_id', 'output_ref')
        elif p.get('revoked') is True:
            ids.add(str(row.id))
            keys = ('attempt_id', 'output_ref', 'pair_id', 'action_event_id')
        else:
            continue
        ids.update(str(p[k]) for k in keys if p.get(k) is not None)
    return ids


@dataclass(frozen=True)
class EvidenceWindow:
    rows: list[LearningEvent]
    revoked: set[str]
    objectives: dict[int, dict]


async def load_evidence_window(db, user_id: int, start: datetime, end: datetime, *,
                               types=TEACHING, scope_key=None, limit=None) -> EvidenceWindow:
    # The chat path shares a single bounded slice between both consumers. Filter
    # on the user/type/time index before loading JSON; no all-account history.
    kinds = types | REVOKED | {'practice.answered'}
    bounds = (LearningEvent.user_id == user_id, LearningEvent.timestamp.between(start, end))
    newest = (LearningEvent.timestamp.desc(), LearningEvent.id.desc())
    if limit:
        # An IN + global ORDER BY can sort the entire month before applying
        # LIMIT. Take an indexed prefix per type, then select the newest IDs.
        prefixes = []
        for kind in sorted(kinds):
            prefix = select(LearningEvent.id, LearningEvent.timestamp).where(
                *bounds, LearningEvent.event_type == kind,
            ).order_by(*newest).limit(limit).subquery()
            prefixes.append(select(prefix))
        recent = union_all(*prefixes).subquery()
        ids = select(recent.c.id).order_by(recent.c.timestamp.desc(), recent.c.id.desc()).limit(limit)
        query = select(LearningEvent).where(LearningEvent.user_id == user_id, LearningEvent.id.in_(ids))
    else:
        query = select(LearningEvent).where(*bounds, LearningEvent.event_type.in_(kinds))
    query = query.order_by(*newest)
    rows = [r for r in reversed((await db.scalars(query)).all()) if isinstance(r.event_data, dict)]
    revoked = revoked_ids(rows)
    if scope_key is not None:
        rows = [r for r in rows if event_scope(r) == scope_key]
    objectives = {r.id: r for r in rows if r.event_type == 'outcome.objective_assessed'
                  and r.source == 'first_party_outcome'}
    verified = {}
    if objectives:
        # The event can be ID-only. The direct projection is produced AFTER
        # ownership, scoring and no-hint validation by project_objective_outcome.
        qid = LearnerEvidence.payload['question_ref']['question_id'].as_integer()
        facts = await db.execute(select(LearnerEvidence, Question.difficulty).outerjoin(
            Question, (Question.id == qid) & (Question.user_id == user_id),
        ).where(LearnerEvidence.user_id == user_id,
                LearnerEvidence.source_event_id.in_(objectives.keys()),
                LearnerEvidence.evidence_category == 'direct', LearnerEvidence.evidence_type == 'answer',
                LearnerEvidence.source_type.in_(('outcome_retest', 'output_evaluation'))))
        for fact, difficulty in facts:
            data = fact.payload or {}
            row = objectives[fact.source_event_id]
            p = row.event_data
            if (data.get('independent') is not True or data.get('hint_exposure') != 'none'
                    or p.get('hint_exposure', 'none') != 'none' or p.get('answer_revealed_before_attempt')
                    or data.get('hint_used') or data.get('revoked') or fact.score not in (0, 1)
                    or p.get('concept_ids') != [fact.concept_id]
                    or p.get('evaluation_id') != data.get('evaluation_id')
                    or p.get('retest_id') != data.get('retest_id')):
                continue
            band = {1: 'easy', 2: 'easy', 3: 'medium', 4: 'hard', 5: 'hard'}.get(difficulty)
            verified[row.id] = dict(capability_id=fact.concept_id, passed=fact.score == 1,
                                    difficulty_band=p.get('difficulty_band') or band or 'unknown',
                                    hint_exposure='none', is_independent=True, verifiable=True,
                                    outcome_type='independent_retest' if p.get('retest_id') else 'objective_answer')
    return EvidenceWindow(rows, revoked, verified)


def linked_attempts(window: EvidenceWindow) -> dict[tuple, dict]:
    """Join by persisted item / message identity, never by concept or proximity."""
    by_id = {r.id: r for r in window.rows}
    formal = {(r.event_data.get('evaluation_id'), r.event_data.get('retest_id')): r
              for r in window.rows if r.id in window.objectives}
    retests = {rid: obj for (_, rid), obj in formal.items() if rid is not None}
    attempts = {}
    for row in window.rows:
        p = row.event_data
        if row.event_type != 'classroom.question_set.submitted' or row.source != 'chat_question_sets':
            continue
        receipt = p.get('receipt') or {}
        if receipt.get('committed') is not True or receipt.get('status') != 'submitted':
            continue
        key = (p.get('conversation_id'), p.get('message_id'), p.get('block_id'), p.get('question_id'), p.get('attempt_id'))
        if not all(key) or key in attempts:
            continue
        source = formal.get((receipt.get('evaluation_id'), receipt.get('retest_id')))
        if not source and receipt.get('credited_retest_id'):
            source = retests.get(receipt['credited_retest_id'])
        if not source:
            source = by_id.get(receipt.get('learning_event_id'))
        facts = {}
        if source and event_scope(source) == event_scope(row):
            if source.id in window.objectives:
                facts = window.objectives[source.id]
            elif source.event_type == 'practice.answered' and source.event_data.get('attempt_id') == p.get('attempt_id'):
                facts = {'capability_id': source.event_data.get('concept_id'),
                         'difficulty_band': source.event_data.get('difficulty_band')}
        attempts[key] = {**facts, 'attempt_id': p.get('attempt_id'), 'attempted_at': row.timestamp,
                         'attempt_event_id': source.id if source else row.id,
                         'hint_exposure': receipt.get('hint_exposure', 'unknown'),
                         'revoked': str(row.id) in window.revoked or p.get('revoked') is True,
                         'scope_key': event_scope(row), 'goal_id': row.goal_id}
    return attempts
