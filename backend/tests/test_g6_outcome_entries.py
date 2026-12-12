"""G6 HTTP entry points: live source, display evidence and independent review."""
import hmac
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from test_first_party_outcome_loop import (  # noqa: F401
    BASE, bank, clock, finish_remediation, isolated_database_url, migrated_database,
    migrated_database_url, question_ref, site, submission, verified_failure,
)
from app.config import settings
from app.models.concept import Concept, ConceptLink
from app.models.learner_model import LearnerEvidence, UserConceptState
from app.models.learning_event import LearningEvent
from app.models.material import Material
from app.models.outcome import OutcomeRetest
from app.models.question import Question
from app.models.user import User
from app.services.north_star_metrics_service import build_north_star_metrics
from app.services.outcome_question_service import encode_question_transfer_metadata
from app.services.outcome_service import batch_live_retest_question_ids, live_retest_question
from app.services.transfer_verification_service import ARTIFACT_SOURCE, TRANSFER_EXPOSURE_EVENT
from app.utils.sync import _canonical_json

pytestmark = pytest.mark.asyncio


def bank_review(version="v1", constraints=("date", "owner")):
    return encode_question_transfer_metadata({
        "question_family": "policy", "scenario_key": "policy_lookup", "tags_verified": True,
        "method_hint_hidden": True, "criterion_version": version, "constraints": constraints,
    }, explanation="检查生效日。")


async def test_signed_pinned_retest_uses_normalized_metadata_and_legacy_bytes(site, bank, clock):
    questions = await site.questions(bank)
    async with site.sessions.begin() as db:
        q = await db.get(Question, bank.alternate_id)
        m = await db.get(Material, bank.material_id)
        expected = hmac.digest(settings.SECRET_KEY.encode(), _canonical_json([
            1, m.id, m.content_hash, m.file_hash, q.chapter_id, q.id, q.question_type, q.content, q.options, q.answer,
        ]).encode(), "sha256").hex()
        assert questions[q.id]["revision"] == expected
        q.explanation = bank_review()
    plan = await site.remediate((await verified_failure(site, bank))["evaluation_id"])
    await finish_remediation(site, plan)
    clock.advance(3)
    rid = plan["retest"]["id"]
    for version, live in (("v1", True), ("v2", False)):
        async with site.sessions.begin() as db:
            (await db.get(Question, bank.alternate_id)).explanation = bank_review(version, ["owner", " date ", "date"])
            await db.flush()
            row = await db.get(OutcomeRetest, rid)
            assert bool(await live_retest_question(db, row)) == live
            assert (rid in await batch_live_retest_question_ids(db, [row])) == live
    result = await site.request("POST", f"{BASE}/retests/{rid}/answer", json={"answer_text": "TypeError", "without_hints": True})
    assert result.json()["status"] == "needs_question" and not result.json()["response_text"]


@pytest.mark.parametrize("earlier_view", [False, True])
async def test_rendered_prompt_only_excludes_current_display_and_dedupes(site, bank, earlier_view):
    async with site.sessions.begin() as db:
        (await db.get(Question, bank.initial_id)).explanation = bank_review()
        (await db.get(Question, bank.alternate_id)).explanation = bank_review().replace("policy_lookup", "spoof")
    qs = await site.questions(bank)
    q = qs[bank.initial_id]
    assert q["tags_verified"] and not qs[bank.alternate_id]["tags_verified"]
    path = f"{BASE}/tasks/{bank.task_id}/exposures"
    async with site.sessions() as db:
        assert not await db.scalar(select(LearningEvent.id).where(LearningEvent.event_type == TRANSFER_EXPOSURE_EVENT))
    body = {"question_ref": question_ref(q), "display_id": str(uuid4())}
    assert (await site.request("POST", path, json=body, user_id=2)).status_code == 404
    assert (await site.request("POST", path, json={**body, "solution_exposed": False})).status_code == 422
    if earlier_view:
        assert (await site.request("POST", path, json={**body, "display_id": str(uuid4())})).status_code == 200
    for _ in range(2):
        assert (await site.request("POST", path, json=body)).status_code == 200
    result = await site.submit(bank, {**submission(q, answer="B"), "display_id": body["display_id"]})
    assert result.status_code == 200, result.text
    async with site.sessions() as db:
        events = list(await db.scalars(select(LearningEvent).where(LearningEvent.event_type == TRANSFER_EXPOSURE_EVENT)))
        assert len(events) == 1 + earlier_view and all(not e.event_data.get("prompt_text") for e in events)
        ev = await db.get(LearningEvent, result.json()["source_event_id"])
        assert ev.event_data["strict_unfamiliar_transfer"] is (not earlier_view)
        assert ev.event_data["normal_independent_verified"]
        report = await build_north_star_metrics(db, 1, now=ev.timestamp + timedelta(hours=1))
        assert report["learning_quality"]["strict_scenario_transfer"]["passed"] == int(not earlier_view)
        assert report["cold_start_diagnostics"]["user_cohort"] == "question_bank"
    feedback = await site.request("GET", f"{BASE}/tasks/{bank.task_id}/questions")
    assert feedback.json()["feedback"] == "检查生效日。"
    metrics = await site.request("GET", "/api/analytics/north-star?days=7")
    assert metrics.status_code == 200, metrics.text
    assert metrics.json()["cold_start_diagnostics"]["period"]["days"] == 7
    assert metrics.json()["learning_quality"]["strict_scenario_transfer"]["samples"] == int(not earlier_view)
    assert q["question_text"] not in metrics.text
    shown = await site.request("POST", path, json={**body, "feedback_evaluation_id": result.json()["evaluation_id"]})
    assert shown.status_code == 200 and shown.json()["solution_exposed"]


async def test_real_artifact_owner_submission_external_review_rebuild_and_revoke(site, bank):
    path = f"{BASE}/tasks/{bank.task_id}/artifacts"
    original = await site.submit(bank, submission(answer="我的项目实现与测试"))
    data = {"evaluation_id": original.json()["evaluation_id"], "artifact_ref": "https://example.org/project/commit/abc"}
    assert (await site.request("POST", path, user_id=2, json=data)).status_code == 404
    assert (await site.request("POST", path, json={**data, "assistance_level": "none", "verification_passed": True,
                                                  "criterion_version": "spoof"})).status_code == 422
    pending = (await site.request("POST", path, json=data)).json()
    assert pending["artifact_status"] == "awaiting_review" and not pending["formal_pass"]
    sid = pending["submission_id"]
    assert (await site.request("POST", path, json=data)).json()["submission_id"] == sid
    review_path = f"{BASE}/artifacts/{sid}/review"
    review = {"covered_criteria": ["task_result", "reproduction"], "verification_passed": True,
              "author_attribution": "learner_owned", "assistance_level": "none",
              "artifact_ref": data["artifact_ref"], "review_ref": "https://example.org/reviews/1",
              "criterion_version": pending["criterion_version"]}
    assert (await site.request("POST", review_path, json=review)).status_code == 403
    async with site.sessions.begin() as db:
        for uid in (1, 2):
            (await db.get(User, uid)).is_admin = True
    assert (await site.request("POST", review_path, json=review)).status_code == 403
    assert (await site.request("POST", review_path, json={**review, "criterion_version": "other"}, user_id=2)).status_code == 409
    assert (await site.request("POST", review_path, json={**review, "artifact_ref": "https://example.org/other"}, user_id=2)).status_code == 409
    for _ in range(2):
        res = await site.request("POST", review_path, json=review, user_id=2)
        assert res.status_code == 200, res.text
    rows = (await site.request("GET", path)).json()["items"]
    assert len(rows) == 1 and rows[0]["formal_pass"] and not rows[0]["whole_project_mastery"]
    assert rows[0]["proven_criteria"] == review["covered_criteria"]
    async with site.sessions.begin() as db:
        assert (await db.get(UserConceptState, (1, bank.concept_id))).attempt_count == 1
        await db.execute(delete(LearnerEvidence).where(LearnerEvidence.source_type == ARTIFACT_SOURCE))
    assert (await site.request("POST", path + "/rebuild")).json()["projected_evidence_rows"] == 1
    revoke = f"{path}/{sid}/revoke"
    assert (await site.request("POST", revoke, user_id=2)).status_code == 404
    for _ in range(2):
        assert (await site.request("POST", revoke)).json()["revoked"]
    assert (await site.request("POST", path + "/rebuild")).json()["projected_evidence_rows"] == 0
    assert (await site.request("GET", path)).json()["items"][0]["revoked"]
    async with site.sessions() as db:
        assert (await db.get(UserConceptState, (1, bank.concept_id))).attempt_count == 0
    second = (await site.request("POST", path, json={**data, "artifact_ref": "https://example.org/project/commit/bcd"})).json()
    unknown = await site.request("POST", f"{BASE}/artifacts/{second['submission_id']}/review", user_id=2,
                                 json={**review, "assistance_level": "unknown", "artifact_ref": second["artifact_ref"]["uri"]})
    assert unknown.json()["artifact_status"] == "artifact_verified_independence_unknown"
    assert not unknown.json()["formal_pass"]
    new = (await site.request("POST", path, json={"artifact_ref": "https://example.org/work/new"})).json()
    assert (await site.request("POST", f"{path}/{new['submission_id']}/revoke")).json()["revoked"]
    stale = await site.request("POST", f"{BASE}/artifacts/{new['submission_id']}/review", user_id=2,
                               json={**review, "artifact_ref": new["artifact_ref"]["uri"]})
    assert stale.status_code == 409


async def test_c28_task_discrimination_only_reuses_attempted_methods_and_hides_keys(site, bank):
    async with site.sessions.begin() as db:
        for name, prompt in (("精确检索", "有唯一合同编号时选哪种检索？"), ("语义检索", "只有同义词时选哪种检索？")):
            concept = Concept(user_id=1, name=name, name_normalized=name)
            question = Question(user_id=1, chapter_id=bank.chapter_id, content=prompt, answer=name,
                                question_type="fill_blank", explanation=f"示例中应采用{name}。")
            db.add_all([concept, question])
            await db.flush()
            db.add(ConceptLink(user_id=1, concept_id=concept.id, target_type="question", target_id=question.id))
    path = f"{BASE}/tasks/{bank.task_id}/discrimination"
    assert (await site.request("GET", path, user_id=2)).status_code == 404
    a, b = list((await site.questions(bank)).values())[-2:]
    assert (await site.submit(bank, submission(a, answer="精确检索"))).json()["passed"]
    assert (await site.request("GET", path)).json()["mode"] == "unavailable"
    assert not (await site.submit(bank, submission(b, answer="精确检索"))).json()["passed"]
    examples = (await site.request("GET", path)).json()
    assert examples["mode"] == "separate_worked_examples" and len(examples["worked_examples"]) == 2
    assert not examples["prompts"] and not examples["grants_mastery"]
    assert (await site.submit(bank, submission(b, answer="语义检索"))).json()["passed"]
    response = await site.request("GET", path)
    ready = response.json()
    assert ready["mode"] == "interleaved_discrimination" and len(ready["prompts"]) == 2
    assert not any(key in response.text for key in ("精确检索", "语义检索", "expected_method_key", "method_id", "prompt_id"))
    assert all(p["method_name_hidden"] for p in ready["prompts"])
    async with site.sessions.begin() as db:
        concept = await db.scalar(select(Concept).where(Concept.name == "语义检索"))
        concept.domain_tag = "another-subject"
    assert (await site.request("GET", path)).json()["mode"] == "unavailable"
    async with site.sessions.begin() as db:
        (await db.get(Concept, concept.id)).domain_tag = None
        assert len(list(await db.scalars(select(LearnerEvidence)))) == 3
        (await db.get(Question, b["question_id"])).content = "无关新题"
    assert (await site.request("GET", path)).json()["mode"] == "unavailable"
