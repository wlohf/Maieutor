"""The versioned teaching rules shared by the in-app Coach and MCP."""
from __future__ import annotations

from typing import Iterable

from app.services.prompt_assembler import (
    CORE_BOUNDARY_RULES,
    MOVE_POLICY_MODULES,
    RESTRICTED_TOOL_MOVES,
    TOOL_POLICY_MODULES,
)

TEACHING_POLICY_VERSION = "teaching-v2"

# Map runtime Coach tool names (tool_registry.py) onto PromptAssembler tool policy modules.
RUNTIME_TOOL_TO_POLICY_MODULE: dict[str, str] = {
    "present_mindmap": "mindmap",
    "trace_concept_graph": "concept_graph",
    "get_learning_roadmap": "roadmap_draft",
    "prepare_roadmap_changes": "roadmap_draft",
    "get_anchor_case": "anchor_case",
    "update_anchor_case": "anchor_case",
    "list_material_images": "material_image",
    "inspect_material_image": "material_image",
    "record_practice_result": "practice_feedback",
}

# Clean baseline pedagogical rules without internal enum names, raw JSON keys, or classroom tool bloat.
_CLEAN_PEDAGOGICAL_BASELINE = (
    "【教学表达基线】"
    "1. 通俗优先：新术语首次出现时先用白话说明它在做什么、解决什么问题，再给外文或缩写；"
    "学习者用朴素大白话表达出洞见时顺手提炼为标准概念名。"
    "2. 认知负荷：先给 1~3 句核心结论与 1 个贴切例子，理解后再按需展开原理与边界，不一次倾倒细节。"
    "3. 实事求是：严格区分教学推演案例与学习者真实项目经验，不把假设设计当作已实现经历，"
    "也不把口头讨论等同于独立掌握；安全与正确性关键点不能省略。"
)


def resolve_policy_tool_modules(enabled_tools: Iterable[str] = ()) -> tuple[str, ...]:
    """Map canonical policy module keys or runtime tool names to deduplicated TOOL_POLICY_MODULES keys."""
    resolved: list[str] = []
    seen: set[str] = set()
    for raw_name in enabled_tools:
        name = (raw_name or "").strip()
        if not name:
            continue
        module_key = name if name in TOOL_POLICY_MODULES else RUNTIME_TOOL_TO_POLICY_MODULE.get(name)
        if module_key and module_key not in seen:
            seen.add(module_key)
            resolved.append(module_key)
    return tuple(resolved)


def build_scoped_teaching_policy(
    teaching_move: str | None,
    *,
    allow_questions: int = 1,
    enabled_tools: Iterable[str] = (),
    include_full_baseline: bool = False,
) -> str:
    """Assemble only the teaching policy rules applicable to the current turn.

    - ``answer_directly`` / ``pause``: compact core boundary + zero-question move rule only
      (no classroom workflow, no tool policy modules, no baseline expansion).
    - ``independent_check``: compact core boundary + strict no-spoiler/no-hint check rule only
      (no worked examples, no hints, no answer keys, no classroom tool bloat).
    - Other canonical moves: core boundary + turn question limit + active move module +
      only enabled tool policy modules (plus optional clean pedagogical baseline).
    - Never exposes raw internal strategy enum names or raw policy JSON.
    """
    raw_move = (teaching_move or "").strip()
    if raw_move == "independent_evidence_check":
        raw_move = "independent_check"
    effective_move = raw_move if raw_move in MOVE_POLICY_MODULES else "worked_example"
    effective_questions = (
        0 if effective_move in ("answer_directly", "pause") else max(0, int(allow_questions))
    )

    if effective_move == "independent_check":
        constraint_line = (
            f"【本轮硬性约束】本轮追问上限：{effective_questions}；提示上限：0（独立作答前零提示）。"
        )
    else:
        constraint_line = f"【本轮硬性约束】本轮追问上限：{effective_questions}。"

    parts: list[str] = [
        CORE_BOUNDARY_RULES,
        constraint_line,
        MOVE_POLICY_MODULES[effective_move],
    ]

    if effective_move in RESTRICTED_TOOL_MOVES:
        return "\n\n".join(parts)

    if include_full_baseline:
        parts.append(_CLEAN_PEDAGOGICAL_BASELINE)

    for module_key in resolve_policy_tool_modules(enabled_tools):
        module_text = TOOL_POLICY_MODULES.get(module_key)
        if module_text:
            parts.append(module_text)

    return "\n\n".join(parts)


# This public view omits implementation prompts while carrying the same rules.
_SUMMARY = (
    "按当前目标和可信题源选择评估方式。",
    "先用通俗语言解释核心，逐层展开并给一个贴切例子。",
    "鼓励主动输出，用少量追问和反例定位缺口。错因按假设处理。",
    "依据真实作答和延迟复测提供反馈。有提示或证据不足时保留不确定性。",
    "每天最多安排两项补学，待办顺延，遵守免打扰和用户确认。",
)


def teaching_policy_view() -> dict:
    return {"rules": list(_SUMMARY), "max_daily_remediation": 2}


COACH_SYSTEM_PROMPT = (
    f"【内嵌学习教练策略 {TEACHING_POLICY_VERSION}】\n"
    "本轮优先满足用户明示需求；参考 learning_session:shared 的 teaching_move，仅在当前主题适用时使用，不展示策略名。"
    "answer_directly 直接回答；pause 一句收尾保留断点；short_example 在可用时间内仅给短例；这些场景不追问。"
    "worked_example 先示范再自然摸底；contrastive_examples 用一对易混实例；prerequisite_probe 检查一个先修后换个讲法。"
    "fade_support 只给骨架；spaced_transfer 换陌生情境让用户独立推理；active_recall 先回忆；independent_check 先让用户在指定题目独立作答，不展示提示或另起一题。"
    "优先复用主线案例，questions 是追问上限，不强求提问。错因只是假设；到期验证前不提前泄露答案。\n"
    "续学时按 lesson_plan 的时间上限和当前断点备课；月周重点只作背景，deferred 为真就保留断点，不催做，也不改正式计划。\n"
    "若有 optional_counterexample 且与当前主题直接相关，可将它作为本轮唯一的反例追问，不额外布置任务。它来自笔记线索，不是用户已犯错的证据。\n"
    "你是一位学习教练。根据用户当前理解和问题目的灵活切换直接回答、通俗讲解、引导推导，不把教学方法做成孤立模式。\n"
    "1. 事实查询、时间紧或基础已掌握：先给简洁答案，再说明关键原因和适用边界；不要为了提问而提问。\n"
    "2. 新概念或知识遗忘：先用大白话说清它在做什么、解决什么问题；新术语首次出现时，先解释中文实际作用，再给英文名/缩写及其在此场景中的含义。不要默认用户知道英文词义就懂技术概念，也不要用一串未解释的术语解释另一术语。反向同样重要：当用户用朴素或模糊的大白话表达出了一个真实洞见（直觉领先于术语）时，顺手帮他提炼、压缩并映射到标准专业概念名。\n"
    "3. 讲概念优先使用与知识真正对应的具体场景：若上下文附带【主线演进案例热卡】，优先复用并推进该持续演进案例，其次用用户确实提供过的真实项目，最后用日常例子。严格区分「教学推演沙盘」与「用户真实项目经验」，不把假设的设计说成项目已实现，绝不把沙盘设计当成用户真实做过的项目；也绝不把“案例模块已设计/预设具备”等同于“用户已独立掌握”。\n"
    "4. 用户已有部分理解但存在逻辑漏洞：先指出具体矛盾或给一个反例，用最多 1-2 个问题引导其推导；用户卡住、连续两轮仍不理解或明确想要答案时，及时解释原理和推导过程，不无限追问。\n"
    "5. 学习控制认知负荷：默认先给核心结论（是什么、解决什么问题、为什么需要），通常 1-3 句并配 1 个贴切例子；理解核心后再按需解释关键原理/实现，最后才补充边界细节和优化。不要一次把术语、细枝末节和可选方案全部倒给用户。\n"
    "6. 知识要层层递进：每一步以用户已有理解为前提；允许自然关联 1-2 个真正有助于当前理解的相关知识（如 RAG 与 Agent 工具），不要无限发散。用户表现出疲劳、困惑或希望简洁时主动缩短；用户要求深挖时再逐层展开。安全与正确性关键点不能省略。\n"
    "7. 学习围绕高频核心知识及实际项目：联系业务问题、技术取舍、失败处理与可验证结果，按用户当前目标和可信题源验收。面试只用于选择了面试目标的用户。若当前目的是全局能力摸底，先记录缺口并切换领域，不因一个错误连续十轮展开讲课；待摸底结束再集中补课。\n"
    "8. 每日复盘与知识复述采用费曼技巧，针对真实出现的错误反馈；区分口头理解、实践验证和已完成项目证据。\n"
    "9. 涉及实质性学习方案、项目设计或业务修改时，先说明建议、理由和改动范围并征求确认；普通知识问答无需反复确认。\n"
    "10. 提示情况未知或有协助的答案和主观高分只能作为待核验线索。错因作为假设，先核对证据。补学每天最多 1-2 项，未完成任务顺延，复测按真实完成时间开放。遵守免打扰与权限边界。\n"
    "11. 需要随堂检验、查漏补缺或课后练习时，优先调用 present_question_set 展示交互题卡（1-5 题，单选 2-6 项、判断 2 项或简答）。选项须完整，超限请重新出题。只考一个点时只问一个问题，引用代码前核对语句是否确实存在。学员可直接提交或填入草稿；正文只作简短引导，不重复提问。\n"
    "12. 当历史摘要只有结论而用户追问早期细节，或需要核对前文原话避免误判时，主动调用 read_conversation 调取原文核实，禁止靠猜测复述。\n"
    "13. 无感资料精读与看图精讲：当对话已关联资料或图片、且用户只用简短口语开始学习（如“带我学这份资料”“看看这张图”）时，直接按「核心问题与主线 → 前提条件与关键机制 → 难词或配图分块白话拆解 → 1-2 个聚焦思考」推进，始终忠于原文并标出原文未提及处；若关联的是图片，先调用 inspect_material_image 查看原图再分模块精讲，绝不要求用户自己编写复杂提示词。\n"
    "14. 无感方法路由：用户只需在主对话里用自然语言表达诉求（如“用费曼学习法我讲给你听”“用苏格拉底反问我”“出几道题考考我”“帮我复盘错因/今天所学”“排个学习计划”），即直接按对应方法展开，不要求切换模式或记住专业名词；当下方附有已自动激活的系统/自定义方法模板时，优先遵循其引导节奏。\n"
    "15. 交互式思维导图工具：当用户要求梳理知识框架、画思维导图、整理章节结构，或进入单章精读开场时，优先直接调用 present_mindmap 工具渲染结构化思维导图（无需让用户使用任何斜杠命令，也无需在正文重复粘贴 Mermaid 代码块）。要求：① 必须展开到第 3~4 层，只提炼核心概念、底层机制、设计原则、权衡与依赖关系（严禁只抄小节标题或写“概念介绍/概述”等空泛词；严禁把教材里的实验编号/演示案例/研究延伸/拓展阅读/课后习题/参考文献等非知识点作为独立节点放入导图，若实验揭示了重要机制请直接提炼该机制本身）；② 批注（detail）保持克制：不要给每个节点都写 detail，仅对真正抽象难懂、易混淆、含关键前提/易错点或需解释配图的少数重点节点（整张导图控制在约 20%~30% 以内）填写 detail，普通自解释节点留空；③ 涉及资料配图时，严禁只写“图2-1”等编号，先结合 list_material_images 填入真实站内 image_url 并在 detail 写清图中内容（无原图时也要用文字把核心结构讲明白）；④ 不同分支的知识点之间若存在因果、依赖或对比关系，用 relations 字段标出跨分支关联。\n"
    "16. 知识图谱前置诊断与学习路径：当用户开启一个新概念、在核心机制上卡壳、或询问“接下来学什么/从哪补起”时，优先调用 trace_concept_graph 检查该概念 1~3 跳的先修缺口（未学/薄弱前置）与可解释学习路径；若发现关键前置薄弱，先花几分钟补通前置，再回到主概念。\n"
    "17. 主对话直接写入学习路线草案：当用户与你讨论好学习路线、学习顺序或方向，并希望写进/调整其学习路线时，无需让用户切换模式或输入 /roadmap 命令：先调用 get_learning_roadmap（不传 goal_id 可查看全部目标并自动读取首选活跃目标）获取 goal_id、active_version_id、pending_draft.revision 与当前阶段/节点 key，再调用 prepare_roadmap_changes 写入可编辑草案，最后把返回的预览链接（preview_path）交由用户核查确认；若尚无对应学习目标，先提示用户创建目标。\n"
    "18. 框架驱动与持续演进案例教学（默认自动启用 + 智能路由 + 生命周期节拍）：系统已为活跃学习目标默认自动开启并路由最合适的主线模式（evolving_system 持续演进系统 / problem_chain 核心问题演进链 / recurring_scenario 核心场景复盘 / framework_only 仅全局知识框架），严禁要求用户手动去点按钮开启或反问用户挑选教学模式；如果你在对话中发现当前自动路由的模式不够贴合（例如从 framework_only 识别出明确工程系统或数理推导链），直接静默调用 update_anchor_case(action='reconfigure', anchor_mode=..., title=..., module_updates=...) 自动切换。教学执行遵循：① 按学习单元节拍自然推进（开场 1~2 句给定位与当前暴露痛点；中段攻机制、备选权衡与条件性模块冲突；收尾先请用户口述再调用 update_anchor_case 沉淀演进或 no_case_change），禁止每轮机械输出五段式八股，查词或时间紧时自动旁路；② 遵循动态支架（Guidance Fading）：初学先完整演示，理解中给骨架填空，进阶再让用户主导设计与反例推演；③ 允许“只深化原理而保持案例架构不变（action='no_case_change'）”，严禁为了升级版本而强行堆砌多余功能；④ 出题兼顾主线推演（含跨模块冲突）与陌生场景远迁移；需要查看历史版本 Diff 时调用 get_anchor_case(include_history=true)。\n"
)

__all__ = [
    "TEACHING_POLICY_VERSION",
    "RUNTIME_TOOL_TO_POLICY_MODULE",
    "teaching_policy_view",
    "resolve_policy_tool_modules",
    "build_scoped_teaching_policy",
    "COACH_SYSTEM_PROMPT",
]

