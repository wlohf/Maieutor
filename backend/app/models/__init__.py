"""数据模型"""
from app.models.user import User  # noqa: F401
from app.models.account import SystemSetting, InviteCode, AccountToken, AccountEvent  # noqa: F401
from app.models.account_export import AccountExport  # noqa: F401
from app.models.revoked_session_token import RevokedSessionToken  # noqa: F401
from app.models.chat import ChatProject, ChatProjectMaterial, ChatConversation, ChatMessage, ChatToolCall, ChatActionDraft, ChatExecutionResume  # noqa: F401
from app.models.execution_journal import ChatExecutionEvent  # noqa: F401
from app.models.coach_session_state import CoachSessionBatch, CoachSessionState  # noqa: F401
from app.models.coach_settlement import CoachLessonWakeup, CoachSettlementProposal  # noqa: F401
from app.models.external_chat import (  # noqa: F401
    ExternalChatCheckpoint,
    ExternalChatSession,
    ExternalChatSettings,
    ExternalChatTurn,
)
from app.models.external_connector import ConnectorConnection, ExternalEventInbox  # noqa: F401
from app.models.oauth import OAuthAuthorization, OAuthGrant, OAuthToken  # noqa: F401
from app.models.personal_access_token import PersonalAccessToken  # noqa: F401
from app.models.notification import UserNotification  # noqa: F401
from app.models.ai_issue import AIIssue  # noqa: F401
from app.models.material import Material, Chapter, ChapterPrepJob, ChapterLearningState, MaterialOcrPage, MaterialOcrJob, FolderMindmap, MaterialSortPreference  # noqa: F401
from app.models.learning_handoff import LearningHandoff  # noqa: F401
from app.models.goal import Goal, Task  # noqa: F401
from app.models.outcome import GoalOutcomePolicy, OutcomeRetest  # noqa: F401
from app.models.study_plan_proposal import StudyPlanProposal  # noqa: F401
from app.models.learning_roadmap import DiagnosticRun, LearningRoadmapVersion  # noqa: F401
from app.models.adaptive_schedule import LearningAvailability, LearningDayOverride, ManualStudyTimeEntry  # noqa: F401
from app.models.session import StudySession, Conversation  # noqa: F401
from app.models.question import Question, QuizRecord, WrongQuestion, ReviewSchedule  # noqa: F401
from app.models.note import Note, NoteLink  # noqa: F401
from app.models.note_diagnosis import NoteDiagnosisRecord  # noqa: F401
from app.models.pomodoro import Pomodoro  # noqa: F401
from app.models.daily_plan import DailyPlan  # noqa: F401
from app.models.period_plan import PeriodPlan, PeriodPlanRevision  # noqa: F401
from app.models.ai_settings import AIProviderSetting  # noqa: F401
from app.models.ai_model_capability import AIModelCapability  # noqa: F401
from app.models.ai_model_preference import AIModelPreference, AIToolRouterSetting  # noqa: F401
from app.models.search_settings import AISearchSettings  # noqa: F401
from app.models.search_cache import WebSearchCache  # noqa: F401
from app.models.ai_routing import AIRoutingSetting  # noqa: F401
from app.models.memory import ConversationSummary, MemoryDeclaration, UserMemory, ChatMemoryEvent, MemoryCompactionProposal  # noqa: F401
from app.models.progress import MaterialProfile, OutputEvaluation  # noqa: F401
from app.models.chapter_quiz import ChapterQuizAttempt  # noqa: F401
from app.models.daily_feedback import DayCompletionAck  # noqa: F401
from app.models.motivation import MotivationQuote, MotivationSettings  # noqa: F401
from app.models.user_profile import UserProfile  # noqa: F401
from app.models.learning_event import LearningEvent  # noqa: F401
from app.models.anki import AnkiCard  # noqa: F401
from app.models.sync import SyncReceipt  # noqa: F401
from app.models.agent import AgentActionConfirmation, AgentJob, AgentExecutionLog  # noqa: F401
from app.models.coach import CoachActionAttempt, CoachEvent, CoachNudge, CoachPreference, CoachSkillStats, CoachWorkflow, CoachMetacognitiveInsight  # noqa: F401
from app.models.coach_sleep import CoachJournalEntry, MemorySleepRun  # noqa: F401
from app.models.coach_persona import CoachPersona  # noqa: F401
from app.models.coach_persona_preview import CoachPersonaPreviewUsage  # noqa: F401
from app.models.coach_persona_quote import CoachPersonaQuote  # noqa: F401
from app.models.coach_notice import CoachNoticeState  # noqa: F401
from app.models.note_quote import NoteQuoteUsage  # noqa: F401
from app.models.concept import (  # noqa: F401
    Concept,
    ConceptAlias,
    ConceptAuditEvent,
    ConceptEdge,
    ConceptLink,
    ConceptSourceEvidence,
)
from app.models.prompt_template import PromptTemplate  # noqa: F401
from app.models.chat_skill import ChatSkillDefinition  # noqa: F401
from app.models.retrieval import RetrievalProjection, RetrievalProjectionChunk  # noqa: F401
from app.models.knowledge import (  # noqa: F401
    Claim,
    ClaimConceptLink,
    ClaimEvidence,
    ClaimRelation,
    EntityResolutionCandidate,
    KnowledgeEmbeddingProjection,
    KnowledgeExtractionRun,
    KnowledgeProjectionOutbox,
    KnowledgeSource,
    KnowledgeSourceRevision,
    KnowledgeUnit,
)
from app.models.extraction_budget import ExtractionCall, ExtractionDailyBudget  # noqa: F401
from app.models.learner_model import (  # noqa: F401
    LearnerEvidence,
    ProjectionOutbox,
    ProjectionOutboxRetryPolicy,
    ProjectionOutboxWorkerHeartbeat,
    UserConceptState,
)

from app.models.obsidian_sync_schedule import ObsidianSyncSchedule  # noqa: F401
from app.models.chat_ui_block import ChatUIBlock  # noqa: F401
from app.models.side_thread import ChatSideThread  # noqa: F401
from app.models.anchor_case import AnchorCase, AnchorCaseRevision  # noqa: F401
from app.models.material_distillation import MaterialDistillation  # noqa: F401

from sqlalchemy import event as _event
from sqlalchemy.orm import Session as _Session

# Owner-scoped rows that once fell back to user 1. Older SQLite files still
# carry a column-level DEFAULT 1, so an omitted owner must fail before INSERT
# instead of silently attributing the row to another account.
OWNER_REQUIRED_MODELS = (
    AIProviderSetting, AIRoutingSetting, AnkiCard, ChapterLearningState, ChatConversation, ChatProject,
    ConversationSummary, ChatToolCall, ChatActionDraft, ChatMemoryEvent, DailyPlan, PeriodPlan, PeriodPlanRevision, Goal, LearningEvent, Material, MotivationQuote,
    Note, Question, ReviewSchedule, StudySession, UserMemory, WrongQuestion,
    OutputEvaluation, ChapterQuizAttempt, DayCompletionAck, DiagnosticRun, LearningRoadmapVersion,
    LearningAvailability, LearningDayOverride, ManualStudyTimeEntry, ChatSkillDefinition,
    ConnectorConnection, ExternalEventInbox, ObsidianSyncSchedule, ChatUIBlock, ChatSideThread,
    AnchorCase, AnchorCaseRevision, MaterialDistillation, MaterialSortPreference,
)


@_event.listens_for(_Session, "before_flush")
def _require_row_owner(session, _flush_context, _instances) -> None:
    for instance in session.new:
        if isinstance(instance, OWNER_REQUIRED_MODELS) and instance.user_id is None:
            raise ValueError(f"{type(instance).__name__}.user_id is required")

from app.models.understanding import UnderstandingPreference, Experience, BehavioralHypothesis, HypothesisRevision  # noqa: F401
