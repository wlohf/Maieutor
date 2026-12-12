"""M7 guarded memory candidate validation and user-scoped persistence.

No network access here. An independently budgeted model adapter may supply JSON,
while this module enforces evidence, redlines, category and write limits.
"""
from __future__ import annotations

import hashlib
import json
import re
from difflib import SequenceMatcher
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.memory import UserMemory
from app.services.coach_redline_service import guard_generated_copy
from app.services.memory_declaration_service import record_automatic_memory_declaration
from app.utils.utc import utc_now_db

A_CATEGORIES = frozenset({"weakness", "progress", "preference", "style", "habit"})
SENSITIVE_CATEGORIES = frozenset({"health", "emotion", "family", "relationship", "finance", "politics", "religion", "medical", "mental_health", "sexuality"})
SENSITIVE_PATTERN = re.compile(
    r"(病史|诊断|抑郁|焦虑症|情感关系|恋爱|分手|家人|父母|政治立场|宗教信仰|资产|收入|债务|银行卡|身份证|住址|家庭情况|health condition|medical history|religious belief|political view|bank account)",
    re.I,
)
NUMERIC_PATTERN = re.compile(r"(?:\d{1,4}(?:[./:-]\d{1,4})*|[一二三四五六七八九十百千]+(?:次|分|题|天|月|年))")
MAX_CANDIDATES = 8
ACTIVITY_SOURCES = frozenset({"review", "chapter_quiz", "assessment_activity"})


def _activity_inference(category: str, value: str, refs: list[dict]) -> bool:
    """Completion can corroborate an activity, never a claim about ability."""
    if category not in {"progress", "weakness"}:
        return False
    activity = [ref for ref in refs if ref["source"].split(":", 1)[0] in ACTIVITY_SOURCES]
    if not activity:
        return False
    if category == "progress" and any(
        value == ref["quote"] and value.startswith(("已完成复习计划", "已完成章节小测", "已提交学习评估"))
        for ref in activity
    ):
        return False
    assessments = [ref for ref in refs if ref["source"].startswith("assessment:") and value in ref["quote"]]
    if category == "progress":
        return not assessments
    return len({ref["source"] for ref in assessments}) < 2


def fingerprint(key: str, value: str) -> str:
    normalized = " ".join((str(key).strip().lower() + "|" + str(value).strip().lower()).split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _value_supported(value: str, refs: list[dict], evidence_by_key: dict) -> bool:
    exact = " ".join(str(evidence_by_key[(r["source"], r["version"])]["quote"]) for r in refs)
    for number in NUMERIC_PATTERN.findall(value):
        if number not in exact:
            return False
    # Prevent writing text wholly unrelated to any cited fact.
    simple = re.sub(r"[\W_\d]+", "", value, flags=re.UNICODE)
    if len(simple) > 10 and not any(simple[:4] in r["quote"] or simple[-4:] in r["quote"] for r in
                                     (evidence_by_key[(x["source"], x["version"])] for x in refs)):
        return False
    return True


def validate_sleep_result(raw: str | dict, evidence: list[dict]) -> dict:
    """Reject invalid shape; drop unsupported/sensitive candidates, never guess references."""
    parsed = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(parsed, dict) or set(parsed) != {"candidates", "journal"}:
        raise ValueError("invalid_sleep_json")
    candidates = parsed["candidates"]
    journal = parsed["journal"]
    if not isinstance(candidates, list) or len(candidates) > MAX_CANDIDATES or not isinstance(journal, str) or len(journal) > 120:
        raise ValueError("invalid_sleep_limits")
    by_ref = {(e["source"], e["version"]): e for e in evidence}
    approved: list[dict] = []
    rejected_inference = False
    dropped_sensitive = 0
    for c in candidates:
        if not isinstance(c, dict) or set(c) != {"key", "value", "category", "evidence_refs", "reason"}:
            continue
        key, value, category, reason = (c.get(name) for name in ("key", "value", "category", "reason"))
        refs = c["evidence_refs"]
        if not all(isinstance(item, str) for item in (key, value, category, reason)):
            continue
        key, value, category, reason = (item.strip() for item in (key, value, category, reason))
        if not key or not value or not reason or len(key) > 100 or len(value) > 240 or len(reason) > 240:
            continue
        if category.lower() in SENSITIVE_CATEGORIES or SENSITIVE_PATTERN.search(key + value):
            dropped_sensitive += 1
            continue
        if not isinstance(refs, list) or not 1 <= len(refs) <= 8:
            continue
        valid_refs = []
        for ref in refs:
            if not isinstance(ref, dict) or set(ref) != {"source", "version", "quote"}:
                break
            evidence_item = by_ref.get((ref["source"], ref["version"]))
            if not evidence_item or not isinstance(ref["quote"], str) or not ref["quote"].strip() or ref["quote"] not in evidence_item["quote"]:
                break
            valid_refs.append(ref)
        else:
            if _activity_inference(category.lower(), value, valid_refs):
                rejected_inference = True
                continue
            if not _value_supported(value, valid_refs, by_ref):
                continue
            _, blocked = guard_generated_copy(value, "")
            if blocked:
                continue
            approved.append({"key": key, "value": value, "category": category.lower(),
                             "evidence_refs": valid_refs, "reason": reason,
                             "fingerprint": fingerprint(key, value)})
    # If every proposed memory was rejected, the model's accompanying journal
    # is not trusted either. Template fallback is deliberately conservative.
    if rejected_inference or (candidates and not approved):
        journal = ""
    # A model cannot introduce new factual dates/figures into a journal.
    cited_text = " ".join(e["quote"] for e in evidence)
    if any(token not in cited_text for token in NUMERIC_PATTERN.findall(journal)):
        journal = ""
    _, blocked = guard_generated_copy(journal, "")
    if blocked:
        journal = ""
    return {"candidates": approved, "journal": journal,
            "dropped_sensitive_count": dropped_sensitive}


def candidate_grade(candidate: dict, evidence: list[dict]) -> str:
    category = candidate["category"]
    if category not in A_CATEGORIES or _activity_inference(category, candidate["value"], candidate["evidence_refs"]):
        return "B"
    by_ref = {(e["source"], e["version"]): e for e in evidence}
    sources = [ref["source"].split(":", 1)[0] for ref in candidate["evidence_refs"]]
    trusted = {"assessment", *ACTIVITY_SOURCES}
    # Autoconfirmation requires a precise recorded learning fact, not merely
    # plausible paraphrasing or repeated chat self-reports. Ambiguous claims
    # remain staged so the learner can correct them before they take effect.
    if not any(source in trusted for source in sources):
        return "B"
    if not any(candidate["value"] in by_ref[(ref["source"], ref["version"])]["quote"]
               for ref in candidate["evidence_refs"]):
        return "B"
    if category == "weakness":
        if len({r["source"] for r in candidate["evidence_refs"] if r["source"].startswith("assessment:")
                and candidate["value"] in r["quote"]}) >= 2:
            return "A"
        if any(source == "assessment" and candidate["value"] in r["quote"] and
               ("未通过" in by_ref[(r["source"], r["version"])]["quote"] or
                "false" in by_ref[(r["source"], r["version"])]["quote"].lower())
               for source, r in zip(sources, candidate["evidence_refs"])):
            return "A"
        return "B"
    return "A"


async def apply_sleep_candidates(db: AsyncSession, *, user_id: int, local_date: date,
                                 verified: dict, evidence: list[dict], now: datetime | None = None) -> dict:
    """Transactional A/B writes. Caller acquires the existing user mutation lock."""
    from app.services.memory_decision_policy import get_daily_decision_budget, is_trivial_wording_diff

    now = now or utc_now_db()
    existing = (await db.scalars(select(UserMemory).where(UserMemory.user_id == user_id)
                .order_by(UserMemory.id.desc()))).all()
    created, staged, suppressed = [], [], []
    _, _, remaining_decisions = await get_daily_decision_budget(db, user_id, now=now)
    limits = {"A": 4, "B": min(2, remaining_decisions)}
    for item in sorted(verified["candidates"], key=lambda c: (-len(c["evidence_refs"]), -len(c["reason"]))):
        fp = item["fingerprint"]
        if any(mem.source_type == "sleep_consolidation" and mem.source_id and
               mem.source_id.endswith(fp[:20]) and mem.review_status == "ignored" and
               mem.last_seen_at and mem.last_seen_at >= now - timedelta(days=30) for mem in existing):
            suppressed.append(fp)
            continue
        # Trivial punctuation/particle-only wording differences refresh the
        # existing fact instead of triggering a Grade B conflict card.
        trivial = next((mem for mem in existing if mem.memory_key == item["key"] and
                        mem.review_status == "confirmed" and is_trivial_wording_diff(mem.memory_value, item["value"])), None)
        if trivial is not None:
            if not trivial.is_locked:
                trivial.last_seen_at = now
            continue
        # Known confirmed facts with the same key but different value cannot
        # be automatically replaced, including by apparently similar wording.
        conflict = next((mem for mem in existing if mem.memory_key == item["key"] and
                         mem.review_status == "confirmed" and mem.memory_value != item["value"]), None)
        def similar(left: str, right: str) -> bool:
            a, b = "".join(left.lower().split()), "".join(right.lower().split())
            if any(token in a != (token in b) for token in ("不", "没", "无", "never", "not")):
                return False
            return a == b or (len(a) >= 6 and len(b) >= 6 and SequenceMatcher(None, a, b).ratio() >= 0.8)
        same = next((mem for mem in existing if (mem.category or "").lower() == item["category"] and
                    similar(mem.memory_value or "", item["value"]) and mem.status in {"active", "staged"}
                    and mem.review_status in {"confirmed", "staged"} and mem is not conflict), None)
        if same:
            if not same.is_locked:
                same.last_seen_at = now
            continue
        grade = candidate_grade(item, evidence)
        if conflict:
            grade = "B"
        if limits[grade] <= 0:
            continue
        limits[grade] -= 1
        mem = UserMemory(user_id=user_id, memory_key=item["key"], memory_value=item["value"],
                         category=item["category"], confidence=0.75, status="active" if grade == "A" else "staged",
                         review_status="confirmed" if grade == "A" else "staged",
                         confirmed_by="auto" if grade == "A" else None, memory_kind="inferred",
                         memory_type="episodic" if grade == "A" else "semantic",
                         source_type="sleep_consolidation", source_id=f"sleep:{local_date}:{fp[:20]}",
                         evidence=json.dumps(item["evidence_refs"], ensure_ascii=False),
                         is_locked=0, last_seen_at=now)
        db.add(mem)
        await db.flush()
        await record_automatic_memory_declaration(db, memory=mem, user_id=user_id, created_by="model", observed_at=now)
        if mem.review_status == "superseded":
            existing.append(mem)
            continue
        if grade == "A":
            created.append(mem.id)
        else:
            staged.append(mem.id)
        existing.append(mem)
    return {"created_memory_ids": created, "staged_memory_ids": staged,
            "suppressed_fingerprints": suppressed}
