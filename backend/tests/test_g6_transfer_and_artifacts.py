"""G6 Acceptance & Dual-DB Contract Suite (C26-C30, D20, K09-K10).

Tier 1 (Pure, 0 DB / 0 LLM / 0 network / explicit UTC):
- Five orthogonal evidence dimensions (independent, never sequential unlock tiers)
- C26: original recall, numeric swap, rephrase, new ID same family after 7 days -> strict transfer = 0
- C27: product search -> policy lookup without method hint vs controls (exposed, hint unknown,
       no criterion, missing exposure history, unverified tags)
- C28: beginner separate worked examples vs same-dimension hidden-name interleaving vs unrelated
       subject blocking + cross-domain analogy shared_principle/key_differences & grants_mastery=False
- C29 & D20: artifact verification decision matrix (AI demo, oral, unattributed, collaborative/unknown
       assistance, partial criterion coverage, full reproducible & human rubric)
- Strict vs legacy metric separation (`compute_strict_transfer_metrics`)

Tier 2 (Dual-DB SQLite + PostgreSQL 16 via `migrated_database`, `site`, `bank`, `clock`):
- K09: assessment metadata binding, revision invalidation, exposure history & C26-C28 DB loop
- K10: L1 non-upgrade, artifact submission idempotency, conflict 409, owner-scoped revocation without
       mutating historical events, preservation of unrelated evidence, deterministic projection rebuild
"""
from __future__ import annotations

from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, func, select

from test_external_connector_migration import (  # noqa: F401
    isolated_database_url,
    migrated_database,
    migrated_database_url,
)
from test_first_party_outcome_loop import (  # noqa: F401
    BASE,
    OUTCOME_EVENT,
    Bank,
    Clock,
    Site,
    bank,
    clock,
    configure_policy,
    question_ref,
    seed_bank,
    site,
    submission,
)

from app.models.concept import Concept, ConceptLink
from app.models.learner_model import LearnerEvidence, UserConceptState
from app.models.learning_event import LearningEvent
from app.models.material import Chapter, Material
from app.models.progress import OutputEvaluation
from app.models.question import Question
from app.services.cross_domain_transfer_service import (
    build_transfer_prompt,
    find_cross_domain_transfer_bridges,
    prepare_interleaving_discrimination,
    public_bridge,
    select_interleaving_discrimination,
    validate_cross_domain_analogy,
)
from app.services.learner_model_service import record_evidence
from app.services.learning_event_service import record_learning_event
from app.services.outcome_question_service import (
    encode_question_transfer_metadata,
    extract_question_transfer_metadata,
    outcome_questions,
)
from app.services.projection_outbox_service import replay_projections
from app.services.transfer_verification_service import (
    ARTIFACT_REVOKED_EVENT,
    ARTIFACT_SOURCE,
    ARTIFACT_VERIFIED_EVENT,
    EVIDENCE_DIMENSIONS,
    ExposureHistoryRecord,
    QuestionTransferMetadata,
    build_orthogonal_evidence_profile,
    classify_transfer_attempt,
    compute_strict_transfer_metrics,
    evaluate_artifact_verification,
    list_artifact_verifications,
    rebuild_artifact_projections,
    record_artifact_verification,
    record_transfer_exposure,
    revoke_artifact_verification,
)
from app.utils.utc import UTC

T0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)


# =====================================================================
# Tier 1: Pure Domain Tests (0 DB, 0 LLM, 0 network, explicit UTC)
# =====================================================================


def test_orthogonal_five_dimensions_independent_and_non_sequential():
    # A learner can directly record unfamiliar_scenario or real_artifact with 0 prior recall/variant.
    unfamiliar_only = classify_transfer_attempt(
        question_id=901,
        prompt_text="员工在试用期请假需查询最新制度并核对生效日期，该如何设计查询？",
        metadata=QuestionTransferMetadata(
            question_family="policy_lookup",
            scenario_key="hr_policy_effective_date",
            constraints=("effective_date", "hybrid_lookup"),
            criterion_version="rubric-v1",
            method_hint_hidden=True,
            tags_verified=True,
        ),
        exposure_history=[],
        exposure_history_complete=True,
        hint_exposure="none",
        passed=True,
        has_credible_criterion=True,
        observed_at=T0,
        capability_ids=(11,),
    )
    assert unfamiliar_only.evidence_dimension == "unfamiliar_scenario"
    assert unfamiliar_only.strict_unfamiliar_transfer is True

    profile = build_orthogonal_evidence_profile([unfamiliar_only])
    assert tuple(profile.keys()) == EVIDENCE_DIMENSIONS
    assert profile["unfamiliar_scenario"] is not None
    assert profile["unfamiliar_scenario"]["passed"] == 1
    # Missing dimensions remain None; never sequential unlock tiers.
    assert profile["original_recall"] is None
    assert profile["same_family_variant"] is None
    assert profile["integrated_application"] is None
    assert profile["real_artifact"] is None

    # Integrated application coordinating multiple capabilities under explicit rubric.
    integrated = classify_transfer_attempt(
        question_id=902,
        prompt_text="兼顾编号精确匹配、口语描述检索与结果一致性验证，给出端到端查询方案。",
        metadata=QuestionTransferMetadata(
            question_family="hybrid_retrieval_integration",
            scenario_key="ecommerce_and_support",
            constraints=("exact_id", "colloquial_query", "result_verification"),
            criterion_version="rubric-int-v1",
            method_hint_hidden=False,
            tags_verified=True,
            requires_multi_capability=True,
        ),
        exposure_history=[],
        exposure_history_complete=True,
        hint_exposure="none",
        passed=True,
        has_credible_criterion=True,
        observed_at=T0 + timedelta(days=1),
        capability_ids=(11, 12, 13),
    )
    assert integrated.evidence_dimension == "integrated_application"
    assert "integrated_application" in integrated.recorded_dimensions
    assert integrated.strict_unfamiliar_transfer is False

    # Artifact only profile without any exam/recall rows.
    art = evaluate_artifact_verification(
        artifact_ref={"repo": "learner/retrieval-service", "commit": "abc123"},
        criterion_version="artifact-rubric-v1",
        verifier_source="reproducible_check",
        covered_criteria=["exact_lookup", "boundary_empty"],
        total_criteria=["exact_lookup", "boundary_empty"],
        verification_passed=True,
        author_attribution="learner_owned",
        assistance_level="none",
        capability_ids=(11,),
    )
    art_profile = build_orthogonal_evidence_profile([art.to_dict()])
    assert art_profile["real_artifact"] is not None
    assert art_profile["real_artifact"]["passed"] == 1
    assert art_profile["original_recall"] is None
    assert art_profile["same_family_variant"] is None


def test_c26_seven_day_recall_and_same_family_variants_never_inflate_strict_transfer():
    day0_exposure = [
        ExposureHistoryRecord(
            question_id=101,
            question_family="sku_lookup",
            scenario_key="ecommerce_sku_lookup",
            prompt_text="查找商品编号 SKU-1002 的当前库存状态",
            prompt_exposed=True,
            solution_exposed=False,
            hint_exposure="none",
            source="first_party_outcome",
            observed_at=T0,
            passed=True,
        )
    ]
    day7 = T0 + timedelta(days=7)

    # 1. Original problem after 7 days
    c_orig = classify_transfer_attempt(
        question_id=101,
        prompt_text="查找商品编号 SKU-1002 的当前库存状态",
        metadata=QuestionTransferMetadata(
            question_family="sku_lookup",
            scenario_key="ecommerce_sku_lookup",
            criterion_version="objective_answer_key_v1",
            method_hint_hidden=True,
            tags_verified=True,
        ),
        exposure_history=day0_exposure,
        hint_exposure="none",
        passed=True,
        has_credible_criterion=True,
        observed_at=day7,
        capability_ids=(1,),
    )
    assert c_orig.evidence_dimension == "original_recall"
    assert c_orig.novelty_status == "original"
    assert c_orig.strict_unfamiliar_transfer is False
    assert c_orig.delay_days == 7.0

    # 2. Numeric/ID swap (even without question_family!) after 7 days
    c_num_swap = classify_transfer_attempt(
        question_id=102,
        prompt_text="查找商品编号 SKU-9988 的当前库存状态",
        metadata=QuestionTransferMetadata(
            question_family=None,
            scenario_key="different_looking_tag",
            criterion_version="objective_answer_key_v1",
            method_hint_hidden=True,
            tags_verified=True,
        ),
        exposure_history=day0_exposure,
        hint_exposure="none",
        passed=True,
        has_credible_criterion=True,
        observed_at=day7,
        capability_ids=(1,),
    )
    assert c_num_swap.evidence_dimension == "same_family_variant"
    assert c_num_swap.novelty_status == "same_family_variant"
    assert c_num_swap.strict_unfamiliar_transfer is False

    # 3. Rephrased same problem within same question_family after 7 days
    c_rephrase = classify_transfer_attempt(
        question_id=103,
        prompt_text="请检索货号 B889 对应商品是否仍有余量",
        metadata=QuestionTransferMetadata(
            question_family="sku_lookup",
            scenario_key="ecommerce_sku_lookup",
            criterion_version="objective_answer_key_v1",
            method_hint_hidden=True,
            tags_verified=True,
        ),
        exposure_history=day0_exposure,
        hint_exposure="none",
        passed=True,
        has_credible_criterion=True,
        observed_at=day7,
        capability_ids=(1,),
    )
    assert c_rephrase.evidence_dimension == "same_family_variant"
    assert c_rephrase.novelty_status == "same_family_variant"
    assert c_rephrase.strict_unfamiliar_transfer is False

    # 4. New question_id in same question_family (even if model suggests a "new" scenario tag!)
    c_new_id = classify_transfer_attempt(
        question_id=104,
        prompt_text="按商品唯一编码获取仓储余量与下架标记",
        metadata=QuestionTransferMetadata.from_any({
            "question_family": "sku_lookup",
            "scenario_key": "model_claimed_new_scenario",
            "criterion_version": "objective_answer_key_v1",
            "method_hint_hidden": True,
            "tags_verified": True,
            "metadata_source": "model_suggested",  # Unverified model tag!
        }),
        exposure_history=day0_exposure,
        hint_exposure="none",
        passed=True,
        has_credible_criterion=True,
        observed_at=day7,
        capability_ids=(1,),
    )
    assert c_new_id.tags_verified is False
    assert c_new_id.evidence_dimension == "same_family_variant"
    assert c_new_id.strict_unfamiliar_transfer is False

    metrics = compute_strict_transfer_metrics([c_orig, c_num_swap, c_rephrase, c_new_id])
    assert metrics["legacy_seven_day_different_question"]["label"] == "七日异题表现"
    assert metrics["legacy_seven_day_different_question"]["denominator"] == 3
    assert metrics["legacy_seven_day_different_question"]["passed"] == 3
    assert metrics["legacy_seven_day_different_question"]["rate"] == 100.0
    # Strict unfamiliar scenario transfer MUST remain 0 with None rate (0 denominator)!
    assert metrics["strict_unfamiliar_transfer"]["passed"] == 0
    assert metrics["strict_unfamiliar_transfer"]["denominator"] == 0
    assert metrics["strict_unfamiliar_transfer"]["rate"] is None
    assert metrics["dimensions"]["original_recall"]["passed"] == 1
    assert metrics["dimensions"]["same_family_variant"]["passed"] == 3
    assert metrics["dimensions"]["unfamiliar_scenario"]["passed"] == 0


def test_c27_unfamiliar_scenario_shift_vs_all_controls():
    prior_product_search = [
        ExposureHistoryRecord(
            question_id=201,
            question_family="product_search",
            scenario_key="ecommerce_product_search",
            prompt_text="根据商品编号与类目筛选在售商品",
            prompt_exposed=True,
            solution_exposed=False,
            hint_exposure="none",
            source="first_party_outcome",
            observed_at=T0,
            passed=True,
        )
    ]
    policy_meta = QuestionTransferMetadata(
        question_family="policy_lookup",
        scenario_key="hr_policy_effective_date",
        constraints=("effective_date_versioning", "no_exact_id_given"),
        criterion_version="rubric-policy-v1",
        method_hint_hidden=True,
        tags_verified=True,
    )
    day5 = T0 + timedelta(days=5)

    # Treatment: product search -> policy lookup, no method hint, verified unseen, independent, credible criterion
    treatment = classify_transfer_attempt(
        question_id=301,
        prompt_text="员工跨城调岗想查最新差旅报销上限，历史版本可能冲突，应如何定位准确条款？",
        metadata=policy_meta,
        exposure_history=prior_product_search,
        exposure_history_complete=True,
        hint_exposure="none",
        passed=True,
        has_credible_criterion=True,
        observed_at=day5,
        capability_ids=(2,),
    )
    assert treatment.evidence_dimension == "unfamiliar_scenario"
    assert treatment.novelty_status == "unfamiliar_verified"
    assert treatment.exposure_checked is True
    assert treatment.strict_unfamiliar_eligible is True
    assert treatment.strict_unfamiliar_transfer is True
    assert treatment.normal_independent_verified is True

    # Control 1: Prior exposed (solution previously exposed in same scenario!)
    exposed_history = [
        *prior_product_search,
        ExposureHistoryRecord(
            question_id=None,
            question_family="policy_lookup_demo",
            scenario_key="hr_policy_effective_date",
            prompt_text="课堂示范：差旅制度版本查询",
            prompt_exposed=True,
            solution_exposed=True,
            hint_exposure="assisted",
            source="worked_example",
            observed_at=T0 + timedelta(days=2),
        ),
    ]
    ctrl_exposed = classify_transfer_attempt(
        question_id=302,
        prompt_text="员工跨城调岗想查最新差旅报销上限，应如何定位条款？",
        metadata=policy_meta,
        exposure_history=exposed_history,
        exposure_history_complete=True,
        hint_exposure="none",
        passed=True,
        has_credible_criterion=True,
        observed_at=day5,
        capability_ids=(2,),
    )
    assert ctrl_exposed.novelty_status == "exposed_prior"
    assert ctrl_exposed.strict_unfamiliar_transfer is False
    assert ctrl_exposed.normal_independent_verified is True  # Weaker verified evidence retained

    # Control 2: Assistance/hint unknown
    ctrl_hint_unknown = classify_transfer_attempt(
        question_id=303,
        prompt_text="员工跨城调岗想查最新差旅报销上限，应如何定位条款？",
        metadata=policy_meta,
        exposure_history=prior_product_search,
        exposure_history_complete=True,
        hint_exposure="unknown",
        passed=True,
        has_credible_criterion=True,
        observed_at=day5,
        capability_ids=(2,),
    )
    assert ctrl_hint_unknown.strict_unfamiliar_transfer is False
    assert ctrl_hint_unknown.normal_independent_verified is False
    assert ctrl_hint_unknown.independence_status == "unknown"
    assert ctrl_hint_unknown.evidence_dimension is None

    # Control 3: No credible criterion
    ctrl_no_criterion = classify_transfer_attempt(
        question_id=304,
        prompt_text="员工跨城调岗想查最新差旅报销上限，应如何定位条款？",
        metadata=QuestionTransferMetadata(
            question_family="policy_lookup",
            scenario_key="hr_policy_effective_date",
            constraints=("effective_date_versioning",),
            criterion_version=None,
            method_hint_hidden=True,
            tags_verified=True,
        ),
        exposure_history=prior_product_search,
        exposure_history_complete=True,
        hint_exposure="none",
        passed=True,
        has_credible_criterion=False,
        observed_at=day5,
        capability_ids=(2,),
    )
    assert ctrl_no_criterion.strict_unfamiliar_transfer is False
    assert ctrl_no_criterion.normal_independent_verified is False

    # Control 4: Missing/incomplete exposure history -> novelty_status="unknown", NEVER failure, retains normal pass!
    ctrl_missing_history = classify_transfer_attempt(
        question_id=305,
        prompt_text="员工跨城调岗想查最新差旅报销上限，应如何定位条款？",
        metadata=policy_meta,
        exposure_history=None,
        exposure_history_complete=False,
        hint_exposure="none",
        passed=True,
        has_credible_criterion=True,
        observed_at=day5,
        capability_ids=(2,),
    )
    assert ctrl_missing_history.exposure_checked is False
    assert ctrl_missing_history.novelty_status == "unknown"
    assert ctrl_missing_history.strict_unfamiliar_eligible is False
    assert ctrl_missing_history.strict_unfamiliar_transfer is False
    assert ctrl_missing_history.normal_independent_verified is True
    assert "exposure_history_missing" in ctrl_missing_history.reasons

    # Control 5: Unverified model-suggested tags OR method hint NOT hidden
    ctrl_unverified_tags = classify_transfer_attempt(
        question_id=306,
        prompt_text="员工跨城调岗想查最新差旅报销上限，应如何定位条款？",
        metadata=QuestionTransferMetadata.from_any({
            "question_family": "policy_lookup",
            "scenario_key": "hr_policy_effective_date",
            "criterion_version": "rubric-policy-v1",
            "method_hint_hidden": True,
            "tags_verified": False,
            "tag_source": "model_suggested",
        }),
        exposure_history=prior_product_search,
        exposure_history_complete=True,
        hint_exposure="none",
        passed=True,
        has_credible_criterion=True,
        observed_at=day5,
        capability_ids=(2,),
    )
    assert ctrl_unverified_tags.novelty_status == "unknown"
    assert ctrl_unverified_tags.strict_unfamiliar_transfer is False
    assert ctrl_unverified_tags.normal_independent_verified is True

    ctrl_hint_leaked = classify_transfer_attempt(
        question_id=307,
        prompt_text="请使用混合检索（倒排+向量）查最新差旅报销上限。",
        metadata=QuestionTransferMetadata(
            question_family="policy_lookup",
            scenario_key="hr_policy_effective_date",
            criterion_version="rubric-policy-v1",
            method_hint_hidden=False,
            tags_verified=True,
        ),
        exposure_history=prior_product_search,
        exposure_history_complete=True,
        hint_exposure="none",
        passed=True,
        has_credible_criterion=True,
        observed_at=day5,
        capability_ids=(2,),
    )
    assert ctrl_hint_leaked.strict_unfamiliar_transfer is False
    assert "method_hint_not_hidden" in ctrl_hint_leaked.reasons

    metrics = compute_strict_transfer_metrics([
        treatment, ctrl_exposed, ctrl_hint_unknown, ctrl_no_criterion,
        ctrl_missing_history, ctrl_unverified_tags, ctrl_hint_leaked,
    ])
    assert metrics["strict_unfamiliar_transfer"] == {
        "label": "陌生情境独立迁移",
        "passed": 1,
        "denominator": 1,
        "rate": 100.0,
    }
    assert metrics["unknown_novelty_count"] == 3  # missing_history, unverified_tags, hint_leaked
    assert metrics["unverified_count"] == 2       # hint_unknown, no_criterion
    assert metrics["normal_independent_verified_count"] == 5
    assert metrics["normal_independent_passed_count"] == 5
    assert metrics["unknown_treated_as_failure"] is False

    # Zero denominator returns None everywhere!
    empty_metrics = compute_strict_transfer_metrics([])
    assert empty_metrics["strict_unfamiliar_transfer"]["rate"] is None
    assert empty_metrics["legacy_seven_day_different_question"]["rate"] is None
    for dim in EVIDENCE_DIMENSIONS:
        assert empty_metrics["dimensions"][dim]["rate"] is None


def test_c28_interleaving_discrimination_and_analogy_guardrails():
    methods = [
        {
            "method_id": "exact_index",
            "name": "精确倒排索引",
            "aliases": ["倒排索引"],
            "discrimination_dimension": "retrieval_strategy",
            "subject": "information_retrieval",
            "confusable_with": ["vector_semantic"],
            "worked_example": "按商品编号 SKU-1002 精确查找库存。",
            "selection_boundary": "存在唯一精确标识符且不能容忍近似误召回时使用。",
            "prompts": [
                {"prompt_id": "ex1", "text": "需要按发票号精确倒排索引定位唯一财务凭证，该如何选择方案？"},
                {"prompt_id": "ex2", "text": "系统只给合同编号，要求零误召回定位原始签署件，请说明方法与依据。"},
            ],
        },
        {
            "method_id": "vector_semantic",
            "name": "语义向量检索",
            "aliases": ["向量检索"],
            "discrimination_dimension": "retrieval_strategy",
            "subject": "information_retrieval",
            "confusable_with": ["exact_index"],
            "worked_example": "用口语问题描述查相近客服条款。",
            "selection_boundary": "用户只提供模糊意图或同义表达、没有精确编号时使用。",
            "prompts": [
                {"prompt_id": "vs1", "text": "用户口语提问'报销超标怎么办'，用语义向量检索还是其他方案？"},
                {"prompt_id": "vs2", "text": "没有条款编号，只能用近似语义描述定位相关制度，请说明选择边界。"},
            ],
        },
    ]

    # 1. Beginner missing preliminary foundation in vector_semantic -> separate worked examples first!
    beginner_plan = select_interleaving_discrimination(
        methods,
        learner_foundations={"exact_index": True, "vector_semantic": False},
        same_dimension=True,
    )
    assert beginner_plan["mode"] == "separate_worked_examples"
    assert beginner_plan["interleaving_allowed"] is False
    assert beginner_plan["hide_method_names"] is False
    assert beginner_plan["missing_foundation_methods"] == ["vector_semantic"]
    assert len(beginner_plan["worked_examples"]) == 2
    assert beginner_plan["worked_examples"][0]["method_id"] == "vector_semantic"  # unlearned first!
    assert beginner_plan["prompts"] == []
    assert beginner_plan["grants_mastery"] is False

    # 2. Learner with foundation in BOTH easily-confused methods (passed original but misselected method)
    ready_plan = select_interleaving_discrimination(
        methods,
        learner_foundations={
            "exact_index": {"has_foundation": True, "original_passed": True, "wrong_method_selected": True},
            "vector_semantic": {"mastery_estimate": 72.0, "attempt_count": 2},
        },
        same_dimension=True,
    )
    assert ready_plan["mode"] == "interleaved_discrimination"
    assert ready_plan["interleaving_allowed"] is True
    assert ready_plan["hide_method_names"] is True
    assert ready_plan["discrimination_dimension"] == "retrieval_strategy"
    assert ready_plan["training_focus"] == "selection_rationale_and_boundaries"
    assert ready_plan["requires_reread_full_chapter"] is False
    assert ready_plan["reason"] == "selection_error_after_familiar_pass"
    assert ready_plan["grants_mastery"] is False
    # Prompts alternate between exact_index and vector_semantic with method names HIDDEN!
    expected_order = [p["expected_method_key"] for p in ready_plan["prompts"]]
    assert expected_order == ["exact_index", "vector_semantic", "exact_index", "vector_semantic"]
    for p in ready_plan["prompts"]:
        visible = p["visible_prompt"]
        assert visible["method_name_hidden"] is True
        assert visible["answer_category_disclosed"] is False
        assert "精确倒排索引" not in visible["prompt_text"]
        assert "语义向量检索" not in visible["prompt_text"]
        assert "倒排索引" not in visible["prompt_text"]
        assert "向量检索" not in visible["prompt_text"]

    # 3. Unrelated subjects / different discrimination dimensions -> NEVER random jump!
    blocked_flag = select_interleaving_discrimination(
        methods,
        learner_foundations={"exact_index": True, "vector_semantic": True},
        same_dimension=False,
    )
    assert blocked_flag["mode"] == "blocked_unrelated_subjects"
    assert blocked_flag["interleaving_allowed"] is False
    assert blocked_flag["random_subject_jump_blocked"] is True

    unrelated_methods = [
        {**methods[0], "discrimination_dimension": "retrieval_strategy", "subject": "computer_science"},
        {
            "method_id": "counterpoint",
            "name": "对位法",
            "discrimination_dimension": "music_composition",
            "subject": "music_theory",
        },
    ]
    blocked_unrelated = select_interleaving_discrimination(
        unrelated_methods,
        learner_foundations={"exact_index": True, "counterpoint": True},
        same_dimension=True,
    )
    assert blocked_unrelated["mode"] == "blocked_unrelated_subjects"
    assert blocked_unrelated["interleaving_allowed"] is False
    assert blocked_unrelated["random_subject_jump_blocked"] is True

    # 4. Cross-domain analogy guardrails: MUST have BOTH shared_principle & key_differences, grants_mastery=False!
    missing_diff = validate_cross_domain_analogy({
        "source_domain": "生物学",
        "source_concept": "突触可塑性",
        "source_material_title": "神经科学",
        "target_domain": "计算机",
        "target_concept": "反向传播",
        "shared_principle": "连接权重随反馈更新",
    })
    assert missing_diff is None
    assert build_transfer_prompt([{"shared_principle": "只有共性无差异"}]) == ""

    valid = validate_cross_domain_analogy({
        "source_domain": "生物学",
        "source_concept": "突触可塑性",
        "source_material_title": "神经科学",
        "target_domain": "计算机",
        "target_concept": "反向传播",
        "shared_principle": "多路输入按权重汇聚并根据反馈调整连接强度",
        "key_differences": ["反向传播依赖全局明确损失梯度，突触可塑性多为局部活动依赖机制"],
        "grants_mastery": True,  # Attempted spoof MUST be forced False!
    })
    assert valid is not None
    assert valid["shared_principle"]
    assert valid["key_differences"]
    assert valid["grants_mastery"] is False
    pub = public_bridge(valid)
    assert pub["grants_mastery"] is False
    assert pub["shared_principle"] == valid["shared_principle"]
    assert pub["key_differences"] == valid["key_differences"]
    prompt = build_transfer_prompt([valid])
    assert "grants_mastery" in prompt and "false" in prompt.lower()


def test_c29_d20_pure_artifact_verification_matrix():
    all_criteria = ["exact_lookup", "semantic_fallback", "date_filter", "edge_empty"]

    # 1. AI demo / mainline case demo -> rejected
    ai_demo = evaluate_artifact_verification(
        artifact_ref={"uri": "demo://mainline-v1", "is_mainline_case": True},
        criterion_version="art-v1",
        verifier_source="reproducible_check",
        covered_criteria=all_criteria,
        total_criteria=all_criteria,
        verification_passed=True,
        author_attribution="ai_demo",
        assistance_level="none",
    )
    assert ai_demo.artifact_status == "rejected_ai_demo"
    assert ai_demo.formal_pass is False
    assert ai_demo.projects_ability_evidence is False
    assert ai_demo.l1_auto_upgraded is False

    # 2. User oral description -> unverified_oral
    oral = evaluate_artifact_verification(
        artifact_ref="chat://turn-88",
        criterion_version="art-v1",
        verifier_source="oral_description",
        covered_criteria=all_criteria,
        total_criteria=all_criteria,
        verification_passed=True,
        author_attribution="learner_owned",
        assistance_level="none",
    )
    assert oral.artifact_status == "unverified_oral"
    assert oral.formal_pass is False
    assert oral.projects_ability_evidence is False

    # 3. Unknown / unattributed author -> unverified_attribution
    unattributed = evaluate_artifact_verification(
        artifact_ref="git://unknown/repo@111",
        criterion_version="art-v1",
        verifier_source="reproducible_check",
        covered_criteria=all_criteria,
        total_criteria=all_criteria,
        verification_passed=True,
        author_attribution="unknown",
        assistance_level="none",
    )
    assert unattributed.artifact_status == "unverified_attribution"
    assert unattributed.formal_pass is False

    # 4. Objective unit test passed BUT assistance_level="unknown" or collaborative -> artifact_verified_independence_unknown
    unknown_assist = evaluate_artifact_verification(
        artifact_ref="git://learner/repo@222",
        criterion_version="art-v1",
        verifier_source="unit_test",
        covered_criteria=all_criteria,
        total_criteria=all_criteria,
        verification_passed=True,
        author_attribution="learner_owned",
        assistance_level="unknown",
    )
    assert unknown_assist.artifact_status == "artifact_verified_independence_unknown"
    assert unknown_assist.result_verified is True
    assert unknown_assist.formal_pass is False
    assert unknown_assist.independent_completion is False
    assert unknown_assist.projects_ability_evidence is False

    collaborative = evaluate_artifact_verification(
        artifact_ref="git://team/repo@333",
        criterion_version="art-v1",
        verifier_source="reproducible_check",
        covered_criteria=all_criteria,
        total_criteria=all_criteria,
        verification_passed=True,
        author_attribution="collaborative",
        assistance_level="collaborative",
    )
    assert collaborative.artifact_status == "artifact_verified_independence_unknown"
    assert collaborative.result_verified is True
    assert collaborative.formal_pass is False
    assert collaborative.independent_completion is False

    # 5. Partial criterion coverage (2 of 4) -> proves ONLY covered_criteria, NEVER whole-project mastery!
    partial = evaluate_artifact_verification(
        artifact_ref="git://learner/repo@444",
        criterion_version="art-v1",
        verifier_source="reproducible_check",
        covered_criteria=["exact_lookup", "edge_empty"],
        total_criteria=all_criteria,
        verification_passed=True,
        author_attribution="learner_owned",
        assistance_level="none",
        capability_ids=(1,),
    )
    assert partial.artifact_status == "artifact_verified_partial"
    assert partial.formal_pass is True
    assert partial.partial_coverage is True
    assert partial.whole_project_mastery is False
    assert partial.proven_criteria == ("exact_lookup", "edge_empty")
    assert partial.unproven_criteria == ("semantic_fallback", "date_filter")
    assert partial.coverage_ratio == 0.5
    assert partial.evidence_score == 0.5

    # 6. Full independent artifact via traceable human rubric review
    full_human = evaluate_artifact_verification(
        artifact_ref="doc://learner/design-doc-v2",
        criterion_version="rubric-v2",
        verifier_source="human_rubric_review",
        covered_criteria=all_criteria,
        total_criteria=all_criteria,
        verification_passed=True,
        author_attribution="learner_owned",
        assistance_level="none",
        capability_ids=(1, 2),
        delay_days=8,
        scenario_novelty="unfamiliar_verified",
    )
    assert full_human.artifact_status == "artifact_verified_independent"
    assert full_human.formal_pass is True
    assert full_human.whole_project_mastery is True
    assert full_human.evidence_score == 1.0
    assert full_human.evidence_dimension == "real_artifact"
    assert set(full_human.recorded_dimensions) == {
        "real_artifact", "unfamiliar_scenario", "integrated_application",
    }


# =====================================================================
# Tier 2: Dual-DB Contract Tests (SQLite + PostgreSQL 16) — K09 & K10
# =====================================================================


@pytest.mark.asyncio
async def test_k09_metadata_binding_exposure_version_change_and_c26_c28_db(site, bank, clock):
    """K09: Assessment material binding, exposure tracking, revision checks & C26-C28 DB loop."""
    async with site.sessions.begin() as db:
        q_orig = await db.get(Question, bank.initial_id)
        q_orig.content = "查找商品编号 SKU-1002 应返回哪类错误？"
        q_orig.explanation = encode_question_transfer_metadata(
            {
                "question_family": "sku_lookup",
                "scenario_key": "ecommerce_sku",
                "constraints": ["exact_sku"],
                "criterion_version": "rubric-sku-v1",
                "method_hint_hidden": False,
                "tags_verified": True,
                "metadata_source": "verified_bank",
            },
            explanation="原题解析",
        )

        # Same-family number-swapped question
        q_variant = Question(
            user_id=1,
            chapter_id=bank.chapter_id,
            content="查找商品编号 SKU-9988 应返回哪类错误？",
            question_type="fill_blank",
            answer="ValueError",
            explanation=encode_question_transfer_metadata(
                {
                    "question_family": "sku_lookup",
                    "scenario_key": "ecommerce_sku",
                    "constraints": ["exact_sku"],
                    "criterion_version": "rubric-sku-v1",
                    "method_hint_hidden": True,
                    "tags_verified": True,
                }
            ),
        )
        # Unverified model-suggested scenario tag question
        q_unverified_tag = Question(
            user_id=1,
            chapter_id=bank.chapter_id,
            content="按合约编号查询档案异常类型是什么？",
            question_type="fill_blank",
            answer="KeyError",
            explanation=encode_question_transfer_metadata(
                {
                    "question_family": "contract_lookup",
                    "scenario_key": "contract_archive",
                    "constraints": ["new_domain"],
                    "criterion_version": "rubric-contract-v1",
                    "method_hint_hidden": True,
                    "tags_verified": True,
                    "metadata_source": "model_suggested",  # MUST force tags_verified=False!
                }
            ),
        )
        # Previously exposed scenario (we will record prior lesson exposure with solution_exposed=True)
        q_exposed = Question(
            user_id=1,
            chapter_id=bank.chapter_id,
            content="财务审批流版本冲突时应返回什么标识？",
            question_type="fill_blank",
            answer="ConflictError",
            explanation=encode_question_transfer_metadata(
                {
                    "question_family": "finance_policy",
                    "scenario_key": "finance_approval_conflict",
                    "constraints": ["version_conflict"],
                    "criterion_version": "rubric-fin-v1",
                    "method_hint_hidden": True,
                    "tags_verified": True,
                }
            ),
        )
        # Genuine unfamiliar scenario (product search -> policy lookup, no method hint, unseen!)
        q_unfamiliar = Question(
            user_id=1,
            chapter_id=bank.chapter_id,
            content="员工试用期请假需定位最新生效制度条款，缺失精确编号时应选什么策略？",
            question_type="fill_blank",
            answer="hybrid_date_filter",
            explanation=encode_question_transfer_metadata(
                {
                    "question_family": "policy_lookup",
                    "scenario_key": "hr_policy_effective_date",
                    "constraints": ["effective_date", "semantic_plus_exact"],
                    "criterion_version": "rubric-policy-v1",
                    "method_hint_hidden": True,
                    "tags_verified": True,
                }
            ),
        )
        db.add_all([q_variant, q_unverified_tag, q_exposed, q_unfamiliar])
        await db.flush()
        variant_id = q_variant.id
        unverified_tag_id = q_unverified_tag.id
        exposed_id = q_exposed.id
        unfamiliar_id = q_unfamiliar.id

        # Record prior lesson exposure for q_exposed's scenario with key solution exposed!
        await record_transfer_exposure(
            db,
            1,
            goal_id=bank.goal_id,
            task_id=bank.task_id,
            capability_ids=[bank.concept_id],
            question_family="finance_policy_demo",
            scenario_key="finance_approval_conflict",
            prompt_text="示范：财务审批流冲突处理",
            solution_exposed=True,
            prompt_exposed=True,
            hint_exposure="assisted",
            source="worked_example",
            observed_at=clock.now(),
            dedupe_key="demo_exposure_finance_conflict",
        )

    # Verify OutcomeQuestion preserves verified metadata and downgrades model-suggested tags!
    qs = await site.questions(bank)
    assert qs[bank.initial_id]["question_family"] == "sku_lookup"
    assert qs[bank.initial_id]["tags_verified"] is True
    assert qs[unverified_tag_id]["tags_verified"] is False
    assert qs[unfamiliar_id]["scenario_key"] == "hr_policy_effective_date"
    assert qs[unfamiliar_id]["method_hint_hidden"] is True
    assert qs[unfamiliar_id]["tags_verified"] is True

    # Day 0: pass original question
    r0 = await site.submit(bank, submission(qs[bank.initial_id], answer="B", hints="none"))
    assert r0.status_code == 200, r0.text
    orig_eval_id = r0.json()["evaluation_id"]
    orig_event_id = r0.json()["source_event_id"]

    # Advance 7 days!
    clock.advance(7)

    # C26: Same-family numeric variant after 7 days -> same_family_variant, strict_unfamiliar_transfer=False
    r_var = await site.submit(bank, submission(qs[variant_id], answer="ValueError", hints="none"))
    assert r_var.status_code == 200, r_var.text

    # Unverified model-suggested tag -> novelty_status="unknown", strict_unfamiliar_transfer=False
    r_unv = await site.submit(bank, submission(qs[unverified_tag_id], answer="KeyError", hints="none"))
    assert r_unv.status_code == 200, r_unv.text

    # Previously exposed scenario -> novelty_status="exposed_prior", strict_unfamiliar_transfer=False
    r_exp = await site.submit(bank, submission(qs[exposed_id], answer="ConflictError", hints="none"))
    assert r_exp.status_code == 200, r_exp.text

    # Genuine unfamiliar scenario -> unfamiliar_scenario + strict_unfamiliar_transfer=True!
    r_unf = await site.submit(bank, submission(qs[unfamiliar_id], answer="hybrid_date_filter", hints="none"))
    assert r_unf.status_code == 200, r_unf.text

    # Question version change (K09 / C30): updating question content changes revision; stale revision -> 409;
    # prior evaluations and LearningEvents are NEVER retroactively rewritten!
    old_unfamiliar_snapshot = dict(qs[unfamiliar_id])
    async with site.sessions.begin() as db:
        q_u = await db.get(Question, unfamiliar_id)
        q_u.content = "员工试用期请假需定位最新生效制度条款（修订版 v2），应选什么策略？"
    stale_attempt = await site.submit(
        bank, submission(old_unfamiliar_snapshot, answer="hybrid_date_filter", hints="none"),
    )
    assert stale_attempt.status_code == 409

    async with site.sessions() as db:
        ev_orig = await db.get(LearningEvent, orig_event_id)
        ev_var = await db.get(LearningEvent, r_var.json()["source_event_id"])
        ev_unv = await db.get(LearningEvent, r_unv.json()["source_event_id"])
        ev_exp = await db.get(LearningEvent, r_exp.json()["source_event_id"])
        ev_unf = await db.get(LearningEvent, r_unf.json()["source_event_id"])

        assert ev_var.event_data["evidence_dimension"] == "same_family_variant"
        assert ev_var.event_data["novelty_status"] == "same_family_variant"
        assert ev_var.event_data["exposure_checked"] is True
        assert ev_var.event_data["strict_unfamiliar_transfer"] is False
        assert ev_var.event_data["delay_days"] >= 7.0

        assert ev_unv.event_data["novelty_status"] == "unknown"
        assert ev_unv.event_data["strict_unfamiliar_transfer"] is False
        assert ev_unv.event_data["normal_independent_verified"] is True

        assert ev_exp.event_data["novelty_status"] == "exposed_prior"
        assert ev_exp.event_data["strict_unfamiliar_transfer"] is False

        assert ev_unf.event_data["evidence_dimension"] == "unfamiliar_scenario"
        assert ev_unf.event_data["novelty_status"] == "unfamiliar_verified"
        assert ev_unf.event_data["exposure_checked"] is True
        assert ev_unf.event_data["question_family"] == "policy_lookup"
        assert ev_unf.event_data["scenario_key"] == "hr_policy_effective_date"
        assert ev_unf.event_data["criterion_version"] == "rubric-policy-v1"
        assert ev_unf.event_data["strict_unfamiliar_transfer"] is True

        # Original Day-0 evaluation & event remained completely unmutated!
        orig_eval_row = await db.get(OutputEvaluation, orig_eval_id)
        assert orig_eval_row.source_ref["question_text"] == "查找商品编号 SKU-1002 应返回哪类错误？"
        assert ev_orig.event_data["evaluation_id"] == orig_eval_id

        # Aggregate strict vs legacy metrics cleanly over the recorded DB events
        metrics = compute_strict_transfer_metrics([
            ev_var.event_data, ev_unv.event_data, ev_exp.event_data, ev_unf.event_data,
        ])
        assert metrics["strict_unfamiliar_transfer"]["passed"] == 1
        assert metrics["strict_unfamiliar_transfer"]["denominator"] == 1
        assert metrics["strict_unfamiliar_transfer"]["rate"] == 100.0
        assert metrics["legacy_seven_day_different_question"]["denominator"] == 4
        assert metrics["legacy_seven_day_different_question"]["passed"] == 4
        assert metrics["unknown_novelty_count"] == 1
        assert metrics["unknown_treated_as_failure"] is False

        # DB-backed C28 interleaving + cross-domain analogy guardrails
        second_concept = Concept(
            user_id=1, name="语义检索策略", name_normalized="语义检索策略", review_status="confirmed",
        )
        db.add(second_concept)
        await db.flush()
        # bank.concept_id now has high mastery; second_concept has 0 mastery -> beginner mode!
        methods_db = [
            {"method_id": "m1", "name": "转换异常判别", "concept_id": bank.concept_id, "discrimination_dimension": "py_errors"},
            {"method_id": "m2", "name": "语义检索策略", "concept_id": second_concept.id, "discrimination_dimension": "py_errors"},
        ]
        plan_db = await prepare_interleaving_discrimination(db, 1, methods_db, same_dimension=True)
        assert plan_db["mode"] == "separate_worked_examples"
        assert plan_db["interleaving_allowed"] is False


@pytest.mark.asyncio
async def test_k10_artifact_verification_idempotency_revocation_and_rebuild(site, bank, clock):
    """K10 (C29, C30, D20): L1 non-upgrade, artifact gates, idempotency, revocation & rebuild."""
    t0 = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
    criteria = ["exact_lookup", "semantic_fallback", "date_filter", "edge_empty"]

    # 1. D20: Multiple prior high-rated L1 open-task signals NEVER auto-upgrade mastery or formal pass!
    async with site.sessions.begin() as db:
        for idx in range(3):
            l1_ev = await record_learning_event(
                db,
                1,
                "practice.answered",
                source="coach_chat",
                payload={"concept_id": bank.concept_id, "verdict": "correct", "evidence_tier": "L1"},
                dedupe_key=f"d20_l1_{idx}",
                occurred_at=t0 - timedelta(days=3 - idx),
            )
            await record_evidence(
                db,
                1,
                bank.concept_id,
                "explanation",
                score=1.0,
                reliability=0.8,
                source_event_id=l1_ev["id"],
                source_type="coach_chat",  # Feedback-only L1!
                source_id=f"l1-{idx}",
                observed_at=t0 - timedelta(days=3 - idx),
                payload={"verification": "unverified", "evidence_tier": "L1"},
            )

    async with site.sessions() as db:
        state_after_l1 = await db.get(UserConceptState, (1, bank.concept_id))
        assert state_after_l1 is not None
        assert state_after_l1.mastery_estimate == 0.0
        assert state_after_l1.attempt_count == 0

    # 2. C29 / D20: Rejected/weaker artifacts NEVER grant formal pass or direct mastery!
    async with site.sessions.begin() as db:
        res_ai = await record_artifact_verification(
            db, 1,
            scope_key="open_task:retrieval_project",
            goal_id=bank.goal_id,
            task_id=bank.task_id,
            capability_ids=[bank.concept_id],
            artifact_ref={"uri": "demo://mainline", "is_mainline_case": True},
            submission_id="sub-ai-demo-1",
            criterion_version="rubric-v1",
            verifier_source="reproducible_check",
            covered_criteria=criteria,
            total_criteria=criteria,
            verification_passed=True,
            author_attribution="ai_demo",
            assistance_level="none",
            observed_at=t0,
        )
        res_oral = await record_artifact_verification(
            db, 1,
            scope_key="open_task:retrieval_project",
            goal_id=bank.goal_id,
            task_id=bank.task_id,
            capability_ids=[bank.concept_id],
            artifact_ref="chat://oral-summary",
            submission_id="sub-oral-1",
            criterion_version="rubric-v1",
            verifier_source="oral_description",
            covered_criteria=criteria,
            total_criteria=criteria,
            verification_passed=True,
            author_attribution="learner_owned",
            assistance_level="none",
            observed_at=t0 + timedelta(minutes=5),
        )
        res_unknown_ind = await record_artifact_verification(
            db, 1,
            scope_key="open_task:retrieval_project",
            goal_id=bank.goal_id,
            task_id=bank.task_id,
            capability_ids=[bank.concept_id],
            artifact_ref="git://learner/retrieval@c1",
            submission_id="sub-unknown-assist-1",
            criterion_version="rubric-v1",
            verifier_source="unit_test",
            covered_criteria=criteria,
            total_criteria=criteria,
            verification_passed=True,
            author_attribution="learner_owned",
            assistance_level="unknown",
            observed_at=t0 + timedelta(minutes=10),
        )
        res_collab = await record_artifact_verification(
            db, 1,
            scope_key="open_task:retrieval_project",
            goal_id=bank.goal_id,
            task_id=bank.task_id,
            capability_ids=[bank.concept_id],
            artifact_ref="git://team/retrieval@c2",
            submission_id="sub-collab-1",
            criterion_version="rubric-v1",
            verifier_source="reproducible_check",
            covered_criteria=criteria,
            total_criteria=criteria,
            verification_passed=True,
            author_attribution="collaborative",
            assistance_level="collaborative",
            observed_at=t0 + timedelta(minutes=15),
        )
        assert res_ai["artifact_status"] == "rejected_ai_demo" and res_ai["formal_pass"] is False
        assert res_oral["artifact_status"] == "unverified_oral" and res_oral["formal_pass"] is False
        assert res_unknown_ind["artifact_status"] == "artifact_verified_independence_unknown"
        assert res_unknown_ind["formal_pass"] is False and res_unknown_ind["result_verified"] is True
        assert res_collab["artifact_status"] == "artifact_verified_independence_unknown"
        assert res_collab["formal_pass"] is False

    async with site.sessions() as db:
        state_still_zero = await db.get(UserConceptState, (1, bank.concept_id))
        assert state_still_zero.mastery_estimate == 0.0
        assert state_still_zero.attempt_count == 0

    # 3. Partial independent artifact (2/4 criteria) -> proves ONLY covered_criteria (mastery=50.0, NEVER 100.0!)
    async with site.sessions.begin() as db:
        res_partial = await record_artifact_verification(
            db, 1,
            scope_key="open_task:retrieval_project",
            goal_id=bank.goal_id,
            task_id=bank.task_id,
            capability_ids=[bank.concept_id],
            artifact_ref="git://learner/retrieval@partial",
            submission_id="sub-partial-1",
            criterion_version="rubric-v1",
            verifier_source="reproducible_check",
            covered_criteria=["exact_lookup", "edge_empty"],
            total_criteria=criteria,
            verification_passed=True,
            author_attribution="learner_owned",
            assistance_level="none",
            observed_at=t0 + timedelta(hours=1),
        )
        assert res_partial["artifact_status"] == "artifact_verified_partial"
        assert res_partial["formal_pass"] is True
        assert res_partial["whole_project_mastery"] is False
        assert res_partial["proven_criteria"] == ["exact_lookup", "edge_empty"]
        assert res_partial["unproven_criteria"] == ["semantic_fallback", "date_filter"]

    async with site.sessions() as db:
        state_partial = await db.get(UserConceptState, (1, bank.concept_id))
        assert state_partial.mastery_estimate == pytest.approx(50.0, abs=0.5)
        assert state_partial.attempt_count == 1

    # 4. Full independent artifact + strict idempotency on repeat upload / retry + 409 on conflict!
    async with site.sessions.begin() as db:
        res_full = await record_artifact_verification(
            db, 1,
            scope_key="open_task:retrieval_project",
            goal_id=bank.goal_id,
            task_id=bank.task_id,
            capability_ids=[bank.concept_id],
            artifact_ref="git://learner/retrieval@full",
            submission_id="sub-full-1",
            criterion_version="rubric-v2",
            verifier_source="human_rubric_review",
            covered_criteria=criteria,
            total_criteria=criteria,
            verification_passed=True,
            author_attribution="learner_owned",
            assistance_level="none",
            observed_at=t0 + timedelta(hours=2),
            delay_days=7,
            scenario_novelty="unfamiliar_verified",
        )
        assert res_full["created"] is True
        assert res_full["artifact_status"] == "artifact_verified_independent"
        assert res_full["whole_project_mastery"] is True

        # Retry / repeat upload with identical submission_id -> idempotent, NO double count!
        res_retry = await record_artifact_verification(
            db, 1,
            scope_key="open_task:retrieval_project",
            goal_id=bank.goal_id,
            task_id=bank.task_id,
            capability_ids=[bank.concept_id],
            artifact_ref="git://learner/retrieval@full",
            submission_id="sub-full-1",
            criterion_version="rubric-v2",
            verifier_source="human_rubric_review",
            covered_criteria=criteria,
            total_criteria=criteria,
            verification_passed=True,
            author_attribution="learner_owned",
            assistance_level="none",
            observed_at=t0 + timedelta(hours=2),
            delay_days=7,
            scenario_novelty="unfamiliar_verified",
        )
        assert res_retry["created"] is False
        assert res_retry["idempotent_replay"] is True
        assert res_retry["event_id"] == res_full["event_id"]

        # Reusing same submission_id with conflicting content -> 409!
        with pytest.raises(HTTPException) as exc_conflict:
            await record_artifact_verification(
                db, 1,
                scope_key="open_task:retrieval_project",
                goal_id=bank.goal_id,
                task_id=bank.task_id,
                capability_ids=[bank.concept_id],
                artifact_ref="git://learner/retrieval@TAMPERED",
                submission_id="sub-full-1",
                criterion_version="rubric-v2",
                verifier_source="human_rubric_review",
                covered_criteria=criteria,
                total_criteria=criteria,
                verification_passed=True,
                author_attribution="learner_owned",
                assistance_level="none",
                observed_at=t0 + timedelta(hours=2),
            )
        assert exc_conflict.value.status_code == 409

    # Also record an unrelated valid objective exam pass on the same concept!
    qs = await site.questions(bank)
    exam_resp = await site.submit(bank, submission(qs[bank.initial_id], answer="B", hints="none"))
    assert exam_resp.status_code == 200, exam_resp.text

    async with site.sessions() as db:
        artifact_ev_count = await db.scalar(
            select(func.count()).select_from(LearnerEvidence).where(
                LearnerEvidence.user_id == 1,
                LearnerEvidence.source_type == ARTIFACT_SOURCE,
            )
        )
        assert artifact_ev_count == 2  # sub-partial-1 + sub-full-1 (NO duplicate from retry!)
        orig_full_event_before = dict((await db.get(LearningEvent, res_full["event_id"])).event_data)

    # 5. Foreign user cannot revoke owner's submission (404)
    async with site.sessions.begin() as db:
        with pytest.raises(HTTPException) as exc_foreign:
            await revoke_artifact_verification(db, 2, "sub-full-1")
        assert exc_foreign.value.status_code == 404

    # 6. Owner revokes sub-full-1: historical event untouched, append-only revoke written,
    #    unrelated valid evidence (sub-partial-1 + objective exam) preserved, replay cannot resurrect!
    async with site.sessions.begin() as db:
        revoked = await revoke_artifact_verification(
            db, 1, "sub-full-1", reason="retracted_by_reviewer", revoked_at=t0 + timedelta(hours=3),
        )
        assert revoked["revoked"] is True
        assert revoked["already_revoked"] is False
        assert revoked["deleted_evidence_rows"] == 1
        assert bank.concept_id in revoked["recomputed_capability_ids"]

        # Historical artifact.verified event was NEVER mutated!
        orig_full_event_after = dict((await db.get(LearningEvent, res_full["event_id"])).event_data)
        assert orig_full_event_after == orig_full_event_before

        # Append-only revocation event exists!
        rev_ev = await db.get(LearningEvent, revoked["revocation_event_id"])
        assert rev_ev is not None and rev_ev.event_type == ARTIFACT_REVOKED_EVENT

        # Replaying revoked submission_id does NOT resurrect it!
        replay_after_revoke = await record_artifact_verification(
            db, 1,
            scope_key="open_task:retrieval_project",
            goal_id=bank.goal_id,
            task_id=bank.task_id,
            capability_ids=[bank.concept_id],
            artifact_ref="git://learner/retrieval@full",
            submission_id="sub-full-1",
            criterion_version="rubric-v2",
            verifier_source="human_rubric_review",
            covered_criteria=criteria,
            total_criteria=criteria,
            verification_passed=True,
            author_attribution="learner_owned",
            assistance_level="none",
            observed_at=t0 + timedelta(hours=2),
            delay_days=7,
            scenario_novelty="unfamiliar_verified",
        )
        assert replay_after_revoke["created"] is False
        assert replay_after_revoke["revoked"] is True

    async with site.sessions() as db:
        # Unrelated valid evidence (sub-partial-1 + objective exam) MUST remain intact!
        remaining_direct = list(await db.scalars(
            select(LearnerEvidence).where(
                LearnerEvidence.user_id == 1,
                LearnerEvidence.concept_id == bank.concept_id,
                LearnerEvidence.evidence_category == "direct",
            ).order_by(LearnerEvidence.id)
        ))
        source_pairs = {(row.source_type, row.source_id) for row in remaining_direct}
        assert (ARTIFACT_SOURCE, "sub-partial-1") in source_pairs
        assert (ARTIFACT_SOURCE, "sub-full-1") not in source_pairs
        assert any(row.source_type == "output_evaluation" for row in remaining_direct)

        active_artifacts = await list_artifact_verifications(db, 1, include_revoked=False)
        assert "sub-full-1" not in {a["submission_id"] for a in active_artifacts}
        assert "sub-partial-1" in {a["submission_id"] for a in active_artifacts}

        all_artifacts = await list_artifact_verifications(db, 1, include_revoked=True)
        metrics = compute_strict_transfer_metrics(all_artifacts)
        assert metrics["revoked_count"] == 1
        assert metrics["dimensions"]["real_artifact"]["passed"] == 1
        assert metrics["dimensions"]["real_artifact"]["partial_passed"] == 1
        assert metrics["dimensions"]["real_artifact"]["independence_unknown"] == 2
        assert metrics["strict_unfamiliar_transfer"]["passed"] == 0  # revoked sub-full-1 excluded!

        state_before_rebuild = await db.get(UserConceptState, (1, bank.concept_id))
        expected_mastery = round(float(state_before_rebuild.mastery_estimate), 4)
        expected_attempts = int(state_before_rebuild.attempt_count)
        assert expected_attempts == 2  # sub-partial-1 + objective exam

    # 7. Deterministic projection rebuild (K10 / C30): delete derived rows, replay outbox + rebuild artifacts!
    async with site.sessions.begin() as db:
        await db.execute(delete(LearnerEvidence).where(LearnerEvidence.user_id == 1))
        await db.execute(delete(UserConceptState).where(UserConceptState.user_id == 1))
        await db.flush()
        await replay_projections(db, 1)
        rebuilt = await rebuild_artifact_projections(db, 1, as_of=t0 + timedelta(hours=4))
        assert rebuilt["skipped_revoked"] == 1
        assert "sub-full-1" in rebuilt["revoked_submissions"]
        assert "sub-partial-1" in rebuilt["active_submissions"]

    async with site.sessions() as db:
        state_after_rebuild = await db.get(UserConceptState, (1, bank.concept_id))
        assert state_after_rebuild is not None
        assert int(state_after_rebuild.attempt_count) == expected_attempts
        assert round(float(state_after_rebuild.mastery_estimate), 4) == pytest.approx(expected_mastery, abs=0.5)

    # 8. D20: A later delayed / novelty artifact check NEVER retroactively rewrites prior answers or events!
    async with site.sessions() as db:
        prior_partial_ev_before = dict((await db.get(LearningEvent, res_partial["event_id"])).event_data)
        prior_exam_eval_before = dict((await db.get(OutputEvaluation, exam_resp.json()["evaluation_id"])).assessment_meta)
    async with site.sessions.begin() as db:
        res_delayed_followup = await record_artifact_verification(
            db, 1,
            scope_key="open_task:retrieval_project",
            goal_id=bank.goal_id,
            task_id=bank.task_id,
            capability_ids=[bank.concept_id],
            artifact_ref="git://learner/retrieval@delayed-v3",
            submission_id="sub-delayed-followup-1",
            criterion_version="rubric-v2",
            verifier_source="reproducible_check",
            covered_criteria=criteria,
            total_criteria=criteria,
            verification_passed=True,
            author_attribution="learner_owned",
            assistance_level="none",
            observed_at=t0 + timedelta(days=9),
            delay_days=9,
            scenario_novelty="unfamiliar_verified",
        )
        assert res_delayed_followup["formal_pass"] is True
    async with site.sessions() as db:
        assert dict((await db.get(LearningEvent, res_partial["event_id"])).event_data) == prior_partial_ev_before
        assert dict((await db.get(OutputEvaluation, exam_resp.json()["evaluation_id"])).assessment_meta) == prior_exam_eval_before


@pytest.mark.asyncio
async def test_k09_delayed_retest_unlock_and_cross_domain_analogy_zero_mastery(site, bank, clock):
    """K09: Delayed retest unlock + transfer classification & cross-domain analogy grants_mastery=False."""
    async with site.sessions.begin() as db:
        q_alt = await db.get(Question, bank.alternate_id)
        q_alt.explanation = encode_question_transfer_metadata(
            {
                "question_family": "policy_type_guard",
                "scenario_key": "policy_schema_validation",
                "constraints": ["strict_type_check", "no_method_hint"],
                "criterion_version": "rubric-retest-v1",
                "method_hint_hidden": True,
                "tags_verified": True,
            }
        )

    qs = await site.questions(bank)
    # Day 0: verified failure on initial question
    fail_resp = await site.submit(bank, submission(qs[bank.initial_id], answer="A", hints="none"))
    assert fail_resp.status_code == 200, fail_resp.text
    orig_id = fail_resp.json()["evaluation_id"]

    # Schedule remediation & delayed retest
    plan = await site.remediate(orig_id)
    retest = plan["retest"]
    assert retest["question_id"] == bank.alternate_id
    for task in plan["created"]:
        done = await site.request("PUT", f"/api/goals/tasks/{task['id']}", json={"status": "completed"})
        assert done.status_code == 200, done.text

    # Before unlock date -> 409 (early unlock blocked!)
    clock.advance(2)
    early = await site.request(
        "POST",
        f"{BASE}/retests/{retest['id']}/answer",
        json={"answer_text": "TypeError", "without_hints": True},
    )
    assert early.status_code == 409

    # Advance 1 more day to reach effective_due_date (remediation due + delay) and submit independently!
    clock.advance(1)
    passed = await site.request(
        "POST",
        f"{BASE}/retests/{retest['id']}/answer",
        json={"answer_text": "TypeError", "without_hints": True},
    )
    assert passed.status_code == 200, passed.text
    retest_event_id = passed.json()["source_ref"]["source_event_id"]

    async with site.sessions() as db:
        retest_ev = await db.get(LearningEvent, retest_event_id)
        assert retest_ev.event_data["evidence_dimension"] == "unfamiliar_scenario"
        assert retest_ev.event_data["novelty_status"] == "unfamiliar_verified"
        assert retest_ev.event_data["exposure_checked"] is True
        assert retest_ev.event_data["strict_unfamiliar_transfer"] is True
        assert retest_ev.event_data["criterion_version"] == "rubric-retest-v1"
        # Earlier Day-0 failure evaluation untouched!
        orig_eval = await db.get(OutputEvaluation, orig_id)
        assert orig_eval.passed is False and orig_eval.score == 0

    # Cross-domain transfer bridge: explicitly states shared_principle + key_differences, grants_mastery=False,
    # and NEVER adds mastery score or LearnerEvidence to target concept!
    now_dt = datetime(2026, 12, 12, 10, 0)
    async with site.sessions.begin() as db:
        m_bio = Material(user_id=1, title="神经科学导论", file_type="md", content="突触可塑性")
        m_cs = Material(user_id=1, title="深度学习基础", file_type="md", content="反向传播")
        db.add_all([m_bio, m_cs])
        await db.flush()
        ch_bio = Chapter(material_id=m_bio.id, title="突触")
        ch_cs = Chapter(material_id=m_cs.id, title="梯度")
        c_bio = Concept(
            user_id=1,
            name="突触可塑性",
            name_normalized="突触可塑性",
            description="神经连接强度随电活动变化",
            review_status="confirmed",
            created_at=now_dt - timedelta(days=10),
        )
        c_cs = Concept(
            user_id=1,
            name="反向传播",
            name_normalized="反向传播",
            description="神经网络权重依据损失函数梯度更新",
            review_status="confirmed",
            created_at=now_dt - timedelta(days=1),
        )
        db.add_all([ch_bio, ch_cs, c_bio, c_cs])
        await db.flush()
        db.add_all([
            ConceptLink(user_id=1, concept_id=c_bio.id, target_type="chapter", target_id=ch_bio.id, link_type="covers"),
            ConceptLink(user_id=1, concept_id=c_cs.id, target_type="chapter", target_id=ch_cs.id, link_type="covers"),
            UserConceptState(
                user_id=1,
                concept_id=c_bio.id,
                mastery_estimate=88.0,
                confidence=0.8,
                forgetting_risk=0.2,
                attempt_count=3,
                correct_count=3,
                hint_count=0,
                last_evidence_at=now_dt - timedelta(days=5),
                model_version="explainable-rules-v1",
            ),
        ])
        await db.flush()
        cs_concept_id = c_cs.id

    async with site.sessions.begin() as db:
        bridges = await find_cross_domain_transfer_bridges(
            db, 1, message="我正在学习神经网络权重和反向传播", now=now_dt,
        )
        assert len(bridges) == 1
        bridge = bridges[0]
        assert bridge["shared_principle"]
        assert bridge["key_differences"] and len(bridge["key_differences"]) >= 1
        assert bridge["grants_mastery"] is False
        # Target concept received ZERO mastery or LearnerEvidence from the analogy!
        assert await db.get(UserConceptState, (1, cs_concept_id)) is None
        cs_ev_count = await db.scalar(
            select(func.count()).select_from(LearnerEvidence).where(
                LearnerEvidence.user_id == 1, LearnerEvidence.concept_id == cs_concept_id,
            )
        )
        assert cs_ev_count == 0

