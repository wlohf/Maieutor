# 学习成长 1.2 · 里程碑 C（G3–G5 日常体验、专注保护与课堂自然复习）

本地开发基线 `9c24696`，对应[产品设计 1.2](../../superpowers/specs/2026-12-12-learning-growth-design.md)与[实施手册 1.2](../../superpowers/plans/2026-12-12-learning-growth-runbook.md)的 G3–G5（C11–C25、D11–D19、K05–K08、F9）。本地双库与前端构建全部通过，未发布；按 1.2 计划，完成里程碑 C 后可与里程碑 D 并行开展真实桌面端自用。

## G3：首课、微习惯、海明威桥、今日懒加载与多目标计划（C11–C15、D11–D14）

- **内容优先微行动**：更新 `learning_friction_service.py` 与 `coach_skills/{minimum_next_step,low_motivation,restart_after_interruption}.py`，从“去开计时器”改为优先提供不泄题的真实短练内容，计时保持可选，尊重跨渠道关闭而不贴低动力标签。
- **海明威桥自然收尾**：新增纯模块 `learning_closure.py` 并接入 `handoff_refinement._view`，仅在存在真实学习产出时生成一句事实变化与一个约 60 秒无泄题起点钩子，无产出不虚构夸奖、用户退出静默保存。
- **首课与多目标时间窗**：`chapter_prep_service.py` 支持跳过空章/版权页/纯前言直接定位首段正文，扫描失败提供可操作恢复路径；`hierarchical_plan_service.py` 仅将归属明确的重点投到单目标范围；`rolling_study_service.py` 共享计算多目标可用时间窗，重叠时段不重复分配。
- **今日页快控与懒加载 + 计划页只读建议**：`routers/today.py`、`today_primary_action_service.py` 与 `TodayPrimaryActionCard.tsx` 新增服务端校验的“调整”入口（10 分钟 / 换一个 / 先不复习 / 改下次重点 / 查看依据）；`TodayPage.tsx` 与 `useTodayData.ts` 将次级查询改为展开或空闲时按需加载，次级失败不阻断主行动；`PlansPage.tsx` 在空白当前日/周/月直接展示只读滚动建议，预览零写入。
- **验证**：`test_g3_first_lesson_micro_plans.py` + `chapter_prep` + `hierarchical_plans` + `rolling_study_service` 共 77 项通过。

## G4：专注保护、双轨计时、认知停车场与桌面 SQLite 唤醒（C16–C20、D15–D16、F9）

- **专注保护与三点拦截**：`study_session_service.py` 区分活跃会话/专注/休息/暂停/超时，并实现无钟 10 分钟连续同题保护；`coach_policy_engine.py`、`coach_intervention_service.py`、`review_reminders.py` 及 `CoachOrb.tsx` 在生成、送达、恢复展示与终端四处复核，保护期无关学习提醒为 0，恢复最多展示一条仍相关建议。
- **认知停车场与双轨计时**：`side_thread_service.py` 将侧边问题分为 `blocking_prereq`、`quick_lookup`、`parked_tangent` 并绑定主问题与返回断点，不产生新待办；`FocusCompletionDialog.tsx` 尊重用户手动番茄钟与闹铃设置，按“已有输出 / 只读 / 疲惫”区分收尾。
- **桌面 SQLite 唤醒与 F9 修复**：不新增独立 Worker，复用 `CoachIdleDigestWorker(retry_only=True)` 并新增可合并的 `trigger_wakeup()` 事件信号，启动/唤醒时跳过首次 `poll sleep`（60 秒轮询下立即触发检查）；`handoff_refinement.py` 区分真实 `refinement_outcome`（`refined` / `rule_fallback` / `skipped_expired` / `skipped_budget`），过期任务不再伪装成已精修或改写今日学习事实。
- **验证**：`test_g4_focus_protection_wakeup.py` + `a06_study_sessions` + `pomodoro_transaction_lifecycle` + `m07_interventions` + `coach_proactive_judgement` + `auto_daily_handoff` + `learning_directives_d02_d04` 共 82 项通过。

## G5：堂内自然穿插、随堂一键提交、防重复排程与复习分流（C21–C25、D17–D19）

- **自然穿插、追问预算与复习分流**：新增 `classroom_interleaving_service.py`，按“当前概念 → 明确先修 → 概念相关章节”同范围匹配至多一项到期旧知识替代普通追问（不与笔记探针叠加）；落实单元追问预算、前置直觉预测（猜错不记负分）与连续卡壳换模态；接入 `classify_review_triage` 区分提取困难（留复习队）与稳定机制误解（`repair` 暂移普通刷卡回教学修复，保留原卡与正式到期）。
- **版本化一键提交与串行防重排**：`chat_question_sets.py`、`routers/coach.py`（`POST /api/coach/question-sets/submit`）与 `QuestionSetCard.tsx` 支持服务端还原原题、按 `attempt_id` 幂等与冲突 409 校验、三路分发（自然 L1 / 绑定卡错题 / 正式首方验收）并保留 v1 草稿操作；`review_equivalence.py` 增加 `claim_review_opportunity_once` 串行核对，确保同一到期机会至多更新一次。
- **验证**：`test_g5_classroom_submit_interleave.py` + `review_equivalence_m06` + `f8_coach_answer_feedback` + `first_party_outcome_loop` 共 56 项通过。

## 双库与前端总验

- 后端 SQLite 专项及相邻回归合计 **215 项通过、0 失败**；
- 隔离 **PostgreSQL 16.15**（`g3_first_lesson_micro_plans`、`g4_focus_protection_wakeup`、`g5_classroom_submit_interleave`、`rolling_study_service`、`review_equivalence_m06`）**27 项通过、0 失败**；
- 前端 Vitest（7 个文件：`TodayPage`、`PlansPage`、`FocusCompletionDialog`、`QuestionSetCard`、`CoachOrb`、`pomodoroStore`、`wrongModel`）**77 项全通过**，`tsc --noEmit` 0 错误，`vite build` 生产构建通过（2.66s）。
