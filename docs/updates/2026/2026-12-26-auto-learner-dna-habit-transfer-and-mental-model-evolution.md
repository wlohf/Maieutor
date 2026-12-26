# 自动学习 DNA 提纯、跨章习惯迁移与思维模型潜移默化演进设计方案

> **日期**：2026-12-26  
> **状态**：设计已确认，进入并行实施阶段  
> **核心理念**：正向与负向学习反馈同样珍贵；守住 8 轮有效互动门槛不空跑 AI；用户明示的学习习惯跨章自动沿用；长期隐性画像、踩坑盲区与思维模型演进线索在后台静默沉淀，并在后续章节讲解、自动备课与诊断测验中**先顺应习惯、再潜移默化拓宽固化思维模型**。

---

## 1. 现状诊断与核心断层

1. **未达门槛仍暴露手动触发按钮且允许空跑 AI**：`LearnerDnaCard.tsx` 在 `!ready` 时仍渲染「立即提纯」，`MemoryPage.tsx` 页头仍展示「导出学习 DNA」；`POST /api/memory/learner-dna/refresh` 传 `force=True` 直接绕过了 `MIN_SUBSTANTIVE_USER_TURNS = 8`。
2. **后台自动触发面过窄**：仅课后结算、`coach_remember`、夜间睡眠与记忆审核时入队；日常教学轮次跨过门槛、用户纠偏、章节测验交卷/加错题后未主动触发，且冷却 12h / 10 轮增量偏迟钝。
3. **正向习惯跨章失忆**：大量低风险 `style` 偏好因非逐字子串匹配卡死在 `staged`；`memory_segment_service.py` 仅将 `is_locked=1` 和 `goal` 放入 `pinned`，`recent` 3 天过期，`topic` 需关键词字面重合，导致第 1 章确立的学法偏好到第 2 章完全丢失。
4. **负向反馈未接入学习 DNA**：`_collect_learner_snapshot` 未读取 `WrongQuestion`、`ConversationSummary.misconceptions/confusions`、`ChapterQuizAttempt` 失分项与 `OutputEvaluation` 的 `strengths/gaps`；`conversation_digest_service.py` 对 `weakness` 的高频词要求过窄。
5. **备课与出题未承接学习者画像**：`chapter_lesson.py` 与 `chapter_quiz_service.py` / `chapter_quiz_ai.py` 未消费 Learner DNA 或全局 `style` 习惯。
6. **缺少思维模型潜移默化升级线索**：现有 DNA 仅迎合偏好与列盲区，缺少针对易固化思维路径的“先顺应抓手、再以对照/反例自然拓宽”的非说教式引导。

---

## 2. 模块拆解与职责边界（4 条并行实施线）

### 模块 A：后台学习 DNA 门槛守门、正/负向证据汇聚与思维模型演进
- **涉及文件**：`backend/app/services/learner_dna_distillation_service.py`, `backend/app/routers/memory.py`, `backend/app/services/chat_progress.py`
- **要点**：
  - 新增 `assess_learner_dna_eligibility(db, user_id)`；保持 `MIN_SUBSTANTIVE_USER_TURNS = 8`；即使 `force=True`，未达最低互动门槛且无已有 DNA 时仍返回 `insufficient_turns`，绝不空跑 LLM。
  - `GET /api/memory/learner-dna` 增补 `eligible`, `turn_count`, `min_turns`；`POST /api/memory/learner-dna/refresh` 对未达标账号直接返回 400。
  - 新增 `maybe_queue_learner_dna_distillation(db, user_id, reason=...)` 并在 `chat_progress.py` 教学轮完成后安全唤醒；刷新节拍调优为 6 轮 / 6h，出现新纠偏/新错题/新误区时 30 分钟防抖后即时刷新。
  - `_collect_learner_snapshot` 接入 `WrongQuestion` + `Question`、`ConversationSummary.misconceptions/confusions`、`ChapterQuizAttempt` 失分诊断与 `OutputEvaluation.strengths/gaps`，全部纳入 `source_hash`。
  - `LearnerDnaSchema` 向后兼容新增 `mental_model_shifts`（`current_habit`, `gentle_shift`, `scope`，最多 3 条）；`render_learner_dna_prompt(..., independent=False)` 注入跨章承接与思维模型潜移默化升级原则；`independent=True` 严格防剧透屏蔽提示线索；同步更新 `export_learner_dna_skill_md`。

### 模块 B：跨章正向习惯快通路（Auto-Style + `habits` 槽位）
- **涉及文件**：`backend/app/services/conversation_digest_service.py`, `backend/app/services/memory_segment_service.py`, `backend/app/services/context_builder.py`
- **要点**：
  - `conversation_digest_service.py`：在 100% 保留极性反转/敏感信息/冲突/后续纠偏护栏的前提下，对非临时、同极性、有真实用户原话 `evidence_text` 支撑的 `category == 'style'` 偏好允许自动生效（`confirmed_by='auto'`, `source_type='auto_policy'`），用户随时可一键撤回；放宽 `weakness` 反复困扰表达识别及多条独立消息共同佐证（仍严禁单次偶然失误写长期弱项）。
  - `memory_segment_service.py` & `context_builder.py`：保留 `pinned` 仅含 `is_locked=1` / `goal` 及空 query 零命中闲聊契约；新增 `habits` 槽位（cap 3，priority 88），拉取全局已确认的非 episodic `style/habit/preference` 记忆，在带 `material_ids` 的跨章学习场景下即使关键词零重合也稳定保留。

### 模块 C：自动备课与章节测验承接 DNA 与思维模型优化
- **涉及文件**：`backend/app/services/chapter_lesson.py`, `backend/app/services/chapter_quiz_service.py`, `backend/app/services/chapter_quiz_ai.py`
- **要点**：
  - `chapter_lesson.py`：`_inputs()` 注入 `learner_dna`（正常讲解模式）与最多 3 条全局 `style/habit` 偏好并纳入 `_fingerprint`；`_INSTRUCTIONS` 要求在严格锚定原文的前提下自然沿用习惯学法，并在例子或检查题中潜移默化加入 1 处边界/对照变化。
  - `chapter_quiz_service.py` & `chapter_quiz_ai.py`：出题仅注入 `independent=True` 防剧透诊断画像（盲区与固化假设风险，绝不泄题），鼓励至少 1 题用边界/反例诊断固化思维模型；评卷反馈贴合偏好基调；`submit_quiz` 与 `add_wrong_answers` 完成后安全触发 `maybe_queue_learner_dna_distillation`。

### 模块 D：前端方案 A 极简无噪音 UX & 思维模型演进展示
- **涉及文件**：`frontend/src/services/memoryApi.ts`, `frontend/src/features/memory/LearnerDnaCard.tsx`, `frontend/src/features/memory/learnerDnaCard.module.css`, `frontend/src/features/memory/MemoryPage.tsx`, `frontend/src/features/memory/MemoryPage.test.tsx`
- **要点**：
  - 方案 A：`!ready && !isActive` 时 `LearnerDnaCard` 返回 `null`（整卡隐藏，绝不露「立即提纯」按钮）；`!ready && isActive` 时仅展示无按钮的静默提纯中状态条；`ready` 时展示完整卡片与「思维模型潜移默化升级」展开区块。
  - `MemoryPage.tsx`：共享 `['memory', 'learner-dna']` 查询，仅在 `ready` 时展示页头「导出学习 DNA」按钮；自动生效的跨章风格/习惯记忆带轻巧「跨章沿用」标识，支持一键「先不用这条」。
