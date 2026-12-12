"""Provider-independent contracts for the Kernel's owner-scoped read tools."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Callable, Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ToolArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


def _clamp_integer(value, maximum: int):
    return min(value, maximum) if isinstance(value, int) and not isinstance(value, bool) else value


def _clamp_limit(value):
    return _clamp_integer(value, 10)


class SearchArguments(ToolArguments):
    query: str = Field(default="", max_length=2000)
    limit: int = Field(default=5, ge=1, le=10)
    clamp_limit = field_validator('limit', mode='before')(_clamp_limit)


class ListArguments(ToolArguments):
    limit: int = Field(default=5, ge=1, le=10)
    clamp_limit = field_validator('limit', mode='before')(_clamp_limit)


class NameArguments(ToolArguments):
    name: str = Field(min_length=1, max_length=200)


class AssociationArguments(ToolArguments):
    text: str = Field(min_length=1, max_length=4000)
    limit: int = Field(default=5, ge=1, le=10)
    clamp_limit = field_validator('limit', mode='before')(_clamp_limit)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    arguments: type[ToolArguments]
    permission: str = "owner_read"
    risk_level: Literal['read_only', 'pending_write', 'bounded_write'] = 'read_only'
    timeout_seconds: float = 20
    requires_confirmation: bool = False
    version: int = 1
    idempotent: bool = True
    retry_policy: str = "no_automatic_retry"
    kind: Literal['read', 'write_draft', 'memory_direct', 'practice_direct', 'roadmap_draft'] = 'read'
    label: str = ''
    result_cap: int = 8000
    parallel_safe: bool = True
    enabled_when: str | None = None

    def to_dict(self):
        return {"name": self.name, "description": self.description, "version": self.version,
            "input_schema": self.arguments.model_json_schema(),
            "output_schema": {"type": "object", "additionalProperties": True},
            "permission": self.permission, "risk_level": self.risk_level,
            "timeout": self.timeout_seconds, "requires_confirmation": self.requires_confirmation,
            "idempotent": self.idempotent, "retry_policy": self.retry_policy,
            "kind": self.kind, "label": self.label or self.name,
            "result_cap": self.result_cap, "parallel_safe": self.parallel_safe,
            "enabled_when": self.enabled_when}

    def validate(self, args, *, user_id):
        if not isinstance(user_id, int) or user_id <= 0:
            raise ValueError("owner_required")
        return self.arguments.model_validate(args).model_dump()


TOOL_REGISTRY = {spec.name: spec for spec in [
    ToolSpec("search_notes", "按关键词检索我的笔记", SearchArguments),
    ToolSpec("search_materials", "按关键词检索我的学习资料", SearchArguments),
    ToolSpec("search_wrong_questions", "按关键词检索我的错题", SearchArguments),
    ToolSpec("search_memories", "检索关于我的已确认长期记忆", SearchArguments),
    ToolSpec("search_concepts", "检索知识图谱中的概念及关系", SearchArguments),
    ToolSpec("search_learner_state", "检索概念掌握度、置信度和遗忘风险", SearchArguments),
    ToolSpec("get_profile", "获取实际学习记录与缺失说明，不推断人格或效率", ToolArguments),
    ToolSpec("get_today_tasks", "获取我今天的任务", ListArguments),
    ToolSpec("get_recent_feedback", "获取我最近对建议的反馈", ListArguments),
    ToolSpec("concept_neighborhood", "查询某个知识点的图谱邻域", NameArguments),
    ToolSpec("find_associations", "对一段内容做旧知识联想", AssociationArguments),
    ToolSpec("context_retrieve", "检索资料、笔记、记忆及带条件的阶段性行为假设", SearchArguments),
]}


class WebSearchArguments(ToolArguments):
    query: str = Field(min_length=1, max_length=2000)
    limit: int = Field(default=5, ge=1, le=10)
    clamp_limit = field_validator('limit', mode='before')(_clamp_limit)


from app.services.coach_answer_feedback import PracticeResultArguments

COACH_PRACTICE_TOOLS: dict[str, ToolSpec] = {
    'record_practice_result': ToolSpec(
        'record_practice_result',
        '记录用户对上一轮练习的真实作答；只记录本次表现，可撤销，不创建目标或任务',
        PracticeResultArguments, permission='owner_practice', risk_level='bounded_write',
        kind='practice_direct', label='记录本次练习', parallel_safe=False,
    ),
}


# The Kernel continues using TOOL_REGISTRY unchanged. The coach exposes a
# curated subset; the owner is always the authenticated request, never an arg.
COACH_READ_TOOLS: dict[str, ToolSpec] = {
    name: ToolSpec(name=spec.name, description=spec.description,
                   arguments=spec.arguments, permission=spec.permission,
                   timeout_seconds=spec.timeout_seconds,
                   label={
                       'search_notes': '查笔记', 'search_materials': '查资料',
                       'search_wrong_questions': '查错题本', 'search_memories': '查学习记忆',
                       'search_concepts': '查概念', 'search_learner_state': '查掌握度',
                       'get_profile': '查学习画像', 'get_today_tasks': '查今日任务',
                       'get_recent_feedback': '查最近反馈',
                       'concept_neighborhood': '查概念邻域', 'find_associations': '查关联知识',
                   }.get(name, name))
    for name, spec in TOOL_REGISTRY.items() if name != 'context_retrieve'
}
COACH_READ_TOOLS['web_search'] = ToolSpec(
    'web_search', '搜索最新公共网页信息（只在用户开启联网时使用）', WebSearchArguments,
    label='查网页', enabled_when='coach_web_search_enabled')


class MaterialReadArguments(ToolArguments):
    material_id: int = Field(gt=0, description="必填：要阅读的资料ID，必须是正整数")
    chapter_id: int | None = Field(default=None, gt=0, description="可选：按需读取本资料的指定章节")
    offset: int = Field(default=0, ge=0)
    length: int = Field(default=4000, ge=1, le=10000, description="读取字符数，最大10000")

    @field_validator('length', mode='before')
    @classmethod
    def clamp_length(cls, value):
        return _clamp_integer(value, 10000)


class MaterialImageListArguments(ToolArguments):
    material_id: int | None = Field(default=None, ge=1)
    query: str | None = Field(default=None, max_length=200)
    limit: int = Field(default=15, ge=1, le=30)

    @field_validator('limit', mode='before')
    @classmethod
    def clamp_limit(cls, value):
        return _clamp_integer(value, 30)


class MaterialImageInspectArguments(ToolArguments):
    material_id: int = Field(ge=1)
    asset_path: str = Field(default="__file__", max_length=300)
    crop: list[int | float] | None = Field(default=None, min_length=4, max_length=4)

    @field_validator("crop")
    @classmethod
    def validate_crop(cls, value):
        if value is not None:
            x, y, w, h = value
            if not (0 <= x < 1 and 0 <= y < 1 and 0 < w <= 1 and 0 < h <= 1):
                raise ValueError("crop must be normalized [x, y, w, h] with positive size")
        return value


class SearchConversationArguments(ToolArguments):
    query: str = Field(min_length=1, max_length=2000)
    since: str | None = None
    limit: int = Field(default=5, ge=1, le=10)
    clamp_limit = field_validator('limit', mode='before')(_clamp_limit)


class ReadConversationArguments(ToolArguments):
    conversation_id: int = Field(gt=0)
    around_message_id: int | None = Field(default=None, gt=0)
    max_messages: int = Field(default=10, ge=1, le=20)

    @field_validator('max_messages', mode='before')
    @classmethod
    def clamp_max_messages(cls, value):
        return _clamp_integer(value, 20)


class ToolReceiptArguments(ToolArguments):
    record_id: int = Field(gt=0)


class RecentDayArguments(ToolArguments):
    days: Literal[7, 30] = 7


class MemorySearchArguments(SearchArguments):
    material_ids: list[int] = Field(default_factory=list, max_length=20)


class WrongQuestionFilterArguments(SearchArguments):
    mastery_status: Literal['not_mastered', 'partial', 'mastered'] | None = None
    since: str | None = None


class ConceptGraphTraceArguments(ToolArguments):
    concept: str = Field(min_length=1, max_length=120)
    target_concept: str | None = Field(default=None, max_length=120)
    depth: int = Field(default=2, ge=1, le=3)


class FetchUrlArguments(ToolArguments):
    url: str = Field(min_length=10, max_length=2048)


COACH_READ_TOOLS.update({
    'list_material_images': ToolSpec(
        'list_material_images',
        '列出指定资料或用户资料库中可用的原图与文档配图清单，返回标准站内链接（/api/materials/...）、图注/alt、尺寸与所在上下文，便于决定是否调用 inspect_material_image 查看或直接引用原图讲解。',
        MaterialImageListArguments, label='资料配图', result_cap=12000),
    'inspect_material_image': ToolSpec(
        'inspect_material_image',
        '读取并视觉查看资料中的原图或局部区域（支持独立图片、Markdown/HTML 配图和 PDF 内嵌插图；传入归一化 crop=[x, y, w, h] 可放大看清局部细节；SVG 会直接返回矢量源码结构）。',
        MaterialImageInspectArguments, label='资料原图', result_cap=14000),
    'read_material': ToolSpec('read_material', '阅读资料正文：material_id 必填；长 PDF 用 chapter_id 按需提取并阅读指定章，offset 从0开始，length 最大10000字符',
                              MaterialReadArguments, label='读资料原文'),
    'search_conversations': ToolSpec('search_conversations',
        '搜索自己的对话记录，包括已压缩的早期消息', SearchConversationArguments, label='查历史对话'),
    'read_conversation': ToolSpec('read_conversation', '读取一段自己的对话原文',
                                  ReadConversationArguments, label='读历史原文'),
    'get_tool_result': ToolSpec('get_tool_result', '读取前几轮工具结果的详细记录',
                                ToolReceiptArguments, label='复查工具结果', result_cap=32000),
    'get_review_queue': ToolSpec('get_review_queue', '查询近期应复习项目', ListArguments, label='查复习排期'),
    'get_goals_and_plans': ToolSpec('get_goals_and_plans',
                                    '查看学习目标、任务和当天计划', ListArguments, label='查目标计划'),
    'get_study_stats': ToolSpec('get_study_stats', '按用户时区汇总真实学习统计：days=7为本自然周，days=30为含今天的近30个自然日；复习统计为完成次数及去重项目数',
                                RecentDayArguments, label='查学习统计'),
    'fetch_url': ToolSpec('fetch_url', '安全读取指定公网网页正文',
                          FetchUrlArguments, label='读网页', timeout_seconds=25,
                          enabled_when='coach_web_search_enabled'),
    'search_wrong_questions': ToolSpec('search_wrong_questions', '检索错题、按掌握状态和日期筛选',
                                       WrongQuestionFilterArguments, label='查错题本'),
    'search_memories': ToolSpec('search_memories',
        '检索当前有效的长期记忆；候选推测明确标为未确认，可按资料ID限定范围', MemorySearchArguments, label='查学习记忆'),
    'trace_concept_graph': ToolSpec(
        'trace_concept_graph',
        '基于知识图谱诊断某个概念的 1~3 跳前置先修缺口（未学/薄弱前置）、关联概念、后续解锁知识点，以及从已掌握概念到目标概念的可解释学习路径；适合开新主题、学习卡壳排查前置或规划下一步学什么时调用。',
        ConceptGraphTraceArguments, label='图谱路径诊断', result_cap=10000),
    'get_learning_timeline': ToolSpec(
        'get_learning_timeline',
        '查询学习者近期的认知演变时间线（记忆状态的新旧替代轨迹、过往主教练对话里的卡点/误区/突破、以及近期概念掌握度变化）；适合回顾近期学习变化、检查之前踩过的坑或衔接上次学习进度时调用。',
        SearchArguments, label='认知演变时间线', result_cap=10000),
})


class RememberArguments(ToolArguments):
    key: str = Field(min_length=1, max_length=100)
    value: str = Field(min_length=1, max_length=1000)
    category: Literal['preference', 'goal', 'weakness', 'style'] = 'preference'


class PersonaQuoteSearchArguments(ToolArguments):
    query: str = Field(default='', max_length=200)
    scene: Literal['low_motivation', 'frustration', 'comeback', 'breakthrough', 'calm_focus', 'general'] | None = None
    limit: int = Field(default=5, ge=1, le=10)


class SavePersonaQuoteArguments(ToolArguments):
    content: str = Field(min_length=4, max_length=400)
    source: str = Field(default='', max_length=120)
    scene: Literal['low_motivation', 'frustration', 'comeback', 'breakthrough', 'calm_focus', 'general'] = 'general'


COACH_READ_TOOLS['search_persona_quotes'] = ToolSpec(
    'search_persona_quotes',
    '按需检索当前教练人格的专属语录库（仅在用户明确要求查看、引用或核对角色语录时调用，日常答疑无需调用）',
    PersonaQuoteSearchArguments,
    label='查角色语录库',
)
COACH_READ_TOOLS['save_persona_quote'] = ToolSpec(
    'save_persona_quote',
    '仅在用户明确要求把某句台词、书摘或联网搜到的原句收藏进当前教练语录库时保存（独立于学习记忆，不占日常上下文）',
    SavePersonaQuoteArguments,
    permission='owner_write_explicit',
    risk_level='bounded_write',
    kind='memory_direct',
    parallel_safe=False,
    label='收藏角色语录',
)

class PresentQuestionItem(ToolArguments):
    text: str = Field(min_length=1, max_length=1200)
    format: Literal['free_text', 'single_choice', 'boolean'] = 'free_text'
    options: list[str] = Field(default_factory=list, max_length=6)


class PresentQuestionSetArguments(ToolArguments):
    title: str = Field(default='随堂练习', min_length=1, max_length=80)
    questions: list[PresentQuestionItem] = Field(min_length=1, max_length=5)


COACH_READ_TOOLS['remember'] = ToolSpec(
    'remember', '仅当用户本条消息明确要求记住某事实时立即保存；敏感或冲突记忆等待确认',
    RememberArguments, permission='owner_write_explicit', risk_level='bounded_write',
    kind='memory_direct', parallel_safe=False, label='记住用户明确陈述')


class GetDistillationPolicyArguments(ToolArguments):
    pass


class UpdateDistillationPolicyArguments(ToolArguments):
    detail_level: Literal['concise', 'balanced', 'detailed'] | None = None
    digest_guidance: str | None = Field(default=None, max_length=500)
    insight_guidance: str | None = Field(default=None, max_length=500)
    daily_decision_cap: int | None = Field(default=None, ge=1, le=5)
    reason: str = Field(min_length=1, max_length=300)


class GetAnchorCaseArguments(ToolArguments):
    goal_id: int | None = Field(default=None, gt=0)
    include_history: bool = False


class AnchorAlternativeArg(ToolArguments):
    option: str = Field(min_length=1, max_length=100)
    pros: str = Field(default="", max_length=180)
    cons: str = Field(default="", max_length=180)
    why_not_chosen: str = Field(default="", max_length=200)


class AnchorModuleUpdateArg(ToolArguments):
    key: str = Field(min_length=1, max_length=48)
    name: str | None = Field(default=None, max_length=80)
    case_status: Literal["unbuilt", "assumed", "in_progress", "designed", "needs_refactor"] | None = None
    design_decision: str | None = Field(default=None, max_length=500)
    refactor_reason: str | None = Field(default=None, max_length=240)
    concept_names: list[str] | None = Field(default=None, max_length=12)
    considered_alternatives: list[AnchorAlternativeArg] | None = Field(default=None, max_length=6)


class UpdateAnchorCaseArguments(ToolArguments):
    action: Literal["init", "evolve", "refactor", "no_case_change", "reconfigure"] = "evolve"
    goal_id: int | None = Field(default=None, gt=0)
    case_id: int | None = Field(default=None, gt=0)
    title: str | None = Field(default=None, max_length=200)
    goal_summary: str | None = Field(default=None, max_length=1000)
    anchor_mode: Literal["evolving_system", "problem_chain", "recurring_scenario", "framework_only"] | None = None
    origin: Literal["pedagogical_sandbox", "user_real_project"] | None = None
    trigger_problem: str = Field(default="", max_length=600)
    module_updates: list[AnchorModuleUpdateArg] | None = Field(default=None, max_length=12)
    open_tensions: list[str] | None = Field(default=None, max_length=8)
    user_summary: str = Field(default="", max_length=800)
    expected_revision: int | None = Field(default=None, ge=1)
    idempotency_key: str | None = Field(default=None, max_length=120)
    require_confirmation: bool | None = None


COACH_READ_TOOLS['get_anchor_case'] = ToolSpec(
    'get_anchor_case',
    '读取（或在活跃目标尚未建立时自动路由初始化）当前目标的主线演进案例蓝图（含各模块的案例状态、用户真实掌握投影、关键设计决策、备选方案与待解隐患）；'
    '传 include_history=true 可按需查看历史演进 Diff（不默认塞进上下文）。',
    GetAnchorCaseArguments,
    permission='owner_read',
    risk_level='read_only',
    kind='read',
    parallel_safe=True,
    label='查看主线演进案例',
)

COACH_READ_TOOLS['update_anchor_case'] = ToolSpec(
    'update_anchor_case',
    '推进、动态路由切换或记录当前目标的主线演进案例（支持 reconfigure 自动切换模式/骨架、evolve 演进、refactor 推翻重构、no_case_change 原理深化保持版本不变、以及 init 初始化）。'
    '不要让用户手动选择教学模式；涉及关键架构重构或触及用户锁定模块时自动进入待确认草案，绝不静默覆盖用户决策，也不会把案例状态伪造成用户已掌握。',
    UpdateAnchorCaseArguments,
    permission='owner_write_explicit',
    risk_level='bounded_write',
    kind='case_evolution',
    parallel_safe=False,
    label='更新主线演进案例',
)

COACH_READ_TOOLS['get_distillation_policy'] = ToolSpec(
    'get_distillation_policy',
    '读取当前用户的后台摘要提炼详细度、旁观者洞察侧重与每日「需决策」记忆上限策略，用于在调整前确认现状',
    GetDistillationPolicyArguments,
    permission='owner_read',
    risk_level='read_only',
    kind='read',
    parallel_safe=True,
    label='查看提炼与洞察策略',
)

COACH_READ_TOOLS['update_distillation_policy'] = ToolSpec(
    'update_distillation_policy',
    '当用户在对话中反馈摘要/提炼太简略或太啰嗦、旁观者洞察不够深入或方向偏了、或每天「需决策」太多/太少时，'
    '自主在后台调节该用户的提炼详细度（concise/balanced/detailed）、摘要/洞察动态指导语或每日需决策上限（1–5），'
    '无需让用户去翻设置页。未提及的字段留空以保持原值。',
    UpdateDistillationPolicyArguments,
    permission='owner_write_explicit',
    risk_level='bounded_write',
    kind='policy_direct',
    parallel_safe=False,
    label='调整提炼与洞察策略',
)

class MindmapLeafArg(ToolArguments):
    label: str = Field(min_length=1, max_length=80)
    detail: str | None = Field(default=None, max_length=500)
    image_url: str | None = Field(default=None, max_length=300)
    image_label: str | None = Field(default=None, max_length=120)


class MindmapPointArg(ToolArguments):
    label: str = Field(min_length=1, max_length=80)
    detail: str | None = Field(default=None, max_length=500)
    image_url: str | None = Field(default=None, max_length=300)
    image_label: str | None = Field(default=None, max_length=120)
    children: list[MindmapLeafArg] = Field(default_factory=list, max_length=12)


class MindmapSubBranchArg(ToolArguments):
    label: str = Field(min_length=1, max_length=80)
    detail: str | None = Field(default=None, max_length=500)
    image_url: str | None = Field(default=None, max_length=300)
    image_label: str | None = Field(default=None, max_length=120)
    children: list[MindmapPointArg] = Field(default_factory=list, max_length=14)


class MindmapBranchArg(ToolArguments):
    label: str = Field(min_length=1, max_length=80)
    detail: str | None = Field(default=None, max_length=500)
    image_url: str | None = Field(default=None, max_length=300)
    image_label: str | None = Field(default=None, max_length=120)
    children: list[MindmapSubBranchArg] = Field(min_length=1, max_length=14)


class MindmapRelationArg(ToolArguments):
    from_label: str = Field(min_length=1, max_length=80)
    to_label: str = Field(min_length=1, max_length=80)
    label: str = Field(default="", max_length=36)


class PresentMindmapArguments(ToolArguments):
    title: str = Field(min_length=1, max_length=120)
    branches: list[MindmapBranchArg] = Field(min_length=1, max_length=12)
    relations: list[MindmapRelationArg] = Field(default_factory=list, max_length=16)
    material_id: int | None = Field(default=None, gt=0)
    chapter_id: int | None = Field(default=None, gt=0)


COACH_READ_TOOLS['present_question_set'] = ToolSpec(
    'present_question_set',
    '在当前回复下方展示一张交互题卡（1-5 题，支持 free_text 简答、single_choice 单选 2-6 项、boolean 判断 2 项），供学习者直接提交或填入草稿。选项须完整，每项不超过 240 字，超限请重新出题，不要截断。',
    PresentQuestionSetArguments,
    permission='owner_write_explicit',
    risk_level='bounded_write',
    kind='practice_direct',
    parallel_safe=False,
    label='生成交互题卡',
)

COACH_READ_TOOLS['present_mindmap'] = ToolSpec(
    'present_mindmap',
    '在当前回复下方渲染一张交互式结构化思维导图（无需手写 Mermaid 代码块）。要求：'
    '1）章节/主题导图必须展开到第 3~4 层，只提炼核心概念、底层机制、设计原则与权衡关系（严禁只抄小节标题或写“概述/概念介绍”等空泛词；严禁把“实验2-1”“案例演示”“研究延伸”“拓展阅读”“思考题”“参考文献”等非知识点放进导图，若实验体现某机制请只写机制本身）；'
    '2）detail 批注为可选项且必须克制：仅对真正抽象难懂、易混淆、含关键边界/误区或需解释配图的少数重点节点填写（整张导图控制在 ≤25%~30%），名称本身已清晰的普通节点不要填 detail；'
    '3）涉及资料配图时，严禁只写“图2-1”编号，必须关联真实站内 image_url 并在 detail 说明图中内容（无原图时也要在节点/detail 中写清核心结构）；'
    '4）不同分支的知识点若存在因果、依赖或对比关联，用 relations 标出以便画布渲染跨分支关联线。',
    PresentMindmapArguments,
    permission='owner_write_explicit',
    risk_level='bounded_write',
    kind='practice_direct',
    parallel_safe=False,
    label='生成交互思维导图',
)


class CreateNoteArguments(ToolArguments):
    title: str = Field(min_length=1, max_length=120)
    content: str = Field(min_length=1, max_length=8000)
    note_type: Literal['general', 'idea', 'method', 'summary', 'question', 'resource'] = 'general'
    tags: list[str] = Field(default_factory=list, max_length=6)


class DraftTask(ToolArguments):
    title: str = Field(min_length=1, max_length=120)
    description: str = Field(default='', max_length=1000)
    task_type: Literal['learn', 'review', 'practice', 'summarize'] = 'learn'
    planned_date: str | None = Field(default=None, max_length=10)


class CreateGoalTasksArguments(ToolArguments):
    goal_title: str = Field(min_length=1, max_length=120)
    goal_description: str = Field(default='', max_length=1000)
    existing_goal_id: int | None = Field(default=None, gt=0)
    tasks: list[DraftTask] = Field(min_length=1, max_length=12)


class DailyPlanItemsArguments(ToolArguments):
    date: str = Field(min_length=10, max_length=10)
    items: list[DraftTask] = Field(min_length=1, max_length=12)


class PlanOptionArgs(ToolArguments):
    key: Literal['a', 'b', 'c']
    label: str = Field(min_length=1, max_length=20)
    summary: str = Field(min_length=1, max_length=200)
    kind: Literal['chapter_schedule', 'custom_tasks']
    weekdays: list[int] | None = Field(default=None, max_length=7)
    per_session: int | None = Field(default=None, ge=1, le=3)
    start_date: str | None = Field(default=None, max_length=10)
    chapter_ids: list[int] | None = Field(default=None, max_length=60)
    tasks: list[DraftTask] | None = Field(default=None, max_length=30)


class ProposeStudyPlanArguments(ToolArguments):
    goal_title: str = Field(min_length=1, max_length=120)
    goal_description: str = Field(default='', max_length=1000)
    material_id: int | None = Field(default=None, gt=0)
    existing_goal_id: int | None = Field(default=None, gt=0)
    options: list[PlanOptionArgs] = Field(min_length=1, max_length=3)
    recommended_key: Literal['a', 'b', 'c']


class DraftReviewCard(ToolArguments):
    front: str = Field(min_length=1, max_length=4000)
    back: str = Field(min_length=1, max_length=4000)
    tags: str = Field(default='', max_length=255)


class CreateReviewCardsArguments(ToolArguments):
    cards: list[DraftReviewCard] = Field(min_length=1, max_length=12)


class AddWrongQuestionArguments(ToolArguments):
    content: str = Field(min_length=1, max_length=4000)
    chapter_id: int | None = Field(default=None, gt=0)
    answer: str = Field(default='', max_length=4000)
    explanation: str = Field(default='', max_length=6000)
    knowledge_point: str = Field(default='', max_length=100)


COACH_DRAFT_TOOLS: dict[str, ToolSpec] = {
    spec.name: spec for spec in [
        ToolSpec('create_note', '创建一条待用户确认的学习笔记草案',
                 CreateNoteArguments, kind='write_draft', risk_level='pending_write',
                 requires_confirmation=True, parallel_safe=False, label='准备笔记草案'),
        ToolSpec('create_goal_tasks', '仅为用户已明确指定的少量任务生成确认草案，不用于长期学习计划',
                 CreateGoalTasksArguments, kind='write_draft', risk_level='pending_write',
                 requires_confirmation=True, parallel_safe=False, label='准备任务草案'),
        ToolSpec('propose_study_plan', '比较 2–3 种学习节奏或项目方案，先展示完整日期和任务；用户确认前绝不建立 Goal/Task',
                 ProposeStudyPlanArguments, kind='write_draft', risk_level='pending_write',
                 requires_confirmation=True, parallel_safe=False, label='准备学习方案'),
        ToolSpec('add_daily_plan_items', '准备向今天的计划中增加任务',
                 DailyPlanItemsArguments, kind='write_draft', risk_level='pending_write',
                 requires_confirmation=True, parallel_safe=False, label='准备今日计划草案'),
        ToolSpec('create_review_cards', '准备新的正反面复习卡片',
                 CreateReviewCardsArguments, kind='write_draft', risk_level='pending_write',
                 requires_confirmation=True, parallel_safe=False, label='准备复习卡草案'),
        ToolSpec('add_wrong_question', '准备新错题草案，用户确认后才收入错题本',
                 AddWrongQuestionArguments, kind='write_draft', risk_level='pending_write',
                 requires_confirmation=True, parallel_safe=False, label='准备错题草案'),
    ]
}


class GetLearningRoadmapArguments(ToolArguments):
    goal_id: int | None = Field(default=None, gt=0)
    focus_node_key: str | None = Field(default=None, max_length=100)


class RoadmapEditOperation(ToolArguments):
    action: Literal[
        "stage_add", "stage_edit", "stage_remove", "stage_move",
        "node_add", "node_edit", "node_remove", "node_move",
    ]
    node_key: str | None = Field(default=None, max_length=100)
    stage_key: str | None = Field(default=None, max_length=100)
    target_stage_key: str | None = Field(default=None, max_length=100)
    index: int | None = Field(default=None, ge=0, le=180)
    title: str | None = Field(default=None, min_length=1, max_length=200)
    first_node_title: str | None = Field(default=None, min_length=1, max_length=200)
    objective: str | None = Field(default=None, max_length=1000)
    exit_criteria: str | None = Field(default=None, max_length=1000)
    why: str | None = Field(default=None, max_length=1500)
    assessment_criteria: str | None = Field(default=None, max_length=1500)
    required: bool | None = None


class PrepareRoadmapChangesArguments(ToolArguments):
    goal_id: int = Field(gt=0)
    expected_active_version_id: int = Field(ge=0)
    expected_draft_revision: int | None = Field(default=None, ge=1)
    operations: list[RoadmapEditOperation] = Field(min_length=1, max_length=8)


COACH_ROADMAP_TOOLS: dict[str, ToolSpec] = {
    "get_learning_roadmap": ToolSpec(
        "get_learning_roadmap",
        "读取当前用户学习目标列表以及指定目标（不传 goal_id 时自动选首选活跃目标）的正式路线、精确节点ID、阶段与先修关系及草案版本；写入或调整学习路线前必须先调用。",
        GetLearningRoadmapArguments, label="读取当前学习路线", result_cap=22000),
    "prepare_roadmap_changes": ToolSpec(
        "prepare_roadmap_changes",
        "当用户与你讨论好学习路线/学习顺序并希望写入或调整学习路线时，通过最多8个局部操作创建/修改待确认草案。"
        "必须先调用 get_learning_roadmap 获取 goal_id、expected_active_version_id、pending_draft.revision 和节点/阶段 key；"
        "不激活正式版本，也不会将任何节点标记已掌握。"
        "成功后把返回的 preview_path 发给用户核查确认；不能假称已直接修改正式路线。",
        PrepareRoadmapChangesArguments, permission="owner_draft_write",
        kind="roadmap_draft", risk_level="pending_write",
        requires_confirmation=True, parallel_safe=False, idempotent=False,
        timeout_seconds=30, label="修改路线草案", result_cap=12000),
}


def coach_tools_for_skill(skill: dict | None) -> dict[str, ToolSpec]:
    """Skills cannot silently inherit ordinary chat's draft/direct-write tools.

    Default main-coach chat (skill is None) and the built-in /roadmap workflow
    can prepare a *pending* route snapshot, never confirm it; custom Skills and
    other scoped built-in skills have no capability escalation.
    """
    if skill is None:
        return {**COACH_READ_TOOLS, **COACH_DRAFT_TOOLS, **COACH_PRACTICE_TOOLS, **COACH_ROADMAP_TOOLS}
    read_only = {name: spec for name, spec in COACH_READ_TOOLS.items()
                 if spec.kind == "read" and spec.risk_level == "read_only"}
    if skill.get("id") == "roadmap" and skill.get("source") != "custom":
        read_only.update(COACH_ROADMAP_TOOLS)
    return read_only


def coach_tool_schema(spec: ToolSpec, protocol: str) -> dict[str, Any]:
    """Strictly closed schemas in protocol-native declarations."""
    from app.ai.protocols import MESSAGES, RESPONSES
    schema = spec.arguments.model_json_schema()
    schema['additionalProperties'] = False
    if protocol == MESSAGES:
        return {'name': spec.name, 'description': spec.description, 'input_schema': schema}
    if protocol == RESPONSES:
        # Allow optional model fields on OpenAI-compatible relays; strict=True
        # would require promoting all schema properties to required.
        return {'type': 'function', 'name': spec.name, 'description': spec.description,
                'parameters': schema, 'strict': False}
    return {'type': 'function', 'function': {'name': spec.name,
            'description': spec.description, 'parameters': schema}}
