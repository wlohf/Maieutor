"""G7 & Section 9.2 Tests: Execution Receipts, Cross-Concept Strategy Observation,
Cognitive Mirror, Self-Directed Verification, Post-1.2 Dormancy, A/A Guardrails,
G6 Strict Transfer Compat, Cold-Start Diagnostics, and K11 Dual-DB Contract.

Covers C31, C32, C33, C34, C35, D21, and K11 with 0 LLM calls, 0 network calls,
and explicit UTC timestamps via ``app.utils.utc``.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import tempfile
import unittest
import uuid

from sqlalchemy import event, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base, _configure_sqlite_connection
from app.models.agent import AgentJob
from app.models.concept import Concept
from app.models.goal import Goal, Task
from app.models.learner_model import LearnerEvidence
from app.models.learning_event import LearningEvent
from app.models.material import Chapter, Material
from app.models.outcome import OutcomeRetest
from app.models.progress import OutputEvaluation
from app.models.question import Question
from app.models.user import User
from app.services.coach_experiment_service import (
    assert_experiment_guardrails,
    build_aa_attribution_integrity_report,
    evaluate_aa_attribution_integrity,
    validate_experiment_guardrails,
)
from app.services.coach_learning_service import (
    build_teaching_feedback_loop_report,
    evaluate_cross_concept_strategy_experience,
    pair_teaching_execution_receipts,
)
from app.services.learning_event_service import (
    CanonicalEventType,
    record_learning_event,
    record_review_scheduled_event,
)
from app.services.metacognitive_synthesis_service import (
    build_contextual_before_after_contrast,
    build_g7_metacognitive_snapshot,
    evaluate_metacognitive_calibration_gap,
    evaluate_self_directed_verification,
)
from app.services.north_star_metrics_service import (
    SEVEN_DAY_TRANSFER_LABEL,
    STRICT_SCENARIO_TRANSFER_VERSION,
    build_cold_start_diagnostics,
    build_north_star_metrics,
)
from app.services.teaching_feedback_loop_service import (
    AutonomyActionEvent,
    CalibrationEvidencePair,
    ComparableLearnerOutput,
    Post12LongTermContract,
    TeachingExecutionReceipt,
    VerifiablePosttestOpportunity,
    build_before_after_contrast,
    describe_post_12_dormancy,
    detect_calibration_gap,
    evaluate_autonomy_progression,
    evaluate_layer1_immediate_adjustment,
    evaluate_layer2_task_type_observation,
    pair_execution_receipts,
)
from app.utils.utc import UTC, to_db_utc, to_utc_iso

T0 = datetime(2026, 12, 10, 10, 0, 0, tzinfo=UTC)


def _receipt(
    rid: str,
    *,
    user_id: int = 1,
    scope_key: str = "goal:1",
    decision_version: str = "dec-v1.2",
    action_id: str | None = None,
    strategy: str = "try_first_then_example",
    basis_event_id: str | int | None = "ev-basis-1",
    capability_id: str = "cap-dot-product",
    difficulty_band: str = "medium",
    hint_exposure: str = "none",
    offset_hours: float = 0.0,
    task_type: str | None = "discrimination",
    goal_id: int | None = 1,
    planned_in_prompt: bool = True,
    reply_completed: bool = True,
    stream_interrupted: bool = False,
    question_displayed: bool = True,
    execution_evidence_verified: bool | None = True,
    answer_revealed_before_attempt: bool = False,
    learner_attempted: bool = True,
    revoked: bool = False,
) -> TeachingExecutionReceipt:
    return TeachingExecutionReceipt(
        receipt_id=rid,
        user_id=user_id,
        scope_key=scope_key,
        decision_version=decision_version,
        action_id=action_id or f"act-{rid}",
        strategy=strategy,
        basis_event_id=basis_event_id,
        capability_id=capability_id,
        difficulty_band=difficulty_band,
        hint_exposure=hint_exposure,
        occurred_at=T0 + timedelta(hours=offset_hours),
        task_type=task_type,  # type: ignore[arg-type]
        goal_id=goal_id,
        planned_in_prompt=planned_in_prompt,
        reply_completed=reply_completed,
        stream_interrupted=stream_interrupted,
        question_displayed=question_displayed,
        execution_evidence_verified=execution_evidence_verified,
        answer_revealed_before_attempt=answer_revealed_before_attempt,
        learner_attempted=learner_attempted,
        revoked=revoked,
    )


def _posttest(
    pid: str,
    *,
    user_id: int = 1,
    scope_key: str = "goal:1",
    capability_id: str = "cap-dot-product",
    difficulty_band: str = "medium",
    hint_exposure: str = "none",
    outcome_type: str = "independent_retest",
    passed: bool | None = True,
    offset_hours: float = 24.0,
    goal_id: int | None = 1,
    is_independent: bool = True,
    verifiable: bool = True,
    revoked: bool = False,
    dedupe_key: str | None = None,
) -> VerifiablePosttestOpportunity:
    return VerifiablePosttestOpportunity(
        subsequent_event_id=pid,
        user_id=user_id,
        scope_key=scope_key,
        capability_id=capability_id,
        difficulty_band=difficulty_band,
        hint_exposure=hint_exposure,
        outcome_type=outcome_type,
        passed=passed,
        observed_at=T0 + timedelta(hours=offset_hours),
        goal_id=goal_id,
        is_independent=is_independent,
        verifiable=verifiable,
        revoked=revoked,
        dedupe_key=dedupe_key,
    )


# ---------------------------------------------------------------------------
# Pure Domain Unit Tests (C31-C35, Contrast Mirror, Post-1.2, A/A Guardrails)
# ---------------------------------------------------------------------------


class G7PureDomainTests(unittest.TestCase):
    def test_c31_five_stages_strictly_separated_and_missing_never_scored_zero(self) -> None:
        receipts = [
            # 1. planned_only (prompt/strategy context only)
            _receipt(
                "r-planned",
                strategy="contrastive_examples",
                reply_completed=False,
                question_displayed=False,
                execution_evidence_verified=None,
                learner_attempted=False,
                offset_hours=1,
            ),
            # 2. interrupted (stream aborted -> NEVER full execution!)
            _receipt(
                "r-interrupted",
                strategy="contrastive_examples",
                reply_completed=False,
                stream_interrupted=True,
                question_displayed=True,
                learner_attempted=True,
                offset_hours=2,
            ),
            # 3. displayed_no_attempt (shown but learner did not answer -> NEVER scored 0)
            _receipt(
                "r-displayed",
                strategy="worked_example_first",
                reply_completed=True,
                question_displayed=True,
                learner_attempted=False,
                offset_hours=3,
            ),
            # 4. attempted_no_posttest (learner answered, no subsequent verifiable check -> NEVER scored 0)
            _receipt(
                "r-attempted",
                strategy="worked_example_first",
                capability_id="cap-no-posttest",
                reply_completed=True,
                question_displayed=True,
                learner_attempted=True,
                offset_hours=4,
            ),
            # 5. complete_chain (ONLY this enters strategy_outcomes)
            _receipt(
                "r-complete",
                strategy="try_first_then_example",
                capability_id="cap-complete",
                reply_completed=True,
                question_displayed=True,
                learner_attempted=True,
                offset_hours=5,
            ),
            # Freeform reply with unverifiable execution -> flagged for manual spot check
            _receipt(
                "r-unknown-exec",
                strategy="contrastive_examples",
                capability_id="cap-unknown-exec",
                reply_completed=True,
                question_displayed=False,
                execution_evidence_verified=False,
                learner_attempted=True,
                offset_hours=6,
            ),
        ]
        posttests = [
            _posttest("p-complete", capability_id="cap-complete", passed=True, offset_hours=30),
            # Even if a posttest exists after an interrupted turn, it MUST NOT pair with interrupted!
            _posttest("p-after-int", capability_id="cap-dot-product", passed=False, offset_hours=30),
        ]

        report = pair_execution_receipts(receipts, posttests)
        self.assertFalse(report.missing_values_scored_zero)

        self.assertEqual(report.stages["planned_only"]["count"], 2)
        self.assertEqual(set(report.stages["planned_only"]["receipt_ids"]), {"r-planned", "r-unknown-exec"})
        self.assertFalse(report.stages["planned_only"]["enters_strategy_outcomes"])

        self.assertEqual(report.stages["interrupted"]["count"], 1)
        self.assertEqual(report.stages["interrupted"]["receipt_ids"], ("r-interrupted",))
        self.assertFalse(report.stages["interrupted"]["enters_strategy_outcomes"])

        self.assertEqual(report.stages["displayed_no_attempt"]["count"], 1)
        self.assertEqual(report.stages["displayed_no_attempt"]["receipt_ids"], ("r-displayed",))
        self.assertFalse(report.stages["displayed_no_attempt"]["enters_strategy_outcomes"])

        self.assertEqual(report.stages["attempted_no_posttest"]["count"], 1)
        self.assertEqual(report.stages["attempted_no_posttest"]["receipt_ids"], ("r-attempted",))
        self.assertFalse(report.stages["attempted_no_posttest"]["enters_strategy_outcomes"])

        self.assertEqual(report.stages["complete_chain"]["count"], 1)
        self.assertEqual(report.stages["complete_chain"]["receipt_ids"], ("r-complete",))
        self.assertTrue(report.stages["complete_chain"]["enters_strategy_outcomes"])

        # ONLY complete_chain enters strategy_outcomes; missing stages are NOT scored 0
        self.assertEqual(set(report.strategy_outcomes.keys()), {"try_first_then_example"})
        self.assertEqual(report.strategy_outcomes["try_first_then_example"]["pass_rate_pct"], 100.0)
        self.assertEqual(report.needs_manual_spot_check_receipt_ids, ("r-unknown-exec",))

        # Wrapper in coach_learning_service returns matching dict
        wrapped = pair_teaching_execution_receipts(receipts, posttests)
        self.assertEqual(wrapped["stages"]["complete_chain"]["count"], 1)
        self.assertFalse(wrapped["missing_values_scored_zero"])

    def test_c32_single_attribution_cross_goal_incomparable_tie_and_replay_idempotency(self) -> None:
        # Multiple teachings of the same concept before ONE post-test
        r_old = _receipt("r-old", strategy="worked_example_first", offset_hours=1)
        r_recent = _receipt("r-recent", strategy="try_first_then_example", offset_hours=3)
        # Same capability name in a DIFFERENT goal (must NEVER cross-pair!)
        r_other_goal = _receipt("r-g2", scope_key="goal:2", goal_id=2, strategy="contrastive_examples", offset_hours=2)
        # Exact timestamp tie on a separate capability (must remain unattributed!)
        r_tie_a = _receipt("r-tie-a", capability_id="cap-tie", strategy="s_a", offset_hours=4)
        r_tie_b = _receipt("r-tie-b", capability_id="cap-tie", strategy="s_b", offset_hours=4)
        # Receipt for difficulty mismatch check
        r_medium_only = _receipt("r-med", capability_id="cap-diff", difficulty_band="medium", strategy="s_med", offset_hours=1)

        p_first = _posttest("p-1", passed=True, offset_hours=10)
        p_second = _posttest("p-2", passed=False, offset_hours=20)  # Must NOT attribute to r_old or r_recent!
        p_incomparable = _posttest("p-hard", capability_id="cap-diff", difficulty_band="hard", passed=False, offset_hours=12)
        p_tie = _posttest("p-tie", capability_id="cap-tie", passed=True, offset_hours=15)

        # Mix in duplicate receipts and duplicate posttests
        receipts = [r_old, r_recent, r_recent, r_other_goal, r_tie_a, r_tie_b, r_medium_only]
        posttests = [p_first, p_first, p_second, p_incomparable, p_tie]

        report = pair_execution_receipts(receipts, posttests)
        # Reversed order replay must yield the EXACT same report
        replayed = pair_execution_receipts(list(reversed(receipts)), list(reversed(posttests)))
        self.assertEqual(report.to_dict(), replayed.to_dict())

        self.assertEqual(report.deduplicated_receipt_duplicates, 1)
        self.assertEqual(report.deduplicated_posttest_duplicates, 1)
        self.assertEqual(len(report.attributions), 1)

        attr = report.attributions[0]
        self.assertEqual(attr.receipt_id, "r-recent")
        self.assertEqual(attr.strategy, "try_first_then_example")
        self.assertEqual(attr.subsequent_event_id, "p-1")
        # Exact 10-field pairing tuple check
        self.assertEqual(
            attr.pairing_tuple(),
            (
                1,
                "goal:1",
                "dec-v1.2",
                "act-r-recent",
                "try_first_then_example",
                "ev-basis-1",
                "cap-dot-product",
                "medium",
                "none",
                "p-1",
            ),
        )

        # Superseded r-old stays attempted_no_posttest, never steals p-2
        self.assertIn("r-old", report.stages["attempted_no_posttest"]["receipt_ids"])
        # Cross-goal r-g2 stays attempted_no_posttest
        self.assertIn("r-g2", report.stages["attempted_no_posttest"]["receipt_ids"])
        # Incomparable difficulty band rejected and does not alter strategy_outcomes
        self.assertEqual(report.incomparable_rejection_count, 1)
        self.assertEqual(report.ambiguous_tie_count, 1)
        self.assertNotIn("s_med", report.strategy_outcomes)
        self.assertNotIn("s_a", report.strategy_outcomes)
        self.assertNotIn("s_b", report.strategy_outcomes)

        reasons = {u.subsequent_event_id: u.reason for u in report.unattributed_posttests}
        self.assertEqual(reasons["p-2"], "no_prior_execution")
        self.assertEqual(reasons["p-hard"], "incomparable_difficulty_band")
        self.assertEqual(reasons["p-tie"], "ambiguous_tie")

    def test_c33_layer2_cross_concept_stratified_trial_counter_evidence_and_post12_dormancy(self) -> None:
        # Strict per-concept pairing FIRST across 2 distinct concepts in same task_type
        receipts = [
            # Concept A: baseline failed, candidate passed
            _receipt("r-a-base", capability_id="cap-a", strategy="explain_first", task_type="discrimination", offset_hours=1),
            _receipt("r-a-cand", capability_id="cap-a", strategy="contrastive_examples", task_type="discrimination", offset_hours=20),
            # Concept B: candidate passed (same user, same task_type, same difficulty & hint)
            _receipt("r-b-cand", capability_id="cap-b", strategy="contrastive_examples", task_type="discrimination", offset_hours=40),
            # Concept C: INCOMPARABLE difficulty_band='hard' (must be excluded!)
            _receipt("r-c-hard", capability_id="cap-c", strategy="contrastive_examples", task_type="discrimination", difficulty_band="hard", offset_hours=60),
            # Concept D: INCOMPARABLE hint_exposure='assisted' (must be excluded!)
            _receipt("r-d-hint", capability_id="cap-d", strategy="contrastive_examples", task_type="discrimination", hint_exposure="assisted", offset_hours=80),
            # Concept E: DIFFERENT user (must be excluded!)
            _receipt("r-u2", user_id=2, capability_id="cap-e", strategy="contrastive_examples", task_type="discrimination", offset_hours=10),
            # Concept X has strategy only; posttest is for Concept Y -> MUST NOT cross-concept credit!
            _receipt("r-x-only", capability_id="cap-x", strategy="bogus_strategy", task_type="discrimination", offset_hours=5),
        ]
        posttests = [
            _posttest("p-a-base", capability_id="cap-a", passed=False, offset_hours=10),
            _posttest("p-a-cand", capability_id="cap-a", passed=True, offset_hours=30),
            _posttest("p-b-cand", capability_id="cap-b", passed=True, offset_hours=50),
            _posttest("p-c-hard", capability_id="cap-c", difficulty_band="hard", passed=False, offset_hours=70),
            _posttest("p-d-hint", capability_id="cap-d", hint_exposure="assisted", passed=False, offset_hours=90),
            _posttest("p-u2", user_id=2, capability_id="cap-e", passed=False, offset_hours=20),
            _posttest("p-y-only", capability_id="cap-y", passed=True, offset_hours=15),
        ]

        pairing = pair_execution_receipts(receipts, posttests)
        # Verify concept X was NOT credited with concept Y's posttest
        self.assertNotIn("bogus_strategy", pairing.strategy_outcomes)

        # Positive case: emits AT MOST ONE reversible single-trial suggestion, even with multi-week windows passed
        obs = evaluate_layer2_task_type_observation(
            pairing,
            user_id=1,
            task_type="discrimination",
            difficulty_band="medium",
            hint_exposure="none",
            outcome_type="independent_retest",
            current_strategy="explain_first",
            post_12_contract=None,  # Nullable contract works cleanly!
            observed_stable_time_windows=["20:00-21:00"] * 28,
        )
        self.assertEqual(obs.status, "single_trial_suggested")
        self.assertIsNotNone(obs.single_trial_suggestion)
        assert obs.single_trial_suggestion is not None
        self.assertEqual(obs.single_trial_suggestion.suggested_strategy, "contrastive_examples")
        self.assertEqual(obs.single_trial_suggestion.comparable_sample_count, 2)
        self.assertEqual(obs.single_trial_suggestion.comparable_concepts_count, 2)
        self.assertTrue(obs.single_trial_suggestion.trial_only)
        self.assertTrue(obs.single_trial_suggestion.reversible)
        self.assertFalse(obs.single_trial_suggestion.changes_formal_scheduling)
        self.assertFalse(obs.single_trial_suggestion.changes_mastery_thresholds)
        self.assertEqual(obs.incomparable_excluded_count, 2)
        self.assertEqual(obs.cross_user_excluded_count, 1)
        # Multi-week stable time windows NEVER activate auto-weighting or rhythm prompts!
        self.assertFalse(obs.permanent_auto_weighting)
        self.assertFalse(obs.proactive_rhythm_prompt)
        self.assertTrue(obs.post_12_dormancy["dormant"])
        self.assertFalse(obs.post_12_dormancy["auto_weighting_enabled"])
        self.assertFalse(obs.post_12_dormancy["proactive_rhythm_prompt_enabled"])

        # Counter-evidence 1: 2 consecutive contrary outcomes immediately stop weighting
        obs_counter = evaluate_layer2_task_type_observation(
            pairing,
            user_id=1,
            task_type="discrimination",
            difficulty_band="medium",
            hint_exposure="none",
            outcome_type="independent_retest",
            current_strategy="explain_first",
            recent_trial_outcomes_by_strategy={"contrastive_examples": [False, False]},
        )
        self.assertEqual(obs_counter.status, "stopped_by_counter_evidence")
        self.assertIsNone(obs_counter.single_trial_suggestion)
        self.assertIn("contrastive_examples", obs_counter.stopped_strategies)

        # Counter-evidence 2: user denial immediately stops trial
        obs_denied = evaluate_layer2_task_type_observation(
            pairing,
            user_id=1,
            task_type="discrimination",
            difficulty_band="medium",
            hint_exposure="none",
            outcome_type="independent_retest",
            current_strategy="explain_first",
            user_denied=True,
        )
        self.assertEqual(obs_denied.status, "revoked_by_user")
        self.assertIsNone(obs_denied.single_trial_suggestion)

        # Counter-evidence 3: evidence revocation drops below comparable threshold -> stops immediately
        obs_revoked = evaluate_layer2_task_type_observation(
            pairing,
            user_id=1,
            task_type="discrimination",
            difficulty_band="medium",
            hint_exposure="none",
            outcome_type="independent_retest",
            current_strategy="explain_first",
            revoked_event_ids=["p-b-cand"],
        )
        self.assertEqual(obs_revoked.status, "insufficient_comparable_samples")
        self.assertIsNone(obs_revoked.single_trial_suggestion)
        self.assertEqual(obs_revoked.revoked_excluded_count, 1)

        # Post-1.2 Layer 3 contract defaults & strict dormancy enforcement
        default_contract = Post12LongTermContract()
        self.assertIsNone(default_contract.task_group)
        self.assertIsNone(default_contract.observation_window_days)
        self.assertIsNone(default_contract.sample_count)
        self.assertIsNone(default_contract.counter_evidence_count)
        self.assertIsNone(default_contract.policy_version)
        self.assertIsNone(default_contract.candidate_window)
        self.assertIsNone(default_contract.timezone)
        self.assertEqual(default_contract.consent_status, "disabled")
        self.assertIsNone(default_contract.expires_at)
        self.assertFalse(default_contract.auto_weighting_enabled)
        self.assertFalse(default_contract.proactive_rhythm_prompt_enabled)
        self.assertTrue(describe_post_12_dormancy(default_contract)["dormant"])

        with self.assertRaises(ValueError):
            Post12LongTermContract(auto_weighting_enabled=True)
        with self.assertRaises(ValueError):
            Post12LongTermContract(proactive_rhythm_prompt_enabled=True)

        # Wrapper in coach_learning_service respects Layer 1 override immediately
        combined = evaluate_cross_concept_strategy_experience(
            user_id=1,
            receipts=receipts,
            posttests=posttests,
            task_type="discrimination",
            difficulty_band="medium",
            hint_exposure="none",
            outcome_type="independent_retest",
            current_strategy="explain_first",
            user_override_text="先给示范",
        )
        self.assertEqual(combined["layer1_immediate"]["action"], "worked_example_first")
        self.assertIsNone(combined["layer2_observation"]["single_trial_suggestion"])
        self.assertFalse(combined["layer1_immediate"]["writes_permanent_personality_label"])

    def test_c34_calibration_gap_and_immediate_user_override_and_opt_out(self) -> None:
        # Proxy signals (chat length / reading duration) NEVER trigger calibration gap!
        proxy_pairs = [
            CalibrationEvidencePair(
                pair_id="proxy-1",
                user_id=1,
                scope_key="goal:1",
                capability_id="cap-1",
                prediction_event_id="ev-p1",
                prediction_source="chat_length_proxy",
                predicted_understood=True,
                subsequent_outcome_event_id="ev-o1",
                subsequent_independent_passed=False,
                subsequent_hint_exposure="none",
                predicted_at=T0,
                outcome_at=T0 + timedelta(hours=24),
            ),
            CalibrationEvidencePair(
                pair_id="proxy-2",
                user_id=1,
                scope_key="goal:1",
                capability_id="cap-1",
                prediction_event_id="ev-p2",
                prediction_source="reading_duration_proxy",
                predicted_understood=True,
                subsequent_outcome_event_id="ev-o2",
                subsequent_independent_passed=False,
                subsequent_hint_exposure="none",
                predicted_at=T0 + timedelta(hours=48),
                outcome_at=T0 + timedelta(hours=72),
            ),
        ]
        res_proxy = detect_calibration_gap(proxy_pairs, user_id=1)
        self.assertEqual(res_proxy.status, "insufficient_evidence")
        self.assertEqual(res_proxy.genuine_gap_count, 0)
        self.assertEqual(res_proxy.ignored_proxy_count, 2)
        self.assertIsNone(res_proxy.suggestion)

        # 2 genuine 'self-reported understood -> subsequent independent failure' gaps
        genuine_pairs = [
            CalibrationEvidencePair(
                pair_id="gap-1",
                user_id=1,
                scope_key="goal:1",
                capability_id="cap-1",
                prediction_event_id="ev-pred-1",
                prediction_source="self_reported_understood",
                predicted_understood=True,
                subsequent_outcome_event_id="ev-fail-1",
                subsequent_independent_passed=False,
                subsequent_hint_exposure="none",
                predicted_at=T0,
                outcome_at=T0 + timedelta(hours=24),
            ),
            CalibrationEvidencePair(
                pair_id="gap-2",
                user_id=1,
                scope_key="goal:1",
                capability_id="cap-1",
                prediction_event_id="ev-pred-2",
                prediction_source="explicit_prediction",
                predicted_understood=True,
                subsequent_outcome_event_id="ev-fail-2",
                subsequent_independent_passed=False,
                subsequent_hint_exposure="none",
                predicted_at=T0 + timedelta(hours=48),
                outcome_at=T0 + timedelta(hours=72),
            ),
        ]
        res_ready = evaluate_metacognitive_calibration_gap(genuine_pairs, user_id=1)
        self.assertEqual(res_ready["status"], "suggestion_ready")
        self.assertEqual(res_ready["genuine_gap_count"], 2)
        self.assertEqual(res_ready["suggestion_count"], 1)
        self.assertEqual(len(res_ready["evidence_refs"]), 2)
        self.assertTrue(res_ready["reversible"])
        self.assertFalse(res_ready["writes_permanent_personality_label"])

        # User immediately overrides with "先给示范"
        res_demo = evaluate_metacognitive_calibration_gap(
            genuine_pairs, user_id=1, user_override_text="先给示范"
        )
        self.assertEqual(res_demo["status"], "overridden_by_user")
        self.assertIsNone(res_demo["suggestion"])
        self.assertEqual(res_demo["layer1_override"]["selected_strategy"], "worked_example_first")
        self.assertFalse(res_demo["writes_permanent_personality_label"])

        # User immediately opts out with "别再这样提醒"
        res_opt_out = evaluate_metacognitive_calibration_gap(
            genuine_pairs, user_id=1, user_override_text="别再这样提醒"
        )
        self.assertEqual(res_opt_out["status"], "opted_out_by_user")
        self.assertIsNone(res_opt_out["suggestion"])
        self.assertTrue(res_opt_out["suppress_cross_channel_resend"])
        self.assertFalse(res_opt_out["writes_permanent_personality_label"])

        # Layer 1 immediate adjustment works without multi-day wait
        l1 = evaluate_layer1_immediate_adjustment(
            current_strategy="explain_first", current_turn_failed=True
        )
        self.assertTrue(l1.applied)
        self.assertEqual(l1.action, "switch_strategy")
        self.assertFalse(l1.waited_for_multiday_data)

    def test_before_after_cognitive_contrast_mirror_rules(self) -> None:
        earlier = ComparableLearnerOutput(
            capability_id="cap-cache",
            covered_points=("减少查询次数",),
            output_ref="out-1",
            user_id=1,
            scope_key="goal:1",
            observed_at=T0,
            hint_exposure="none",
        )
        later_independent = ComparableLearnerOutput(
            capability_id="cap-cache",
            covered_points=("减少查询次数", "更新一致性"),
            output_ref="out-2",
            user_id=1,
            scope_key="goal:1",
            observed_at=T0 + timedelta(days=2),
            hint_exposure="none",
        )

        # Valid contextual factual 1-sentence contrast
        contrast = build_contextual_before_after_contrast(
            earlier, later_independent, current_task_relevant=True
        )
        self.assertIsNotNone(contrast)
        assert contrast is not None
        self.assertIn("减少查询次数", contrast["sentence"])
        self.assertIn("更新一致性", contrast["sentence"])
        self.assertEqual(contrast["sentence"].count("。"), 1)
        self.assertTrue(contrast["later_is_independent"])
        self.assertFalse(contrast["assisted_disguised"])
        self.assertFalse(contrast["weekly_blast"])

        # Weekly blast / not relevant to current task -> None
        self.assertIsNone(
            build_before_after_contrast(earlier, later_independent, current_task_relevant=False)
        )

        # Assisted later answer -> NEVER disguised as independent mastery!
        later_assisted = ComparableLearnerOutput(
            capability_id="cap-cache",
            covered_points=("减少查询次数", "更新一致性"),
            output_ref="out-3",
            user_id=1,
            scope_key="goal:1",
            observed_at=T0 + timedelta(days=2),
            hint_exposure="assisted",
        )
        self.assertIsNone(build_before_after_contrast(earlier, later_assisted))

        # Unknown independence (omitted) -> fails closed -> None
        self.assertIsNone(
            build_before_after_contrast(
                earlier,
                {
                    "capability_id": "cap-cache",
                    "covered_points": ["减少查询次数", "更新一致性"],
                    "user_id": 1,
                    "observed_at": to_utc_iso(T0 + timedelta(days=2)),
                },
            )
        )

        # No concrete difference -> None
        later_same = ComparableLearnerOutput(
            capability_id="cap-cache",
            covered_points=("减少查询次数",),
            output_ref="out-4",
            user_id=1,
            scope_key="goal:1",
            observed_at=T0 + timedelta(days=2),
            hint_exposure="none",
        )
        self.assertIsNone(build_before_after_contrast(earlier, later_same))

        # Different capability -> None
        later_other_cap = ComparableLearnerOutput(
            capability_id="cap-other",
            covered_points=("减少查询次数", "更新一致性"),
            output_ref="out-5",
            user_id=1,
            scope_key="goal:1",
            observed_at=T0 + timedelta(days=2),
            hint_exposure="none",
        )
        self.assertIsNone(build_before_after_contrast(earlier, later_other_cap))

    def test_c35_self_directed_verification_progression_and_anti_gaming(self) -> None:
        # Control: mere clicking or parroting AI's proposal NEVER counts as autonomy
        fake_actions = [
            AutonomyActionEvent(
                event_id="a-click",
                user_id=1,
                capability_id="cap-1",
                action_kind="clicked_only",
                occurred_at=T0,
                actor_authored=True,
            ),
            AutonomyActionEvent(
                event_id="a-parrot",
                user_id=1,
                capability_id="cap-1",
                action_kind="parroted_ai_proposal",
                occurred_at=T0 + timedelta(minutes=5),
                actor_authored=True,
                copied_ai_proposal=True,
            ),
            AutonomyActionEvent(
                event_id="a-copied-check",
                user_id=1,
                capability_id="cap-1",
                action_kind="designed_own_check",
                occurred_at=T0 + timedelta(minutes=10),
                actor_authored=True,
                copied_ai_proposal=True,
                verified_outcome_recorded=True,
                revised_judgment=True,
            ),
        ]
        res_fake = evaluate_autonomy_progression(fake_actions, user_id=1, capability_id="cap-1")
        self.assertEqual(res_fake.stage, "not_started")
        self.assertEqual(res_fake.genuine_autonomy_count, 0)
        self.assertEqual(res_fake.ignored_non_autonomy_count, 3)
        self.assertFalse(res_fake.coach_help_faded)

        # Genuine progression: followed_demo -> picked_counterexample -> designed_own_check_and_revised
        step1 = AutonomyActionEvent(
            event_id="g-1",
            user_id=1,
            capability_id="cap-1",
            action_kind="followed_demo",
            occurred_at=T0,
            actor_authored=False,
        )
        r1 = evaluate_autonomy_progression([step1], user_id=1)
        self.assertEqual(r1.stage, "followed_demo")
        self.assertEqual(r1.coach_scaffolding_level, "full_demo")
        self.assertFalse(r1.coach_help_faded)

        step2 = AutonomyActionEvent(
            event_id="g-2",
            user_id=1,
            capability_id="cap-1",
            action_kind="picked_counterexample",
            occurred_at=T0 + timedelta(hours=2),
            actor_authored=True,
        )
        r2 = evaluate_autonomy_progression([step1, step2], user_id=1)
        self.assertEqual(r2.stage, "picked_counterexample")
        self.assertEqual(r2.coach_scaffolding_level, "guided_selection")
        self.assertTrue(r2.coach_help_faded)

        step3 = AutonomyActionEvent(
            event_id="g-3",
            user_id=1,
            capability_id="cap-1",
            action_kind="designed_own_check",
            occurred_at=T0 + timedelta(days=1),
            actor_authored=True,
            verified_outcome_recorded=True,
            revised_judgment=True,
        )
        r3 = evaluate_self_directed_verification([step1, step2, step3], user_id=1)
        self.assertEqual(r3["stage"], "designed_own_check_and_revised")
        self.assertEqual(r3["coach_scaffolding_level"], "minimal_review")
        self.assertTrue(r3["coach_help_faded"])
        self.assertTrue(r3["skip_redundant_check_prompt"])
        self.assertEqual(r3["genuine_autonomy_count"], 3)

        # Declining reflection smoothly continues learning without forcing prompts
        decline = AutonomyActionEvent(
            event_id="g-decline",
            user_id=1,
            capability_id="cap-1",
            action_kind="declined_reflection",
            occurred_at=T0 + timedelta(days=2),
        )
        r_decl = evaluate_autonomy_progression([step1, decline], user_id=1)
        self.assertTrue(r_decl.reflection_declined)
        self.assertTrue(r_decl.continue_learning_smoothly)
        self.assertFalse(r_decl.force_reflection_prompt)

    def test_aa_attribution_integrity_and_ctr_guardrails(self) -> None:
        report = pair_execution_receipts(
            [_receipt("r1", offset_hours=1), _receipt("r2", reply_completed=False, question_displayed=False, learner_attempted=False, offset_hours=2)],
            [_posttest("p1", passed=True, offset_hours=10)],
        )
        integrity = evaluate_aa_attribution_integrity(report, user_id=1)
        self.assertTrue(integrity["integrity_passed"])
        self.assertFalse(integrity["policy_behavior_changed"])
        self.assertTrue(integrity["checks"]["zero_duplicate_posttest_attributions"])
        self.assertTrue(integrity["checks"]["only_complete_chain_enters_outcomes"])
        self.assertTrue(integrity["checks"]["ctr_driven_interruption_prohibited"])
        self.assertTrue(integrity["checks"]["ctr_driven_verification_relaxation_prohibited"])

        # Guardrails MUST strictly prohibit CTR-driven interruption or verification relaxation
        v1 = validate_experiment_guardrails(increase_interruption_from_ctr=True)
        self.assertFalse(v1["allowed"])
        v2 = validate_experiment_guardrails(relax_verification_from_ctr=True)
        self.assertFalse(v2["allowed"])
        v3 = validate_experiment_guardrails(optimize_for="ctr_relax_verification")
        self.assertFalse(v3["allowed"])

        with self.assertRaises(ValueError):
            assert_experiment_guardrails(increase_interruption_from_ctr=True)
        with self.assertRaises(ValueError):
            assert_experiment_guardrails(relax_verification_from_ctr=True)


# ---------------------------------------------------------------------------
# DB-Backed Tests: G6 Compat, D21 Section 9.2 Cold-Start Diagnostics & K11
# ---------------------------------------------------------------------------


async def _run_k11_contract_scenario(sessionmaker) -> dict:
    """Shared K11 dual-DB scenario producing DB-ID-independent business assertions."""
    now = datetime(2026, 12, 12, 12, 0, 0)
    async with sessionmaker() as db:
        u1 = User(username=f"k11_u1_{uuid.uuid4().hex[:6]}", email=f"u1_{uuid.uuid4().hex[:6]}@ex.com", hashed_password="h", is_active=True)
        u2 = User(username=f"k11_u2_{uuid.uuid4().hex[:6]}", email=f"u2_{uuid.uuid4().hex[:6]}@ex.com", hashed_password="h", is_active=True)
        db.add_all([u1, u2])
        await db.flush()
        uid1, uid2 = int(u1.id), int(u2.id)

        # 1. Execution receipt events: planned_only (from chat_turn_persistence), interrupted, complete_chain + duplicate replay
        await record_learning_event(
            db, uid1, "ai.question.asked", source="event_tracker",
            occurred_at=now - timedelta(days=5),
            payload={"conversation_id": 10, "message_len": 12, "teaching_move": {"move": "fade_support", "concept_id": 101, "basis_event_id": 1}},
        )
        await record_learning_event(
            db, uid1, "teaching.execution.receipt", source="coach_chat",
            occurred_at=now - timedelta(days=4),
            payload={
                "receipt_id": "rec-int", "scope_key": "goal:1", "decision_version": "v1.2",
                "action_id": "act-int", "strategy": "contrastive_examples", "capability_id": "cap-1",
                "difficulty_band": "medium", "hint_exposure": "none", "task_type": "discrimination",
                "stream_interrupted": True, "reply_completed": False, "question_displayed": True, "learner_attempted": True,
            },
        )
        await record_learning_event(
            db, uid1, "teaching.execution.receipt", source="coach_chat",
            occurred_at=now - timedelta(days=3),
            payload={
                "receipt_id": "rec-ok-1", "scope_key": "goal:1", "decision_version": "v1.2",
                "action_id": "act-ok-1", "strategy": "contrastive_examples", "capability_id": "cap-1",
                "difficulty_band": "medium", "hint_exposure": "none", "task_type": "discrimination",
                "reply_completed": True, "question_displayed": True, "learner_attempted": True,
            },
        )
        # Duplicate replay of rec-ok-1 with different DB row
        await record_learning_event(
            db, uid1, "teaching.execution.receipt", source="coach_chat",
            occurred_at=now - timedelta(days=3),
            payload={
                "receipt_id": "rec-ok-1", "scope_key": "goal:1", "decision_version": "v1.2",
                "action_id": "act-ok-1", "strategy": "contrastive_examples", "capability_id": "cap-1",
                "difficulty_band": "medium", "hint_exposure": "none", "task_type": "discrimination",
                "reply_completed": True, "question_displayed": True, "learner_attempted": True,
            },
        )
        await record_learning_event(
            db, uid1, "teaching.posttest.verified", source="outcome",
            occurred_at=now - timedelta(days=1),
            payload={
                "subsequent_event_id": "post-1", "scope_key": "goal:1", "capability_id": "cap-1",
                "difficulty_band": "medium", "hint_exposure": "none", "outcome_type": "independent_retest",
                "passed": True, "verifiable": True,
            },
        )
        # Another user's event that MUST NEVER leak into uid1
        await record_learning_event(
            db, uid2, "teaching.execution.receipt", source="coach_chat",
            occurred_at=now - timedelta(days=2),
            payload={
                "receipt_id": "rec-u2", "scope_key": "goal:1", "decision_version": "v1.2",
                "action_id": "act-u2", "strategy": "contrastive_examples", "capability_id": "cap-1",
                "difficulty_band": "medium", "hint_exposure": "none", "task_type": "discrimination",
                "reply_completed": True, "question_displayed": True, "learner_attempted": True,
            },
        )

        # 2. Cold-start diagnostic events (G1 redirect->start, G2 open answer + revocation, G2 budget, G3, G4, G5)
        await record_learning_event(
            db, uid1, "learning.suggestion.shown", source="today",
            occurred_at=now - timedelta(hours=3),
            payload={"entry": "today", "decision_id": "dec-g1", "target_type": "chapter", "target_id": 1, "actual_exposure": True},
        )
        # Duplicate exposure replay
        await record_learning_event(
            db, uid1, "learning.suggestion.shown", source="today",
            occurred_at=now - timedelta(hours=3),
            payload={"entry": "today", "decision_id": "dec-g1", "target_type": "chapter", "target_id": 1, "actual_exposure": True},
        )
        await record_learning_event(
            db, uid1, "learning.suggestion.redirected", source="today",
            occurred_at=now - timedelta(hours=2, minutes=50),
            payload={"entry": "today", "decision_id": "dec-g1", "new_target_type": "chapter", "new_target_id": 2},
        )
        await record_learning_event(
            db, uid1, "learning.action_started", source="today",
            occurred_at=now - timedelta(hours=2, minutes=48),
            payload={"entry": "today", "decision_id": "dec-g1", "target_type": "chapter", "target_id": 2, "after_redirect": True},
        )
        await record_learning_event(
            db, uid1, "practice.answered", source="coach_chat",
            occurred_at=now - timedelta(hours=2),
            payload={"entry": "coach_chat", "attempt_id": "att-1", "concept_id": 101, "l1_usable": True, "unit_id": "u-1"},
        )
        await record_learning_event(
            db, uid1, "practice.answered", source="coach_chat",
            occurred_at=now - timedelta(hours=2),
            payload={"entry": "coach_chat", "attempt_id": "att-revoked", "concept_id": 101, "l1_usable": True, "unit_id": "u-rev"},
        )
        await record_learning_event(
            db, uid1, "practice.revoked", source="coach_chat",
            occurred_at=now - timedelta(hours=1, minutes=50),
            payload={"attempt_id": "att-revoked"},
        )
        await db.commit()

    async with sessionmaker() as db:
        fb = await build_teaching_feedback_loop_report(db, uid1, days=14, now=now)
        diag = await build_cold_start_diagnostics(db, uid1, days=14, now=now)
        aa = await build_aa_attribution_integrity_report(db, uid1, days=14, now=now)

    return {
        "planned_only": fb["pairing"]["stages"]["planned_only"]["count"],
        "interrupted": fb["pairing"]["stages"]["interrupted"]["count"],
        "complete_chain": fb["pairing"]["stages"]["complete_chain"]["count"],
        "receipt_dupes": fb["pairing"]["deduplicated_receipt_duplicates"],
        "strategy_outcomes": fb["pairing"]["strategy_outcomes"],
        "aa_integrity_passed": aa["attribution_integrity"]["integrity_passed"],
        "g1": diag["signals"]["g1_default_suggestion"],
        "g2_l1": diag["signals"]["g2_open_answer_l1"],
        "coverage": diag["coverage"],
        "user_cohort": diag["user_cohort"],
    }


class G7DatabaseAndDiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "g7_metrics.sqlite3"
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{self.db_path}", future=True)
        event.listen(self.engine.sync_engine, "connect", _configure_sqlite_connection)
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()
        self.tmpdir.cleanup()

    async def _create_user(self, username: str) -> int:
        async with self.sessions() as db:
            user = User(username=username, email=f"{username}@example.com", hashed_password="hash", is_active=True)
            db.add(user)
            await db.flush()
            uid = int(user.id)
            await db.commit()
            return uid

    async def test_g6_compat_seven_day_transfer_label_and_strict_scenario_transfer(self) -> None:
        uid = await self._create_user("g6_compat")
        now = datetime(2026, 12, 12, 12, 0, 0)
        async with self.sessions() as db:
            concept = Concept(user_id=uid, name="Retrieval", name_normalized="retrieval")
            db.add(concept)
            await db.flush()

            # 1. Legacy historical fact (no transfer_level / exposure_verified -> unknown, NEVER backfilled!)
            ev1 = await record_learning_event(
                db, uid, CanonicalEventType.OUTCOME_OBJECTIVE_ASSESSED, source="first_party_outcome",
                occurred_at=now - timedelta(days=10), payload={"concept_ids": [concept.id]},
            )
            db.add(LearnerEvidence(
                user_id=uid, concept_id=concept.id, observed_at=now - timedelta(days=10),
                evidence_category="direct", evidence_type="answer", source_type="output_evaluation",
                source_event_id=ev1["id"], score=1.0, reliability=0.8, model_version="test",
                payload={"hint_exposure": "none", "question_ref": {"question_id": 10}},
            ))
            # 2. Numeric variant 8 days later -> legacy seven_day_transfer counts it, strict does NOT!
            ev2 = await record_learning_event(
                db, uid, CanonicalEventType.OUTCOME_OBJECTIVE_ASSESSED, source="first_party_outcome",
                occurred_at=now - timedelta(days=2), payload={"concept_ids": [concept.id]},
            )
            db.add(LearnerEvidence(
                user_id=uid, concept_id=concept.id, observed_at=now - timedelta(days=2),
                evidence_category="direct", evidence_type="answer", source_type="output_evaluation",
                source_event_id=ev2["id"], score=1.0, reliability=0.8, model_version="test",
                payload={
                    "hint_exposure": "none",
                    "question_ref": {"question_id": 11},
                    "transfer_level": "numeric_variant",
                    "exposure_verified": True,
                },
            ))
            # 3. Assisted novel scenario -> NOT counted in strict independent transfer
            ev3 = await record_learning_event(
                db, uid, CanonicalEventType.OUTCOME_OBJECTIVE_ASSESSED, source="first_party_outcome",
                occurred_at=now - timedelta(days=1), payload={"concept_ids": [concept.id]},
            )
            db.add(LearnerEvidence(
                user_id=uid, concept_id=concept.id, observed_at=now - timedelta(days=1),
                evidence_category="direct", evidence_type="answer", source_type="output_evaluation",
                source_event_id=ev3["id"], score=1.0, reliability=0.8, model_version="test",
                payload={
                    "hint_exposure": "assisted",
                    "question_ref": {"question_id": 12},
                    "transfer_level": "novel_scenario",
                    "exposure_verified": True,
                    "prior_exposure_seen": False,
                },
            ))
            await db.commit()

        async with self.sessions() as db:
            report_before = (await build_north_star_metrics(db, uid, days=14, now=now))["learning_quality"]

        # Legacy seven_day_transfer stays exact + annotated label
        self.assertEqual(report_before["seven_day_transfer"], {"samples": 1, "pass_pct": 100.0})
        self.assertEqual(report_before["seven_day_transfer_label"], SEVEN_DAY_TRANSFER_LABEL)
        strict_before = report_before["strict_scenario_transfer"]
        self.assertEqual(strict_before["version"], STRICT_SCENARIO_TRANSFER_VERSION)
        self.assertEqual(strict_before["samples"], 0)
        self.assertIsNone(strict_before["pass_pct"])  # Empty denominator -> None!
        self.assertEqual(strict_before["unknown_novelty_count"], 1)
        self.assertEqual(strict_before["non_novel_variant_count"], 1)
        self.assertEqual(strict_before["unverified_or_assisted_count"], 1)
        self.assertFalse(strict_before["historical_novelty_backfilled"])
        self.assertFalse(strict_before["unknown_counted_as_failure"])

        # Now add ONE genuine strict novel scenario independent pass
        async with self.sessions() as db:
            concept = await db.get(Concept, 1)
            ev4 = await record_learning_event(
                db, uid, CanonicalEventType.OUTCOME_OBJECTIVE_ASSESSED, source="first_party_outcome",
                occurred_at=now - timedelta(hours=2), payload={"concept_ids": [concept.id]},
            )
            db.add(LearnerEvidence(
                user_id=uid, concept_id=concept.id, observed_at=now - timedelta(hours=2),
                evidence_category="direct", evidence_type="answer", source_type="output_evaluation",
                source_event_id=ev4["id"], score=1.0, reliability=0.9, model_version="test",
                payload={
                    "hint_exposure": "none",
                    "question_ref": {"question_id": 13},
                    "transfer_level": "novel_scenario",
                    "exposure_verified": True,
                    "prior_exposure_seen": False,
                    "rubric_verified": True,
                },
            ))
            await db.commit()

        async with self.sessions() as db:
            report_after = (await build_north_star_metrics(db, uid, days=14, now=now))["learning_quality"]
        self.assertEqual(report_after["strict_scenario_transfer"]["samples"], 1)
        self.assertEqual(report_after["strict_scenario_transfer"]["passed"], 1)
        self.assertEqual(report_after["strict_scenario_transfer"]["pass_pct"], 100.0)

    async def test_d21_new_user_no_exposure_and_browse_only_never_forges_zero_or_hundred(self) -> None:
        uid = await self._create_user("new_textbook_user")
        now = datetime(2026, 12, 12, 12, 0, 0)
        async with self.sessions() as db:
            # API response returned, NO actual exposure!
            await record_learning_event(
                db, uid, "learning.suggestion.api_returned", source="today",
                occurred_at=now - timedelta(hours=2),
                payload={"entry": "today", "decision_id": "dec-api-only"},
            )
            # First material readable, user only clicked/browsed without real interaction
            await record_learning_event(
                db, uid, "material.readable", source="materials", material_id=50,
                occurred_at=now - timedelta(hours=1),
                payload={"material_id": 50, "parse_duration_ms": 1200},
            )
            await record_learning_event(
                db, uid, "first_lesson.clicked", source="materials", material_id=50,
                occurred_at=now - timedelta(minutes=59),
                payload={"material_id": 50, "click_only": True},
            )
            await db.commit()

        async with self.sessions() as db:
            diag = await build_cold_start_diagnostics(db, uid, now=now, days=14)

        self.assertEqual(diag["user_cohort"], "non_question_bank")
        g1 = diag["signals"]["g1_default_suggestion"]
        self.assertEqual(g1["exposed_count"], 0)
        self.assertEqual(g1["api_only_unexposed_count"], 1)
        self.assertTrue(g1["exposure_missing"])
        self.assertFalse(g1["api_response_proxy_used"])
        self.assertIsNone(g1["redirect_rate_pct"])
        self.assertIsNone(g1["started_original_rate_pct"])
        self.assertIsNone(g1["post_redirect_start_rate_pct"])

        g3 = diag["signals"]["g3_first_lesson"]
        self.assertEqual(g3["readable_materials_count"], 1)
        self.assertEqual(g3["interactive_within_3m_count"], 0)
        self.assertEqual(g3["entered_no_interaction_count"], 1)
        self.assertEqual(g3["interactive_within_3m_rate_pct"], 0.0)
        self.assertFalse(g3["click_only_counted_as_learning"])

        # Empty denominators on unused signals MUST be None
        self.assertIsNone(diag["signals"]["g2_open_answer_l1"]["l1_yield_rate_pct"])
        self.assertIsNone(diag["signals"]["g2_context_budget"]["field_trim_rate_pct"])
        self.assertIsNone(diag["signals"]["g4_desktop_recovery"]["ready_to_checkpoint_ms_p50"])
        self.assertIsNone(diag["signals"]["g5_classroom_roundtrips"]["avg_roundtrips_per_unit"])
        self.assertIsNone(diag["coverage"]["verified_coverage"]["coverage_rate_pct"])
        # Empty question_bank cohort returns None rates
        self.assertIsNone(diag["by_cohort"]["question_bank"]["coverage"]["verified_coverage"]["coverage_rate_pct"])

    async def test_d21_all_six_section_92_signals_dedupe_cohorts_coverage_and_content_free(self) -> None:
        uid = await self._create_user("full_92_user")
        now = datetime(2026, 12, 12, 12, 0, 0)
        secret_chat = "SECRET_LEARNER_CHAT_PROSE_DO_NOT_LEAK"
        secret_material = "SECRET_MATERIAL_TEXTBOOK_EXCERPT_DO_NOT_LEAK"
        secret_answer = "SECRET_LEARNER_ANSWER_PROSE_DO_NOT_LEAK"

        async with self.sessions() as db:
            # Make user a mature question_bank user with separated teaching + verified records
            goal = Goal(user_id=uid, title="Master Linear Algebra")
            db.add(goal)
            await db.flush()
            task = Task(goal_id=goal.id, title="Dot Product Task")
            db.add(task)
            mat_failed = Material(
                user_id=uid, title=secret_material, content=secret_material,
                content_status="failed", outline_status="failed", created_at=now - timedelta(days=1),
            )
            db.add(mat_failed)
            await db.flush()
            chap = Chapter(material_id=mat_failed.id, title="Ch1", order_index=1)
            db.add(chap)
            await db.flush()
            q = Question(user_id=uid, chapter_id=chap.id, question_type="short_answer", content=secret_answer, answer="42")
            db.add(q)
            await db.flush()
            ev_out = OutputEvaluation(
                user_id=uid, task_id=task.id, chapter_id=chap.id, material_id=mat_failed.id,
                output_text=secret_answer, score=60,
            )
            db.add(ev_out)
            await db.flush()
            db.add_all([
                OutcomeRetest(
                    user_id=uid, goal_id=goal.id, task_id=task.id, evaluation_id=ev_out.id,
                    due_date=(now - timedelta(days=1)).date(), mode="exam", question_id=q.id,
                    status="passed", response_text=secret_answer, response_score=100,
                    answer_without_hints=True, evidence_quality="answer_key",
                    completed_at=now - timedelta(hours=4),
                ),
            ])
            # G4 AgentJob: status="completed" WITHOUT ai_refined=True MUST be rule_only, NEVER refined!
            db.add_all([
                AgentJob(
                    id="job_rule_1", user_id=uid, agent="daily_handoff_gen", task="run",
                    status="completed", run_key="rk-rule-1", created_at=now - timedelta(hours=6),
                    result={"ready_to_checkpoint_ms": 400, "ready_to_wakeup_ms": 900, "summary_text": secret_chat},
                ),
                AgentJob(
                    id="job_refined_1", user_id=uid, agent="daily_handoff_gen", task="run",
                    status="completed", run_key="rk-ref-1", created_at=now - timedelta(hours=5),
                    result={"refinement_outcome": "refined", "ai_refined": True, "ready_to_checkpoint_ms": 600, "ready_to_wakeup_ms": 1500},
                ),
                AgentJob(
                    id="job_skip_1", user_id=uid, agent="daily_handoff_gen", task="run",
                    status="skipped", run_key="rk-skip-1", created_at=now - timedelta(hours=4),
                    result={"refinement_outcome": "skipped_budget"},
                ),
                AgentJob(
                    id="job_fail_1", user_id=uid, agent="daily_handoff_gen", task="run",
                    status="failed", run_key="rk-fail-1", created_at=now - timedelta(hours=3),
                    result={"refinement_outcome": "failed"},
                ),
            ])

            # G1: 3 mature exposures (1 redirected + started new, 1 started original, 1 no-action) + 1 pending
            await record_learning_event(
                db, uid, "learning.suggestion.shown", source="today", occurred_at=now - timedelta(hours=5),
                payload={"entry": "today", "decision_id": "d-redir", "target_type": "chapter", "target_id": 1, "raw_chat": secret_chat},
            )
            await record_learning_event(
                db, uid, "learning.suggestion.redirected", source="today", occurred_at=now - timedelta(hours=4, minutes=50),
                payload={"entry": "today", "decision_id": "d-redir", "new_target_type": "chapter", "new_target_id": 9},
            )
            await record_learning_event(
                db, uid, "learning.action_started", source="today", occurred_at=now - timedelta(hours=4, minutes=45),
                payload={"entry": "today", "decision_id": "d-redir", "target_type": "chapter", "target_id": 9, "after_redirect": True},
            )
            await record_learning_event(
                db, uid, "learning.suggestion.shown", source="today", occurred_at=now - timedelta(hours=4),
                payload={"entry": "today", "decision_id": "d-orig", "target_type": "chapter", "target_id": 2},
            )
            await record_learning_event(
                db, uid, "learning.action_started", source="today", occurred_at=now - timedelta(hours=3, minutes=55),
                payload={"entry": "today", "decision_id": "d-orig", "target_type": "chapter", "target_id": 2},
            )
            await record_learning_event(
                db, uid, "learning.suggestion.shown", source="today", occurred_at=now - timedelta(hours=3),
                payload={"entry": "today", "decision_id": "d-none", "target_type": "chapter", "target_id": 3},
            )
            await record_learning_event(
                db, uid, "learning.suggestion.shown", source="today", occurred_at=now - timedelta(minutes=10),
                payload={"entry": "today", "decision_id": "d-pending", "target_type": "chapter", "target_id": 4},
            )

            # G2 open-answer L1 (1 usable non_question_bank, 1 no_source, 1 unattributed, 1 revoked) + followthrough
            await record_learning_event(
                db, uid, "practice.answered", source="coach_chat", occurred_at=now - timedelta(hours=4),
                payload={"entry": "coach_chat", "cohort": "non_question_bank", "attempt_id": "oa-1", "concept_id": 1, "l1_usable": True, "unit_id": "u-oa-1", "user_answer": secret_answer},
            )
            await record_learning_event(
                db, uid, "practice.answered", source="coach_chat", occurred_at=now - timedelta(hours=3, minutes=50),
                payload={"entry": "coach_chat", "cohort": "non_question_bank", "attempt_id": "oa-nosrc", "concept_id": 1, "no_source": True, "unit_id": "u-oa-2"},
            )
            await record_learning_event(
                db, uid, "practice.answered", source="coach_chat", occurred_at=now - timedelta(hours=3, minutes=40),
                payload={"entry": "coach_chat", "cohort": "non_question_bank", "attempt_id": "oa-unattr", "attribution_status": "unattributed"},
            )
            await record_learning_event(
                db, uid, "teaching.move.followthrough", source="coach_chat", occurred_at=now - timedelta(hours=3),
                payload={"entry": "coach_chat", "cohort": "non_question_bank", "decision_id": "ft-1", "followthrough_status": "changed_as_expected"},
            )
            await record_learning_event(
                db, uid, "teaching.move.followthrough", source="coach_chat", occurred_at=now - timedelta(hours=2, minutes=50),
                payload={"entry": "coach_chat", "cohort": "non_question_bank", "decision_id": "ft-2", "followthrough_status": "kept_unchanged_rationally"},
            )
            await record_learning_event(
                db, uid, "teaching.move.followthrough", source="coach_chat", occurred_at=now - timedelta(hours=2, minutes=40),
                payload={"entry": "coach_chat", "cohort": "non_question_bank", "decision_id": "ft-3", "followthrough_status": "signal_unconsumed"},
            )

            # G2 context budget (2 requests, 1 local_session field trim, 1 model_total drop + safe_fallback)
            await record_learning_event(
                db, uid, "prompt.context_budget.evaluated", source="chat", occurred_at=now - timedelta(hours=3),
                payload={
                    "entry": "chat", "decision_id": "cb-1", "model": "gpt-4o-mini",
                    "diagnostics": [{"field": "recent_messages", "status": "trimmed", "layer": "local_session"}],
                    "degraded_to_safe_fallback": False,
                },
            )
            await record_learning_event(
                db, uid, "prompt.context_budget.evaluated", source="chat", occurred_at=now - timedelta(hours=2),
                payload={
                    "entry": "chat", "decision_id": "cb-2", "model": "small-4k",
                    "diagnostics": [{"field": "anchor_case", "status": "dropped", "layer": "model_total"}],
                    "degraded_to_safe_fallback": True,
                },
            )

            # G3 first-lesson: 1 interactive within 2m (120s), 1 not started
            await record_learning_event(
                db, uid, "material.readable", source="materials", material_id=101, occurred_at=now - timedelta(hours=5),
                payload={"material_id": 101, "parse_duration_ms": 800},
            )
            await record_learning_event(
                db, uid, "first_lesson.interactive_started", source="materials", material_id=101, occurred_at=now - timedelta(hours=4, minutes=58),
                payload={"material_id": 101, "interactive": True},
            )
            await record_learning_event(
                db, uid, "material.readable", source="materials", material_id=102, occurred_at=now - timedelta(hours=4),
                payload={"material_id": 102, "parse_duration_ms": 2200},
            )

            # G5 roundtrips: unit-1 has 2 complete roundtrips + 1 idle chat (ignored); unit-2 has 0 roundtrips;
            # plus 1 duplicate submit and 1 duplicate schedule!
            await record_learning_event(
                db, uid, "classroom.roundtrip.completed", source="chat", occurred_at=now - timedelta(hours=3),
                payload={"entry": "chat", "unit_id": "unit-1", "roundtrip_id": "rt-1", "question_asked": True, "learner_answered": True, "feedback_delivered": True},
            )
            await record_learning_event(
                db, uid, "classroom.roundtrip.completed", source="chat", occurred_at=now - timedelta(hours=2, minutes=55),
                payload={"entry": "chat", "unit_id": "unit-1", "roundtrip_id": "rt-2", "question_asked": True, "learner_answered": True, "feedback_delivered": True},
            )
            await record_learning_event(
                db, uid, "classroom.roundtrip.completed", source="chat", occurred_at=now - timedelta(hours=2, minutes=50),
                payload={"entry": "chat", "unit_id": "unit-1", "roundtrip_id": "rt-idle", "idle_chat": True, "question_asked": True, "learner_answered": True, "feedback_delivered": True},
            )
            await record_learning_event(
                db, uid, "classroom.unit.started", source="chat", occurred_at=now - timedelta(hours=2),
                payload={"entry": "chat", "unit_id": "unit-2"},
            )
            await record_learning_event(
                db, uid, "classroom.question_set.submitted", source="chat", occurred_at=now - timedelta(hours=2),
                payload={"entry": "chat", "unit_id": "unit-1", "attempt_id": "sub-1", "feedback_delivered": True},
            )
            await record_learning_event(
                db, uid, "classroom.question_set.submitted", source="chat", occurred_at=now - timedelta(hours=2),
                payload={"entry": "chat", "unit_id": "unit-1", "attempt_id": "sub-1", "feedback_delivered": True},
            )
            due = now - timedelta(hours=1)
            await record_review_scheduled_event(
                db, uid, entity_type="review_schedule", entity_id=77, due_at=due,
                source="chat", item_type="question", item_id=1, occurred_at=now - timedelta(hours=2),
            )
            # Second duplicate schedule event for the same opportunity
            db.add(LearningEvent(
                user_id=uid, event_type=CanonicalEventType.REVIEW_SCHEDULED, source="chat",
                timestamp=now - timedelta(hours=1, minutes=50),
                event_data={"review_key": "review_schedule:77", "scheduled_for": due.isoformat()},
            ))
            await db.commit()

        async with self.sessions() as db:
            diag = await build_cold_start_diagnostics(db, uid, now=now, days=14)

        # Privacy / content-free check: ZERO secret prose strings anywhere in serialized output!
        serialized = json.dumps(diag, ensure_ascii=False)
        for sentinel in (secret_chat, secret_material, secret_answer):
            self.assertNotIn(sentinel, serialized)
        self.assertTrue(diag["invariants"]["content_free"])
        self.assertFalse(diag["invariants"]["raw_prose_copied"])

        # G1 checks
        g1 = diag["signals"]["g1_default_suggestion"]
        self.assertEqual(g1["exposed_count"], 3)
        self.assertEqual(g1["pending_observation_count"], 1)
        self.assertEqual(g1["redirected_count"], 1)
        self.assertEqual(g1["started_original_count"], 1)
        self.assertEqual(g1["no_followup_action_count"], 1)
        self.assertEqual(g1["post_redirect_started_count"], 1)
        self.assertEqual(g1["post_redirect_start_rate_pct"], 100.0)
        self.assertFalse(g1["redirect_counted_as_failure"])

        # G2 open-answer L1 checks
        g2_l1 = diag["signals"]["g2_open_answer_l1"]
        self.assertEqual(g2_l1["attributable_open_answers"], 2)
        self.assertEqual(g2_l1["usable_l1_count"], 1)
        self.assertEqual(g2_l1["no_source_count"], 1)
        self.assertEqual(g2_l1["unattributed_count"], 1)
        self.assertEqual(g2_l1["l1_yield_rate_pct"], 50.0)
        self.assertEqual(g2_l1["next_opportunity_count"], 3)
        self.assertEqual(g2_l1["changed_as_expected_count"], 1)
        self.assertEqual(g2_l1["kept_unchanged_rationally_count"], 1)
        self.assertEqual(g2_l1["signal_unconsumed_count"], 1)
        self.assertEqual(g2_l1["next_turn_followthrough_rate_pct"], 66.7)

        # G2 context budget checks
        g2_cb = diag["signals"]["g2_context_budget"]
        self.assertEqual(g2_cb["total_requests"], 2)
        self.assertEqual(g2_cb["field_trim_rate_pct"], 50.0)
        self.assertEqual(g2_cb["whole_block_drop_rate_pct"], 50.0)
        self.assertEqual(g2_cb["safe_fallback_rate_pct"], 50.0)
        self.assertEqual(g2_cb["by_budget_layer"], {"local_session": 1, "model_total": 1})
        self.assertIn("gpt-4o-mini|chat", g2_cb["by_model_and_entry"])
        self.assertIn("small-4k|chat", g2_cb["by_model_and_entry"])

        # G3 first-lesson checks
        g3 = diag["signals"]["g3_first_lesson"]
        self.assertEqual(g3["readable_materials_count"], 2)
        self.assertEqual(g3["interactive_within_3m_count"], 1)
        self.assertEqual(g3["not_started_count"], 1)
        self.assertEqual(g3["interactive_within_3m_rate_pct"], 50.0)
        self.assertEqual(g3["parse_failure_count"], 1)
        self.assertEqual(g3["parse_duration_ms_p50"], 1500.0)

        # G4 desktop recovery checks (job status="completed" without ai_refined -> rule_only!)
        g4 = diag["signals"]["g4_desktop_recovery"]
        self.assertEqual(g4["total_recovery_events"], 4)
        self.assertEqual(g4["outcome_breakdown"], {"skipped": 1, "rule_only": 1, "refined": 1, "failed": 1})
        self.assertEqual(g4["ready_to_checkpoint_ms_p50"], 500.0)
        self.assertEqual(g4["ready_to_wakeup_ms_p95"], 1500.0)
        self.assertFalse(g4["completed_job_equated_to_refined"])

        # G5 roundtrips & duplicates
        g5 = diag["signals"]["g5_classroom_roundtrips"]
        self.assertEqual(g5["total_units"], 2)
        self.assertEqual(g5["total_complete_roundtrips"], 3)  # rt-1, rt-2, sub-1 (rt-idle excluded!)
        self.assertEqual(g5["zero_roundtrip_units_count"], 1)
        self.assertEqual(g5["zero_roundtrip_rate_pct"], 50.0)
        self.assertEqual(g5["duplicate_submit_count"], 1)
        self.assertEqual(g5["duplicate_schedule_count"], 1)

        # Cohort separation & coverage separation
        self.assertEqual(diag["by_cohort"]["non_question_bank"]["signals"]["g2_open_answer_l1"]["usable_l1_count"], 1)
        self.assertEqual(diag["by_cohort"]["question_bank"]["coverage"]["verified_coverage"]["verified_count"], 1)
        self.assertEqual(diag["by_cohort"]["non_question_bank"]["coverage"]["verified_coverage"]["verified_count"], 0)
        self.assertTrue(diag["coverage"]["teaching_and_verified_separated"])
        self.assertGreaterEqual(diag["coverage"]["teaching_coverage"]["units_with_teaching_feedback"], 2)
        self.assertEqual(diag["coverage"]["verified_coverage"]["verified_pass_rate_pct"], 100.0)

    async def test_db_backed_metacognitive_snapshot_contrast_calibration_and_autonomy(self) -> None:
        uid = await self._create_user("meta_snap_user")
        now = datetime(2026, 12, 12, 12, 0, 0)
        async with self.sessions() as db:
            for idx in (1, 2):
                await record_learning_event(
                    db, uid, "metacognition.calibration.pair", source="coach",
                    occurred_at=now - timedelta(days=5 - idx),
                    payload={
                        "pair_id": f"pair-{idx}",
                        "capability_id": "cap-cache",
                        "prediction_event_id": f"pred-{idx}",
                        "prediction_source": "self_reported_understood",
                        "predicted_understood": True,
                        "subsequent_outcome_event_id": f"fail-{idx}",
                        "subsequent_independent_passed": False,
                        "subsequent_hint_exposure": "none",
                        "outcome_at": to_utc_iso(now - timedelta(days=4 - idx)),
                    },
                )
            await record_learning_event(
                db, uid, "metacognition.autonomy.action", source="coach",
                occurred_at=now - timedelta(days=2),
                payload={
                    "action_event_id": "aut-1", "capability_id": "cap-cache",
                    "action_kind": "picked_counterexample", "actor_authored": True,
                },
            )
            await record_learning_event(
                db, uid, "metacognition.learner_output.snapshot", source="coach",
                occurred_at=now - timedelta(days=3),
                payload={
                    "output_ref": "snap-1", "capability_id": "cap-cache",
                    "covered_points": ["减少查询"], "hint_exposure": "none",
                },
            )
            await record_learning_event(
                db, uid, "metacognition.learner_output.snapshot", source="coach",
                occurred_at=now - timedelta(hours=3),
                payload={
                    "output_ref": "snap-2", "capability_id": "cap-cache",
                    "covered_points": ["减少查询", "更新一致性"], "hint_exposure": "none",
                },
            )
            await db.commit()

        async with self.sessions() as db:
            snap_no_task = await build_g7_metacognitive_snapshot(db, uid, now=now)
            snap_in_task = await build_g7_metacognitive_snapshot(
                db, uid, now=now, current_task_capability_id="cap-cache"
            )
            snap_opted_out = await build_g7_metacognitive_snapshot(
                db, uid, now=now, current_task_capability_id="cap-cache", user_override_text="别再这样提醒"
            )

        # Without current task relevance, contrast is NEVER blasted!
        self.assertIsNone(snap_no_task["before_after_contrast"])
        self.assertIsNotNone(snap_in_task["before_after_contrast"])
        self.assertIn("更新一致性", snap_in_task["before_after_contrast"]["sentence"])
        self.assertEqual(snap_in_task["calibration_gap"]["status"], "suggestion_ready")
        self.assertEqual(snap_in_task["autonomy_progression"]["stage"], "picked_counterexample")
        self.assertTrue(snap_in_task["post_12_dormancy"]["dormant"])

        self.assertEqual(snap_opted_out["calibration_gap"]["status"], "opted_out_by_user")
        self.assertTrue(snap_opted_out["calibration_gap"]["suppress_cross_channel_resend"])

    async def test_k11_sqlite_contract_pairing_dedupe_and_unknowns(self) -> None:
        result = await _run_k11_contract_scenario(self.sessions)
        self.assertEqual(result["planned_only"], 1)
        self.assertEqual(result["interrupted"], 1)
        self.assertEqual(result["complete_chain"], 1)
        self.assertEqual(result["receipt_dupes"], 1)
        self.assertEqual(result["strategy_outcomes"]["contrastive_examples"]["pass_rate_pct"], 100.0)
        self.assertTrue(result["aa_integrity_passed"])
        self.assertEqual(result["g1"]["exposed_count"], 1)
        self.assertEqual(result["g1"]["redirected_count"], 1)
        self.assertEqual(result["g1"]["post_redirect_start_rate_pct"], 100.0)
        self.assertEqual(result["g2_l1"]["attributable_open_answers"], 1)
        self.assertEqual(result["g2_l1"]["revoked_count"], 1)
        self.assertIsNone(result["coverage"]["verified_coverage"]["coverage_rate_pct"])


_PG_URL = os.environ.get("MNEMOX_MEMORY_TEST_POSTGRES_URL") or os.environ.get("TEST_POSTGRES_URL") or ""


@unittest.skipUnless(_PG_URL, "PostgreSQL dual-DB K11 parity requires MNEMOX_MEMORY_TEST_POSTGRES_URL or TEST_POSTGRES_URL")
class K11DualDatabaseParityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        url = make_url(_PG_URL)
        if url.host not in {"127.0.0.1", "localhost", "::1"}:
            raise RuntimeError("Dual-DB K11 test only allows a loopback PostgreSQL database")
        self.tmpdir = tempfile.TemporaryDirectory()
        self.sqlite_engine = create_async_engine(
            f"sqlite+aiosqlite:///{Path(self.tmpdir.name) / 'k11_sqlite.db'}", future=True
        )
        event.listen(self.sqlite_engine.sync_engine, "connect", _configure_sqlite_connection)
        async with self.sqlite_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sqlite_sessions = async_sessionmaker(self.sqlite_engine, expire_on_commit=False)

        self.schema = "k11_test_" + uuid.uuid4().hex
        self.pg_admin = create_async_engine(_PG_URL)
        async with self.pg_admin.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{self.schema}"'))
        self.pg_engine = create_async_engine(
            _PG_URL,
            connect_args={"server_settings": {"search_path": self.schema}},
        )
        async with self.pg_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.pg_sessions = async_sessionmaker(self.pg_engine, expire_on_commit=False)

    async def asyncTearDown(self) -> None:
        await self.sqlite_engine.dispose()
        self.tmpdir.cleanup()
        await self.pg_engine.dispose()
        async with self.pg_admin.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA "{self.schema}" CASCADE'))
        await self.pg_admin.dispose()

    async def test_k11_sqlite_and_postgres_produce_identical_business_results(self) -> None:
        sqlite_res = await _run_k11_contract_scenario(self.sqlite_sessions)
        pg_res = await _run_k11_contract_scenario(self.pg_sessions)
        self.assertEqual(sqlite_res, pg_res)


import pytest
from test_external_connector_migration import (  # noqa: F401
    isolated_database_url,
    migrated_database,
    migrated_database_url,
)


@pytest.mark.asyncio
async def test_k11_migrated_dual_db_contract(migrated_database) -> None:
    """Runs K11 contract against migrated SQLite and disposable PostgreSQL 16 via qa_v21_database.sh."""
    sessions = async_sessionmaker(migrated_database, expire_on_commit=False)
    res = await _run_k11_contract_scenario(sessions)
    assert res["aa_integrity_passed"] is True
    assert res["complete_chain"] == 1
    assert res["planned_only"] >= 1
    assert res["interrupted"] >= 1
    assert res["receipt_dupes"] >= 1


if __name__ == "__main__":
    unittest.main()
