"""Auditable ownership policy for service-layer transaction commits.

Most domain and projection functions participate in the caller's unit of work
and may only flush. A small number of workflow coordinators and independent
workers intentionally commit durable checkpoints. Every such method is listed
here so adding an implicit commit becomes an architecture-test failure instead
of an invisible behavior change.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class TransactionOwnerKind(str, Enum):
    """The only supported reasons for a service-layer commit."""

    DURABLE_WORKFLOW = "durable_workflow"
    INDEPENDENT_WORKER = "independent_worker"


@dataclass(frozen=True)
class TransactionOwner:
    kind: TransactionOwnerKind
    rationale: str


TRANSACTION_OWNERS: dict[str, TransactionOwner] = {
    "app.services.chat_titles.generate_and_persist_conversation_title": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Owns the independent post-turn title session and rechecks ownership and the provisional title after model I/O before committing.",
    ),
    "app.services.handoff_refinement.refine_handoff": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Owns the dedicated handoff lease and budget transaction and a version-checked publication transaction; no model I/O in a domain transaction.",
    ),
    "app.services.handoff_refinement.run_due_handoffs": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Owns cancellation of expired or no-longer-owned handoff jobs in its isolated worker session.",
    ),
    "app.services.chat_turn_persistence._checkpoint_turn": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Commits the daily handoff and the learner's explicit next-step edit together so the client can read the checkpoint when streaming ends.",
    ),
    "app.services.chat_turn_persistence.enrich_streamed_chat_turn": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Owns the independent post-turn session; commits compaction, evidence-backed mistake proposals and learning-event checkpoints separately after the core message is durable.",
    ),
    "app.services.coach_persona_quote_service.execute_persona_quote_tool": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Owns a short isolated persona-tool session; commits only the authenticated user's bounded quote-bank save before returning its receipt.",
    ),
    "app.services.coach_tools.execute_coach_read_tool": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Owns an optional isolated web-search cache transaction; commits reusable search results without committing any caller-owned domain changes.",
    ),
    "app.services.model_availability_service.record_model_unavailable_isolated": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Owns a short independent session for the authenticated user's provider/model availability observation, keeping failures separate from the caller transaction.",
    ),
    "app.services.model_availability_service.record_model_available_isolated": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Owns a short independent session to upsert the authenticated user's verified available provider/model state and fresh timestamp without touching the caller transaction.",
    ),
    "app.services.model_availability_service.clear_unavailable_model_isolated": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Owns a short independent recovery update only for that user's previously unavailable provider/model after a successful chat, without a hot-path insert.",
    ),
    "app.services.retrieval_projection_service.RetrievalProjectionService._ingest_locked._flush_progress": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Owns a separate short progress session during external indexing; commits only the matching indexing source version so stale callbacks cannot change newer projections.",
    ),
    "app.services.study_brief_prep_service.run_study_brief_prep_for_user": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Owns short per-user preparation sessions for leases, daily budgets and source-revalidated cache settlement; provider calls run outside lock-holding transactions.",
    ),
    "app.services.coach_sleep_model.process_sleep_day": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Owns a short user-scoped reservation and final journal/memory transaction; it commits the checkpoint before any optional provider request and never holds a database lock across network I/O.",
    ),
    "app.services.coach_sleep_model._finalize_template": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Owns an independent transaction that turns a failed, unauthorized or over-budget overnight model attempt into a truthful template and settles the earlier reserved usage.",
    ),
    "app.services.coach_sleep_service.recover_stale_sleep_runs": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Owns isolated recovery commits for expired overnight receipts so interrupted attempts cannot retry paid requests or lose the evidence-only journal.",
    ),
    'app.services.coach_sleep_model.process_sleep_day': TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        'Owns user-scoped local-day sleep receipts and daily model-budget reservations in short transactions before provider I/O, then commits guarded journal and memory results only after source revalidation.',
    ),
    'app.services.coach_sleep_model._finalize_template': TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        'Owns an independent failure-settlement transaction for the pre-reserved sleep model attempt, writing only a template journal and never creating new memories after a provider error.',
    ),
    'app.services.coach_sleep_service.recover_stale_sleep_runs': TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        'Owns user-locked recovery of abandoned sleep receipts in a standalone short transaction, settling the original model reservation without issuing another paid call.',
    ),
    'app.services.coach_proactive_judgement.prepare_proactive_judgement': TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        'Reserves the user-scoped proactive AI call and shared daily budgets in a short owned transaction before making any external model request.',
    ),
    'app.services.coach_proactive_judgement._settle': TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        'Owns a separate short session to settle the already committed model reservation after success, timeout or invalid output, without holding locks across network I/O.',
    ),
    'app.services.coach_persona_import_service.reserve_preview': TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        'Persona preview checkpoint durably reserves both daily budgets before external model I/O so disconnects, failed calls and request rollbacks cannot refund paid attempts.',
    ),
    'app.services.account_deletion.start_deletion': TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        'Owns an independent session that durably disables an account and records deletion intent before the recoverable cleanup workflow starts.',
    ),
    'app.services.account_deletion.resume_deletion': TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        'Resumes an independently owned deletion workflow and commits verified SQL removal checkpoints before external cleanup or completion.',
    ),
    'app.services.account_export.run_export_job': TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        'Owns independent export job sessions that commit running, completed or failed states around filesystem artifact generation.',
    ),
    'app.services.account_export.cleanup_exports': TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        'Owns a periodic cleanup transaction that persists expired export states after their private artifacts are removed.',
    ),
    'app.services.chapter_quiz_service._provider': TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        'Quiz workflow checkpoint persists any provider credential upgrade before releasing the transaction for external model I/O.',
    ),
    'app.services.chapter_quiz_service._failure': TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        'Quiz workflow failure checkpoint durably records the retryable attempt state after a failed provider call.',
    ),
    'app.services.chapter_quiz_service.start_quiz': TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        'Owns quiz generation checkpoints: reserves an account-scoped attempt before model I/O and saves validated questions afterward.',
    ),
    'app.services.chapter_quiz_service.submit_quiz': TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        'Owns grading checkpoints: commits the reserved submission before model I/O and atomically saves feedback and evidence afterward.',
    ),
    'app.services.coach_answer_feedback.execute_coach_practice_tool': TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        'Uses an independent owned session to persist conversation practice feedback and deduplicated learning evidence before returning the tool receipt.',
    ),
    'app.services.study_session_service.expire_inactive_sessions': TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        'Periodic worker locks and rechecks each learner independently, then commits one stale-session closure before processing the next account.',
    ),
    "app.services.coach_remember.remember_direct_statement": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Uses an independent owned conversation session to atomically save an explicitly requested evidence-backed memory and its review audit before returning a tool result.",
    ),
    "app.services.coach_chat_store.persist_tool_receipts": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Uses an independent short session to durably commit completed or interrupted tool receipts after the chat streaming response has released its request transaction.",
    ),
    "app.services.coach_drafts.create_action_draft": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Owns a separate user-scoped transaction to persist pending tool proposals before emitting draft_created, without modifying any domain learning records.",
    ),
    "app.services.coach_drafts.decide_action_draft": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Explicit authenticated confirmation owns the locked proposal and its domain changes in one atomic transaction, preventing repeated writes on retry.",
    ),
    "app.services.coach_idle_digest_worker.run_idle_digest_iteration": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Owns an independent PostgreSQL advisory-lock transaction per idle conversation; commits a completed digest cursor and facts together after inference succeeds.",
    ),
    "app.services.agent_memory_learning_service.run_agent_memory_learning_if_due": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Owns a separate short session for scheduled learning and commits its checkpoint before releasing the per-user lock; never commits the caller session.",
    ),
    "app.services.understanding_runtime.transaction": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Owns short AgentJob leases, reservations and source-fenced results; external model/graph I/O is outside transactions.",
    ),
    "app.services.chat_progress.save_chat_progress": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Owns an independent short transaction that commits input and partial replies before SSE delivery.",
    ),
    "app.services.retrieval_projection_service.RetrievalProjectionService._finish_version": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Commits a version-fenced projection outcome after external indexing, preserving newer pending updates.",
    ),
    "app.agents.manager.AgentManager.trigger": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Persists a complete synchronous Agent job or its terminal failure before returning.",
    ),
    "app.services.material_service.MaterialService.create_material": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Commits canonical material state before invoking recoverable external vector projection checkpoints.",
    ),
    "app.services.material_service.MaterialService.update_material": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Commits the new canonical material version before rebuilding disposable cross-store projections.",
    ),
    "app.services.material_service.MaterialService.delete_material": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Atomically commits canonical deletion with a durable projection tombstone before external cleanup.",
    ),
    "app.services.retrieval_projection_service.RetrievalProjectionService._ingest_locked": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Persists projection state checkpoints around non-transactional vector-store indexing.",
    ),
    "app.services.retrieval_projection_service.RetrievalProjectionService._forget_locked": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Persists a deletion tombstone and terminal outcome around non-transactional vector cleanup.",
    ),
    "app.services.retrieval_projection_service.RetrievalProjectionService._forget_user_locked": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Finalizes user-scoped SQL projection deletion after external vector cleanup succeeds.",
    ),
    "app.services.retrieval_projection_service.reset_incompatible_vector_collection": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Owns its session under the exclusive configuration lock and commits rebuild flags after the shared vector reset.",
    ),
    "app.services.retrieval_projection_service.RetrievalProjectionService.mark_configuration_stale": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Persists an explicit rebuild-required checkpoint for incompatible projection configurations.",
    ),
    "app.services.agent_job_recovery_service.AgentJobRecoveryWorker.run_once": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Owns its short-lived recovery session and commits recovered terminal job states as one batch.",
    ),
    "app.services.agent_runtime_worker.AgentRuntimeWorker._run_user": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Owns one isolated user-cycle session including scheduling and terminal task state.",
    ),
    "app.services.agent_runtime_worker.AgentRuntimeWorker._record_failure_log": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Uses a fresh session to persist bounded retry state after the failed user transaction was rolled back.",
    ),
    "app.services.projection_outbox_worker.ProjectionOutboxWorker._reconcile_terminal_failures": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Owns a maintenance session that reconciles durable dead-letter state before the next claim cycle.",
    ),
    "app.services.projection_outbox_worker.ProjectionOutboxWorker._process_one_row": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Processes each claimed outbox row in a dedicated transaction to isolate retries and failures.",
    ),
    "app.services.projection_outbox_worker.ProjectionOutboxWorker._persist_heartbeat": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Persists worker liveness through a dedicated short-lived session independent of projection work.",
    ),
    "app.services.knowledge_extraction_worker.KnowledgeExtractionWorker._claim_one": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Commits a short extraction lease before any provider call so process crashes remain recoverable.",
    ),
    "app.services.knowledge_extraction_runtime.ExtractionRuntime._transaction": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Owns short source/lease-fenced Unit checkpoints and call reservations, never provider I/O.",
    ),
    "app.services.knowledge_extraction_worker.KnowledgeExtractionWorker._release_one": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Requeues only the still-owned lease on shutdown while retaining committed Unit checkpoints.",
    ),
    "app.services.knowledge_extraction_worker.KnowledgeExtractionWorker._record_failure": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Uses a fresh transaction to retain bounded retry state after an extraction transaction fails.",
    ),
    "app.services.knowledge_projection_worker.KnowledgeProjectionWorker._claim_one": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Commits a short knowledge projection lease before touching the disposable vector store.",
    ),
    "app.services.knowledge_projection_worker.KnowledgeProjectionWorker._process_one": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Commits one knowledge projection outcome in an isolated retryable transaction.",
    ),
    "app.services.coach_idle_digest_worker._reserve_digest": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Commits a short lease reservation and bounded retry counter before invoking provider I/O.",
    ),
    "app.services.coach_idle_digest_worker.run_digest_job": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Commits the final digest resolution or classified AI failure state in its own worker session.",
    ),
    "app.services.execution_journal.append_execution_event": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Persists each idempotent chat execution journal event in a short isolated session so SSE replay stays durable.",
    ),
    "app.services.roadmap_skill_tools.prepare_roadmap_changes": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Commits an isolated draft roadmap canvas revision inside the skill tool session without activating the formal route.",
    ),
    "app.services.distillation_policy_service.execute_distillation_policy_tool": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Owns an isolated coach-tool session to persist the authenticated user's adaptive distillation, insight, and daily decision-cap policy before returning a receipt.",
    ),
    "app.services.metacognitive_synthesis_service._run_silent_reflection_for_user": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Commits memory compaction and observer insight refresh in separate short worker transactions so LLM synthesis never holds open DB locks.",
    ),
    "app.services.chapter_prep_service.schedule_chapter_prefetch": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Atomically commits chapter focus priority changes and lookahead queue updates under a per-material lock before waking local preparation workers.",
    ),
    "app.services.chapter_prep_worker.ChapterPrepWorker._claim_one": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Owns a short claim session to recover expired leases, fail exhausted retries, and commit a single leased chapter job before subprocess extraction.",
    ),
    "app.services.chapter_prep_worker.ChapterPrepWorker._heartbeat": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Owns a standalone short session to extend an active chapter preparation lease token without interfering with extraction sessions.",
    ),
    "app.services.chapter_prep_worker.ChapterPrepWorker._finish": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Commits token-fenced chapter job completion, preemption requeue, or exponential retry backoff in its own short session.",
    ),
    "app.services.material_service.MaterialService._ensure_chapter_content_locked": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Commits extracted chapter content, sub-chapter splits, whole-book assembly, and incremental SQL chunks after releasing the read transaction during subprocess parsing.",
    ),
    "app.services.retrieval_projection_service.RetrievalProjectionService._upsert_chapter_chunks_locked": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Commits chapter-scoped incremental SQL retrieval chunk updates when invoked directly as a standalone workflow checkpoint.",
    ),
    "app.services.anchor_case_service.execute_anchor_case_tool": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Owns an isolated Coach tool session to commit auto-created, initialized, reconfigured, or evolved anchor-case revisions before returning the tool receipt.",
    ),
    "app.services.chat_mindmaps.create_coach_mindmap": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Owns an isolated Coach tool session to persist the interactive mindmap ChatUIBlock, harvested graph edges, and conversation timestamp before returning its receipt.",
    ),
    "app.services.chat_question_sets.create_coach_question_set": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Owns an isolated Coach tool session to persist the generated in-chat practice question set ChatUIBlock and conversation update before returning its receipt.",
    ),
    "app.services.chat_question_sets.record_question_display": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Persists the execution and exposure receipt together before acknowledging display so subsequent attempts see prior exposure.",
    ),
    "app.services.chat_question_sets.submit_question_set_answers": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Commits accepted answers and idempotent receipts before model I/O; separately caches feedback without risking loss of submitted answers.",
    ),
    "app.services.chat_question_sets.coach_feedback_generator.generate": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Ends the provider-settings transaction after the answer checkpoint and before making the external feedback request.",
    ),
    "app.services.coach_idle_digest_worker.run_idle_settlement_iteration": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Periodic background worker opens an isolated session per idle conversation and commits lossless session settlement checkpoints independently.",
    ),
    "app.services.folder_mindmap_service.export_folder_mindmap_to_note": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Top-level service workflow that persists the exported folder-mindmap summary Note and refreshes its generated identifier before returning the route.",
    ),
    "app.services.folder_mindmap_service.reorganize_folder_mindmap_with_ai": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Top-level service workflow that commits the AI-reorganized FolderMindmap custom outline after external provider synthesis completes.",
    ),
    "app.services.folder_mindmap_service.update_folder_mindmap": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Top-level service workflow that commits explicit folder mindmap material inclusion/exclusion overrides or custom Mermaid edits before refreshing the record.",
    ),
    "app.services.material_workspace_service.auto_prepare_material_workspace": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Commits deterministic chapters, book mindmap, and active material goal before external AI roadmap synthesis, then commits the finalized dynamic roadmap checkpoint.",
    ),
    "app.services.note_diagnosis_service.run_nightly_note_diagnosis_cycle": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Scheduled nightly worker opens a dedicated session per recently active user in their local sleep window and commits newly created note diagnosis probes.",
    ),
    "app.services.pdf_ocr_service._safe_enqueue_material_reindex": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Commits canonical knowledge-source registration and prepared retrieval-projection state for OCR-extracted material content before refreshing SQL chunks and background vectors.",
    ),
    "app.services.pdf_ocr_service.cancel_ocr_job": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Durably commits the user-requested cancelled status on an active MaterialOcrJob before signaling the in-process cooperative cancellation event.",
    ),
    "app.services.pdf_ocr_service.get_ocr_status": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Lazily backfills and commits the detected PDF page_count metadata on legacy materials so subsequent status reads and OCR range validations observe canonical bounds.",
    ),
    "app.services.pdf_ocr_service.run_ocr_job": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Background OCR coordinator uses short isolated sessions to commit synthesized chapters, rebuilt Material.content, and terminal completed or failed job states outside VLM I/O.",
    ),
    "app.services.pdf_ocr_service.run_ocr_job._process_page": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Per-page OCR worker helper commits cached-page hits, page failure diagnostics, or permanent MaterialOcrPage results in short lock-serialized sessions around VLM I/O.",
    ),
    "app.services.pdf_ocr_service.start_material_ocr": TransactionOwner(
        TransactionOwnerKind.DURABLE_WORKFLOW,
        "Durably commits the initial running MaterialOcrJob record before launching the background or inline OCR worker so status polling and cancellation see the job.",
    ),
    "app.services.review_auto_tag_service._run_anki_auto_tag_task": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Detached background task opens its own session with brief retry delays to classify an Anki card and commit generated tags outside the originating request transaction.",
    ),
    "app.services.review_auto_tag_service._run_wrong_question_auto_tag_task": TransactionOwner(
        TransactionOwnerKind.INDEPENDENT_WORKER,
        "Detached background task opens its own session with brief retry delays to classify a wrong question and commit generated tags outside the originating request transaction.",
    ),
}
