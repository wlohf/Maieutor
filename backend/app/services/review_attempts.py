"""A review attempt, its state changes and its response commit together."""
import hashlib
import json
from datetime import datetime
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy import select
from app.models.sync import SyncReceipt
from app.models.learning_event import LearningEvent
from app.services.review_equivalence import (
    _opportunity_dedupe_key, claim_review_opportunity_once, update_review_opportunity_receipt,
)
from app.utils.sync import begin_idempotent_operation, complete_idempotent_operation, _canonical_json
from app.utils.mutation_lock import lock_user_mutation
from app.utils.utc import to_db_utc, to_utc_iso


def _receipt_body(body):
    """Keep queued pre-upgrade recall retries compatible with their original receipts."""
    payload = body.model_dump(mode="json")
    if payload.get("expected_due_at") is None:
        payload.pop("expected_due_at", None)
    if "answer_revealed_before_attempt" in payload and payload["answer_revealed_before_attempt"] is None:
        del payload["answer_revealed_before_attempt"]
        if payload["used_hint"] is None:
            if "lineage_explanation" in payload:
                # The old review-center request used False by default. This is
                # only a fingerprint; the event still records unknown as None.
                payload["used_hint"] = False
            else:
                del payload["used_hint"]
    return payload


async def replay_review_attempt(db, user_id, path, body):
    receipt = await db.scalar(select(SyncReceipt).where(
        SyncReceipt.user_id == user_id, SyncReceipt.idempotency_key == str(body.attempt_id)))
    if receipt is None:
        return None
    fingerprint = hashlib.sha256(_canonical_json({"method": "POST", "path": path,
        "body": _receipt_body(body), "if_match": None}).encode()).hexdigest()
    if receipt.fingerprint != fingerprint:
        raise HTTPException(status_code=409, detail="同一次复习不能提交不同答案或评分")
    if receipt.response_body is not None:
        return JSONResponse(status_code=receipt.status_code, content=json.loads(receipt.response_body))
    return None


async def reserve_review_attempt(db, user_id, path, body):
    operation = await begin_idempotent_operation(db, user_id=user_id, idempotency_key=str(body.attempt_id),
        method="POST", path=path, body=_receipt_body(body))
    if operation.replay is None:
        await lock_user_mutation(db, user_id)
    return operation


async def finish_review_attempt(db, operation, response):
    await complete_idempotent_operation(db, operation, response)
    return response


async def completed_opportunity(db, uid: int, kind: str, item_id: int, marker: str):
    key = _opportunity_dedupe_key(kind, str(item_id), marker)
    previous = await db.scalar(select(LearningEvent).where(
        LearningEvent.user_id == uid, LearningEvent.event_type == "review.opportunity_claimed",
        LearningEvent.dedupe_key == key,
    ))
    if previous and (previous.event_data or {}).get("review_event_id"):
        return {"claimed": False, "event_id": previous.id, "receipt": previous.event_data}
    return None


async def claim_page_review(db, uid: int, kind: str, item_id: int, due: datetime, body, now: datetime):
    """Caller holds reserve_review_attempt's owner lock and has refreshed the schedule."""
    expected = to_db_utc(body.expected_due_at) if body.expected_due_at else None
    if expected is not None and expected != due:
        previous = await completed_opportunity(db, uid, kind, item_id, to_utc_iso(expected))
        if previous:
            return previous
        raise HTTPException(409, "复习计划已变更，请重新打开复习")
    if due > now:
        # Legacy clients omit the displayed date. A just-credited classroom or
        # formal opportunity cannot be spent again against the *next* interval.
        if expected is None:
            previous = await db.scalar(select(LearningEvent).where(
                LearningEvent.user_id == uid, LearningEvent.event_type == "review.opportunity_claimed",
                LearningEvent.source.in_(("chat_question_sets", "first_party_outcome")),
                LearningEvent.dedupe_key.startswith(f"opp:{kind}:{item_id}:"),
                LearningEvent.event_data["next_due_at"].as_string() == to_utc_iso(due),
            ).order_by(LearningEvent.id.desc()).limit(1))
            if previous:
                return {"claimed": False, "receipt": previous.event_data}
        # Early manual practice is not a due opportunity.
        return None
    return await claim_review_opportunity_once(
        db, uid, opportunity_kind=kind, opportunity_id=item_id, due_marker=due,
        source="anki_router" if kind == "anki_card" else "review_router",
        attempt_id=str(body.attempt_id), occurred_at=now,
    )


async def complete_page_claim(db, uid: int, claim, event, schedule):
    if claim:
        await update_review_opportunity_receipt(db, uid, claim["event_id"], updates={
            "next_due_at": to_utc_iso(schedule.due_at), "review_event_id": event["id"],
            "scheduler": schedule.algorithm, "repetitions": schedule.repetitions,
        })
