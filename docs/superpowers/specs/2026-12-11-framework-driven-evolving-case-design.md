# 框架驱动与持续演进式案例教学：Maieutor 教学引擎升级方向设计（收敛稿）

> 创建日期：2026-12-11  
> 基线版本：启问 Maieutor v2.3.0（Alembic 20261211_102 / PostgreSQL & SQLite 单一存储架构）
> 文档状态：**P0-a / P0-b 核心垂直闭环已在本地代码落地并通过自动化回归测试（尚未部署线上，待真实课程对话实盘验证后再推进 P1 / P2）**
> 适用范围：后续教学引擎改造、数据模型设计、前后端实施与前置教学实验的统一参考基线。

---

## 1. 背景与核心问题

Maieutor v2.3.0 已具备较强的**微观学习与证据闭环**（`ChapterLearningState` 单章跨窗口三层续接、`session_settlement_service.py` 30 分钟无损结算、`Concept / ConceptEdge` 领域图谱、`review_lineage_service.py` 48h 脉络变式复测 + FSRS 动态调度、`LearningRoadmapVersion` 路线图与五维证据投影）。

但当前体系存在一个明显的**中观结构缺口**：
- 跨章节状态仅停留在“单章交接卡（`chapter_id`）”或“每日进度位置（`LearningHandoff`）”，缺少贯穿整门课程/目标的**持续演进心智容器**；
- 在学习者没有真实项目时，AI 每章往往临时编造一次性案例，讲完即弃，导致知识点呈“零件堆砌”而非“系统组装”；
- 随堂测验（`chapter_quiz_ai.py`）默认生成相互独立的题目，缺少围绕同一演进系统的连续推演与跨模块冲突检验。

本方案旨在将 **「框架驱动 + 持续演进案例 + 独立验真」** 升级为 Maieutor 的全局教学组织原则。

---

## 2. 核心教学哲学（七项原则）

| 编号 | 原则 | 解决的问题 |
| --- | --- | --- |
| 01 | **框架驱动** | 先建全局地图再进局部，解决知识碎片化 |
| 02 | **持续演进** | 同一主线案例跨章持久化与重构，解决案例断裂 |
| 03 | **问题牵引** | 由当前系统的能力缺口或设计冲突引出新知识，解决被动灌输 |
| 04 | **关联建构** | 同步建构节点与节点间条件性协作/冲突关系，解决学完不会贯通 |
| 05 | **动态支架** | 遵循指导渐隐（Guidance Fading），随熟练度撤除辅助，解决难度错配 |
| 06 | **独立验真** | 区分“沙盘已装配”与“用户已掌握”，用迁移、延迟复测与闭卷重建打破流利度错觉 |
| 07 | **持久化认知** | 跨会话/跨章节低摩擦保留系统状态与认知修正史，解决长期学习断层 |

> **终极底线（契合“不替你学，教你会学”）**：AI 维护的案例、图谱和路线都只是**外部认知支架**；最终目标是让学习者撤掉支架后，仍能在脑海中独立重建、理解、推演与优化整个系统。

---

## 3. 核心架构：三层学习模型与 Maieutor 单一事实源映射

必须严格区分 **客观知识体系**、**持续演进教学案例** 与 **学习者认知模型**，但在存储层遵守**单一事实源（Single Source of Truth）**，绝不新建互相冲突的第二套掌握度系统：

| 逻辑层次 | 职责边界 | Maieutor 现有事实源（复用） | 最小新增 / 扩展项 |
| --- | --- | --- | --- |
| **Layer 1 · 客观知识体系**<br>（Domain Knowledge Framework） | 领域有哪些核心概念、模块边界、成立条件、协作/冲突/替代关系与标准原理 | `LearningRoadmapVersion`（宏观路线）<br>`Concept` / `ConceptEdge` / `ConceptSourceEvidence`<br>`Material` / `Chapter`（权威教材） | **P1 扩展 `ConceptEdge`**：在 `prerequisite_of / related_to` 之外新增 `collaborates_with`、`conflicts_with`、`alternative_to`，并附带 `condition`（成立条件）、原因与来源证据，杜绝泛化垃圾边。 |
| **Layer 2 · 持续演进教学案例**<br>（Evolving Anchor Case） | 将 Layer 1 具象化为一个跨章持续演进的载体（如 Agent V1 → V2 → V3）；承载设计决策、备选权衡与待解隐患 | *(当前缺失，本方案核心新增)* | **P0-a 新增 `AnchorCase` 与 `AnchorCaseRevision`**：保存系统蓝图、设计决策、`considered_alternatives`（备选方案对比）、`open_tensions`（伏笔痛点）与关联的 `concept_ids / edge_ids`。**本层永不存“用户掌握度”。** |
| **Layer 3 · 学习者认知模型**<br>（Learner Mental Model） | 用户真实理解程度、暴露过的误区与修正过程、能否独立推演与跨场景迁移 | `UserConceptState` + `LearnerEvidence`（五维证据）<br>`OutcomeRetest` + `ReviewSchedule`（FSRS / SM-2）<br>`cognitive_evolution_service.py`、`note_diagnosis_service.py`、`session_settlement_service.py` | **P1 增强**：给已有误区记录增加 `status (active / challenged / resolved)` 与 `revised_understanding` 形成修正闭环；基于 `UserConceptState` 推导动态教学支架档位；记录独立的**关系级**练习证据。 |

---

## 4. 必须守住的六条关键工程与教学护栏

### 4.1 严格区分「案例模块状态」与「用户掌握状态」（正交双状态）
允许跳章学习与“预设系统进度”（例如跳过 Tool Calling 直接学 Context，可预设 Agent 已具备工具调用），但**系统具备 ≠ 用户掌握**：

- **案例模块状态（Layer 2 `AnchorCase` 持有）**：
  - `unbuilt`（尚未设计）
  - `assumed`（跳章预设具备）
  - `in_progress`（正在设计）
  - `designed`（用户参与设计）
  - `needs_refactor`（后续章节暴露出与旧决策的冲突，待重构）
- **用户掌握状态（Layer 3 只读投影）**：
  - 严格来自 `UserConceptState / LearnerEvidence`（`未学习 / 待诊断 / 学习中 / 待验收 / 已独立验证`）。

### 4.2 沙盘与真实项目证据严格隔离（P0 即刻落地）
- `AnchorCase` 必须显式区分 `origin: "pedagogical_sandbox" | "user_real_project"`；
- 教学沙盘的推演成果**永不写入**用户的真实项目履历记忆或能力证明；
- 未来 P2 支持用户用真实项目/代码仓库接管沙盘。

### 4.3 唯一数据归属作用域（防 Goal / Project / Material 状态分裂）
- `AnchorCase` 采用单归属多态外键 `(owner_type, owner_id)`，并建立 `(user_id, owner_type, owner_id)` 唯一约束；
- **P0-a 先开放 `owner_type = "goal"`**（配合目标支持绑定文件夹后，一个目标即可完整覆盖整本多文件教材）；
- **P2 无痛扩展 `owner_type = "project" | "material"`**，避免同一学习主题在目标、对话项目与资料下重复建案例。

### 4.4 允许重构冲突、备选权衡，同时把 `no_case_change` 设为合法一等结果
- **重张力与重构**：新章节不仅可新增模块，更应揭示旧设计在特定条件下的失效（如 Context 把动态摘要放前缀导致 Prompt Cache 失灵），驱动 `refactored_decisions`；
- **轻量权衡推演**：决策节点记录 `considered_alternatives`（备选方案优缺点与未选原因），支持反事实追问（“如果当初选图谱而非向量库会怎样？”）；
- **防止强行演进**：不是每个知识点都要升级系统版本；原理解释、实现细节、微优化可明确产出 `no_case_change`（案例架构不变，但认知理解加深），防止 AI 为了走流程给系统堆砌冗余功能。

### 4.5 教学节拍化、动态支架与自适应练习配比
- **五步框架按学习单元生命周期分布**，禁止每轮回复机械套用五段式八股：
  - 开场（1~2 句）：定位 + 动机（由当前 `open_tensions` 牵引）；
  - 中段：按需攻机制 + 条件性关联/冲突 + 顺手做**「直觉 → 专业概念」升维命名**；
  - 收尾：用户先口述总结，再沉淀演进或 `no_case_change`；
  - 查词/时间紧/疲劳时自动旁路。
- **动态支架（Guidance Fading）**：依据掌握证据而非固定苏格拉底追问——初学演示 → 半成品填空 → 主导设计+反例纠错 → 独立推演与迁移。
- **非固定习题配比与多维验真**：练习题（主线推演 / 关系冲突 / 陌生迁移）按熟练度动态配比；单次延迟复测（48h 首测 → FSRS 动态拉长）只代表节点保持，模块与系统掌握还需叠加关系题、陌生场景迁移与阶段**闭卷全局重建挑战**。

### 4.6 低摩擦持久化与并发/幂等边界（P0-a 起即内置）
- **热卡 + 冷历史**：注入 `context_builder.py` 的案例热状态卡按 Token 预算与当前章节相关性动态裁剪；历史版本 Diff 按需通过只读工具 `read_anchor_case_history` 调取；
- **分级确认降低摩擦**：
  - 普通进度与学习停点 → 自动保存（可随时查看/回退）；
  - 关键架构选型、推翻旧决策 → 轻草案一键采纳或微调，带 `user_locked` 防止 AI 静默覆盖；
  - 用户掌握状态 → 仅由学习证据更新；
- **并发与幂等**：从第一版表结构即内置乐观锁 `revision` 字段与结算幂等键（对齐 `LearningRoadmapVersion` 与 `LearningHandoff` 现有范式）。

---

## 5. 分阶段开发与验证路线

> **核心策略**：先用极低成本的连续教学实验验证教学机制是否真的有效，再按最小垂直闭环逐步工程化。

| 优先级 | 核心任务 | 验收焦点 |
| --- | --- | --- |
| **P0-a 前置实验** | **零代码手工教学实验**：直接基于用户正在学习的《深入理解 Agent》（如 Context → Cache → Memory → 闭卷重建），用 1 张纯文本状态卡连跑 3 章 + 1 次撤支架验收。 | 验证 5 项指标：教学连续性、全局框架感、跨模块关系理解、陌生场景迁移、交互负担是否可接受。 |
| **P0-a（最小垂直闭环）** | 1. 新增 `AnchorCase` / `AnchorCaseRevision`（含唯一归属约束、`origin` 沙盘隔离、`revision` 乐观锁、幂等键、`user_locked`、`anchor_mode` 扩展字段，先跑 Agent 单路线）；<br>2. `context_builder.py` 按预算注入案例热卡；<br>3. 升级 `teaching_policy_service.py`（主线复用、生命周期节拍、直觉升维、`no_case_change`）；<br>4. 升级 `chapter_quiz_ai.py` / `present_question_set` 支持主线连续推演题；<br>5. 最小演进写入闭环（支持演进与保持不变）；<br>6. 前端极简只读蓝图卡（清晰并列展示“案例模块状态”与“用户掌握状态”）。 | 跑通“框架定位 → 关联讲解 → 连续练习 → 演进/不变更新 → 蓝图可感知”的完整单路线闭环。 |
| **P0-b（长期稳定性打磨）** | 1. 接入 `session_settlement_service.py` 分级自动/轻确认沉淀；<br>2. 新增只读工具 `read_anchor_case_history`；<br>3. 补全跳章、路线改版、并发会话结算的边界回归测试。 | 连续使用 2~4 周不出现状态漂移、上下文膨胀或操作疲劳。 |
| **P1（三层深度协同）** | 1. 扩展 `ConceptEdge`（带适用条件的协作/冲突/替代边）与 `concept_connection_practice.py` 关系验收；<br>2. 动态教学支架（Guidance Fading）与 `UserConceptState` 联动；<br>3. 误区修正演化闭环（复用 `cognitive_evolution_service.py` / `note_diagnosis_service.py`）；<br>4. 决策备选方案对比与反事实推演；<br>5. 阶段性「闭卷全局认知重建挑战」（联动 XMind 画布与 `OutputEvaluation`）。 | 真正验证用户能否撤掉支架独立重建系统并完成远迁移。 |
| **P2（多学科与实战扩展）** | 1. 扩展多学科主线模式（`problem_chain` 数学/算法、`recurring_scenario` 语言/职场、`framework_only` 纯框架）；<br>2. 支持从多文件 PDF/教材文件夹一键开启主线案例；<br>3. 交互式系统蓝图画布（状态灯 + 跨模块冲突线 + 版本 Diff）；<br>4. 支持用用户真实项目/仓库接管 `user_real_project`。 | 推广为 Maieutor 全学科通用学习引擎。 |

---

## 6. 附：前置手工教学实验设计（P0-a 之前）

### 实验流程（以《深入理解 Agent》为例）
1. **第 1 轮（Context 上下文工程）**：预设 `Tool Calling` 为 `assumed`，构建基础上下文结构、窗口限制与裁剪策略 → 形成 `Agent V1.0`。
2. **第 2 轮（Cache 缓存友好设计）**：复用 `V1.0`，暴露“动态内容放前缀破坏前缀缓存”的冲突，驱动重构上下文布局 → 演进为 `Agent V2.0`（或纯原理小节保持版本不变）。
3. **第 3 轮（Memory 长期记忆）**：在 `V2.0` 上引入长期记忆，并比较向量/图谱/结构化/混合方案，权衡召回质量、上下文预算与缓存命中率 → 演进为 `Agent V3.0`。
4. **第 4 轮（撤支架验收）**：隐藏状态卡，学习者独立复述架构、解释“删掉某模块/改变注入位置会发生什么”，并完成 1 道脱离该 Agent 的陌生场景迁移题。

### 五项评估指标
| 指标 | 核心观察问题 | 记录方式（1~5 分 + 简评） |
| --- | --- | --- |
| 教学连续性 | 是否明显减少每章重新建立背景例子的心智成本？ |  |
| 全局框架感 | 学习过程中是否始终清楚自己在系统哪一层、为何学它？ |  |
| 关系理解 | 能否独立说清 Context / Cache / Memory 的条件性协作与冲突？ |  |
| 知识迁移 | 换一个非 Agent 场景（如 IDE 补全/多轮客服）后能否应用同一原理？ |  |
| 交互负担 | 维护案例演进与确认是否打断学习心流？ |  |

---

## 7. 附：本轮真实使用暴露的即时体验、结算与工具修复清单（已于 2026-12-11 落地并验证）

> 以下修复已在本轮独立落地并通过测试（长期三层演进案例架构 P0-a~P2 仍按第 5 节路线后续分阶段推进）：

| # | 问题现象 | 源码定位 | 已落地改动 |
| --- | --- | --- | --- |
| 1 | **对话中堆叠多条「已自动记住」卡片，增加阅读负担** | `frontend/src/features/coach/MemoryChips.tsx` | 对话内联仅展示 `待确认记忆（staged）`；`已自动记住（auto_remembered）` 转为彻底后台静默运行。 |
| 2 | **左下角提示弹窗（「已删除」「已确认」）常驻不消失** | `frontend/src/ui/toast.tsx` | 普通 `info / success` 默认时长改为 **2.5 秒（2500ms）**，新增独立 `autoDismissTimers` 兜底定时器，避免 Radix 焦点挂起导致常驻。 |
| 3 | **「新建/编辑目标」只能绑定单个文件，无法绑定文件夹** | `backend/alembic/versions/20261211_101_goal_folder_path.py`<br>`backend/app/models/goal.py`、`routers/goals.py`<br>`services/project_folder_service.py`、`study_plan_proposals.py`、`goal_context_service.py`<br>`frontend/src/features/goals/GoalDialogs.tsx`、`GoalsPage.tsx` 及离线同步 | 新增 `Goal.folder_path`（Alembic 101，兼容 SQLite/PostgreSQL），新建/编辑目标均支持绑定文件夹或单文件，自动按自然章节顺序支撑周计划、方案预览、目标上下文与文件夹改名同步。 |
| 4 | **思维导图：① 全员带「注」批注；② 混入「实验2-1」「研究延伸」等非知识点** | `backend/app/services/chapter_mindmap_service.py`、`chat_mindmaps.py`、`folder_mindmap_service.py`、`teaching_policy_service.py`、`tool_registry.py` | Prompt 明确门槛 + 服务端双重守卫：自动过滤「实验 X-Y / 研究延伸 / 拓展阅读 / 思考题」等非知识叶节点，并对过度密集的 `detail` 批注按核心概念价值精选保留约 ≤30%（保留带图节点的图解）。 |
| 5 | **答题自述「不太了解 / 模棱两可」防遗漏（实时 + 结算双层）** | `backend/app/services/chat_turn_persistence.py`<br>`backend/app/services/session_settlement_service.py` | **第一层实时**：新增 `capture_realtime_self_reported_gaps`，按语义识别用户暴露的模糊/不确定薄弱点，无需用户确认直接沉淀为去重复习卡并写入章节疑惑；**第二层兜底**：升级无损结算为按语义捕获 Tier-1 高敏感薄弱信号并覆盖软不确定表达。 |
| 6 | **待确认记忆数量与高门槛治理** | `backend/app/services/conversation_digest_service.py` | 摘要前注入用户已有目标、文件夹、计划、资料与笔记综合上下文：已由现有学习信息佐证的常规学习方向静默吸收，过滤临时过程性客套话，仅保留真正高后果/敏感/冲突事项待确认（保持 2~3 条/日默认上限）。 |
| 7 | **主教练对话无法把讨论好的学习路线写入学习路线** | `backend/app/services/tool_registry.py`、`chat_tool_dispatch.py`、`roadmap_skill_tools.py`、`teaching_policy_service.py` | 默认主教练对话（`selected_skill=None`）开放 `get_learning_roadmap` 与 `prepare_roadmap_changes`（自定义 Skill 与恢复模式仍严格隔离）；`get_learning_roadmap` 支持不传 `goal_id` 自动读取首选活跃目标并返回全部目标列表，补齐教练策略第 17 条。 |
