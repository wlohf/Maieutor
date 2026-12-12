"""M7 strict validation and A/B rules without any network model."""
import json
from datetime import date

import pytest
from app.services.coach_sleep_memory import (
    candidate_grade, fingerprint, validate_sleep_result,
)
from app.services.coach_sleep_service import _fact


def fixture_evidence():
    return [_fact("assessment", 1, "索引条件总写反，评估未通过", label="评估"),
            _fact("assessment", 2, "索引条件总写反，第二次评估未通过", label="评估"),
            _fact("review", 3, "B树插入已经复习完成", label="复习"),
            _fact("chat_message", 4, "我习惯早上学习索引条件", label="用户原话")]


def candidate(category, key, value, sources):
    evidence = fixture_evidence()
    refs = [{"source": evidence[i]["source"], "version": evidence[i]["version"],
             "quote": evidence[i]["quote"]} for i in sources]
    return {"key": key, "value": value, "category": category,
            "evidence_refs": refs, "reason": "真实记录支持"}


def test_validator_exact_quote_and_version():
    evidence = fixture_evidence()
    proper = candidate("weakness", "索引条件", "索引条件总写反", [0, 1])
    validated = validate_sleep_result({"candidates": [proper], "journal": "索引条件总写反，第二次评估未通过。"}, evidence)
    assert len(validated["candidates"]) == 1
    assert candidate_grade(validated["candidates"][0], evidence) == "A"
    wrong_version = json.loads(json.dumps(proper))
    wrong_version["evidence_refs"][0]["version"] = "bad"
    assert validate_sleep_result({"candidates": [wrong_version], "journal": ""}, evidence)["candidates"] == []
    wrong_quote = json.loads(json.dumps(proper))
    wrong_quote["evidence_refs"][0]["quote"] = "伪造的证明"
    assert validate_sleep_result({"candidates": [wrong_quote], "journal": ""}, evidence)["candidates"] == []


def test_classifier_b_and_sensitive():
    evidence = fixture_evidence()
    preference = candidate("preference", "学习时间", "我习惯早上学习索引条件", [3])
    unknown = candidate("experimental_unknown", "学习时间", "我习惯早上学习索引条件", [3])
    single_chat_progress = candidate("progress", "学习时间", "我习惯早上学习索引条件", [3])
    output = validate_sleep_result({"candidates": [preference, unknown, single_chat_progress], "journal": ""}, evidence)
    assert len(output["candidates"]) == 3
    assert all(candidate_grade(x, evidence) == "B" for x in output["candidates"])
    sensitive = candidate("health", "心理健康", "我抑郁了", [3])
    value = validate_sleep_result({"candidates": [sensitive], "journal": ""}, evidence)
    assert value["dropped_sensitive_count"] == 1
    assert not value["candidates"]


def test_chat_only_or_unquoted_summary_never_auto_confirms():
    evidence = [_fact("chat_message", 100, "我不理解向量检索", label="用户原话"),
                _fact("chat_message", 101, "我不理解向量检索", label="用户原话")]
    refs = [{"source": e["source"], "version": e["version"], "quote": e["quote"]} for e in evidence]
    item = {"key": "向量检索", "value": "我不理解向量检索", "category": "weakness",
            "evidence_refs": refs, "reason": "两次聊天自述"}
    validated = validate_sleep_result({"candidates": [item], "journal": ""}, evidence)
    assert candidate_grade(validated["candidates"][0], evidence) == "B"

    assessment = [_fact("assessment", 20, "RAG 评估得分 48 分，未通过", label="评估")]
    c = {"key": "RAG", "value": "RAG 还没有掌握", "category": "weakness",
         "evidence_refs": [{k: assessment[0][k] for k in ("source", "version", "quote")}],
         "reason": "评估不及格的推断"}
    v = validate_sleep_result({"candidates": [c], "journal": ""}, assessment)
    assert candidate_grade(v["candidates"][0], assessment) == "B"


def test_activity_cannot_confirm_mastery_or_weakness_even_with_mixed_references():
    evidence = [
        _fact("review", 1, "已完成复习计划 1"),
        _fact("chapter_quiz", 2, "章节小测得分 100；结果 {'feedback': '已掌握索引，但不会排序', 'revoked': False}"),
        _fact("chat_message", 3, "已掌握索引。我喜欢短例子"),
        _fact("assessment", 4, "向量检索评估未通过"),
        _fact("assessment", 5, "索引条件写反"),
    ]

    def claim(category, value, *ids):
        return {"key": "索引", "value": value, "category": category, "reason": "整理练习记录",
                "evidence_refs": [{k: evidence[i][k] for k in ("source", "version", "quote")} for i in ids]}

    invalid = [
        claim("progress", "已掌握索引", 1),
        claim("progress", "已掌握索引", 0, 2),
        claim("progress", "已掌握索引", 1, 3),
        claim("weakness", "不会排序", 1),
        claim("weakness", "索引条件写反", 4, 0),
    ]
    assert all(candidate_grade(item, evidence) != "A" for item in invalid)
    valid = [claim("progress", "已完成复习计划 1", 0), claim("preference", "我喜欢短例子", 0, 2)]
    result = validate_sleep_result({"candidates": [*invalid, *valid], "journal": "已掌握索引"}, evidence)
    assert [item["value"] for item in result["candidates"]] == [item["value"] for item in valid]
    assert all(candidate_grade(item, evidence) == "A" for item in result["candidates"])
    assert not result["journal"]


def test_numeric_hallucination_and_redline_fallback():
    evidence = fixture_evidence()
    item = candidate("weakness", "索引条件", "索引条件总写反", [0, 1])
    got = validate_sleep_result({"candidates": [item], "journal": "你完成了99次评估"}, evidence)
    assert got["journal"] == ""
    got = validate_sleep_result({"candidates": [item], "journal": "你不学我就不理你"}, evidence)
    assert got["journal"] == ""
    assert fingerprint(" A ", " B ") == fingerprint("a", "b")


def test_schema_and_caps():
    evidence = fixture_evidence()
    with pytest.raises(ValueError, match="invalid_sleep_json"):
        validate_sleep_result("[]", evidence)
    with pytest.raises(ValueError, match="invalid_sleep_limits"):
        validate_sleep_result({"candidates": [candidate("weakness", "x", "y", [0])] * 9, "journal": ""}, evidence)
    with pytest.raises(ValueError, match="invalid_sleep_limits"):
        validate_sleep_result({"candidates": [], "journal": "a" * 121}, evidence)


@pytest.mark.asyncio
async def test_memory_write_a_b_conflict_lock_and_suppress():
    import app.models  # noqa: F401
    import sqlalchemy as sa
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
    from app.database import Base
    from app.models.memory import UserMemory, MemoryDeclaration
    from app.models.user import User
    from app.services.coach_sleep_memory import apply_sleep_candidates
    from datetime import datetime, timedelta

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as db:
            db.add(User(id=1, username="test_sleep1", email="test_sleep1@example.org", hashed_password="fake"))
            db.add(User(id=2, username="test_sleep2", email="test_sleep2@example.org", hashed_password="fake"))
            await db.commit()
        evidence = fixture_evidence()
        raw = {"candidates": [
            candidate("weakness", "索引条件", "索引条件总写反", [0, 1]),
            candidate("preference", "学习时间", "我习惯早上学习索引条件", [3]),
        ], "journal": ""}
        verified = validate_sleep_result(raw, evidence)
        async with factory() as db:
            result = await apply_sleep_candidates(db, user_id=1, local_date=date(2026, 11, 13),
                                                   verified=verified, evidence=evidence)
            assert len(result["created_memory_ids"]) == 1
            assert len(result["staged_memory_ids"]) == 1
            await db.commit()
            a = await db.get(UserMemory, result["created_memory_ids"][0])
            b = await db.get(UserMemory, result["staged_memory_ids"][0])
            assert (a.status, a.review_status, a.confirmed_by, a.memory_type) == ("active", "confirmed", "auto", "episodic")
            assert (b.status, b.review_status) == ("staged", "staged")
            assert len((await db.scalars(sa.select(MemoryDeclaration).where(MemoryDeclaration.user_id == 1))).all()) == 2
            assert not (await db.scalars(sa.select(UserMemory).where(UserMemory.user_id == 2))).all()
        # Replaying identical facts only refreshes, it must never create new rows.
        async with factory() as db:
            await apply_sleep_candidates(db, user_id=1, local_date=date(2026, 11, 14),
                                         verified=verified, evidence=evidence)
            await db.commit()
            records = (await db.scalars(sa.select(UserMemory).where(UserMemory.user_id == 1))).all()
            assert len([m for m in records if m.memory_key == "索引条件"]) == 1
        # An old locked confirmed value cannot be overwritten. The opposite
        # claim is only staged and the declaration tracks the conflict.
        async with factory() as db:
            a = await db.get(UserMemory, result["created_memory_ids"][0])
            a.is_locked = 1
            a.memory_value = "索引条件完全没有问题"
            from app.services.memory_declaration_service import record_manual_memory_declaration
            await db.flush()
            await record_manual_memory_declaration(db, memory=a, user_id=1)
            await db.commit()
            new_result = await apply_sleep_candidates(db, user_id=1, local_date=date(2026, 11, 15),
                                                       verified=verified, evidence=evidence)
            assert not new_result["created_memory_ids"]
            await db.commit()
            original = await db.get(UserMemory, a.id)
            assert original.memory_value == "索引条件完全没有问题"
            conflict = await db.get(UserMemory, new_result["staged_memory_ids"][0])
            assert conflict.review_status == "staged"
        # User rejection suppresses exactly that fingerprint within 30 days.
        async with factory() as db:
            conflict = await db.get(UserMemory, new_result["staged_memory_ids"][0])
            conflict.status = "ignored"
            conflict.review_status = "ignored"
            from app.utils.utc import utc_now_db
            conflict.last_seen_at = utc_now_db()
            await db.commit()
            recent = await apply_sleep_candidates(db, user_id=1, local_date=date(2026, 11, 16),
                                                   verified=verified, evidence=evidence)
            assert recent["suppressed_fingerprints"]
            assert not recent["created_memory_ids"]
    finally:
        await engine.dispose()
