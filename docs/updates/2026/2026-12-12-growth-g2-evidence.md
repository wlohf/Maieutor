# 学习成长 1.2 · G2 统一决策、开放式 L1/L1.5 证据与上下文预算

本地开发基线 `782dc31`，对应[产品设计 1.2](../../superpowers/specs/2026-12-12-learning-growth-design.md)与[实施手册 1.2](../../superpowers/plans/2026-12-12-learning-growth-runbook.md)的 G2（C06–C10、D05–D10、K03–K04、F5、F8）。本地验收通过，未发布。

## D05–D07 & F8：概念别名、开放式 L1/L1.5 与异步时序

- 新增纯函数模块 `open_learning_evidence.py`，在 `coach_answer_feedback.py` 与 `adaptive_teaching_service.py` 接入：
  - 按任务意图而非文件后缀区分可核对教材（2–3 要点五态判定）与论文/源码/开放架构探索讨论；
  - 支持 L1.5 深度理解维度（机制、成立条件、反例辨析、取舍），只计学员自己给出的理由，与 L2/L3 严格正交（绝不改写 `verified_attempts` 或 FSRS 排程）；
  - 通过 `resolve_concept_for_open_turn` 支持中英文别名与单义前轮指代（“接着讲这个”），禁止强行合并相近概念或跨目标借证据；
  - 通过 `(turn_seq, observed_at)` 合并时间线，确保第 2 轮自行纠正不被第 1 轮迟到异步评估覆盖，重复回放幂等，撤回后立即重算；
  - F8 无题库教材回答现已真实驱动教法从 `worked_example → contrastive_examples → prerequisite_probe → fade_support` 演进，正式通过数保持 0。
- 验证：`test_prompt_assembler_and_l15.py` 30 项（0.11s）+ `test_g2_open_evidence_f8.py` + `test_f8_coach_answer_feedback.py` + `test_adaptive_teaching_prompts.py` + `test_entity_resolution.py` 共 34 项全通过。

## D09–D10：`PromptAssembler` 分层动态策略与预算诊断

- 在 `teaching_policy_service.py` 与 `routers/chat.py`（流式与非流式）统一接入 `PromptAssembler`：
  - Tier 0 固定保留安全、权限、防泄题、用户意图与核心断点；Tier 1 按 `teaching_move` 挂载精简策略；Tier 2 放工具/证据/原文；Tier 3 放可选反例、周月背景、演进扩展与人设润色并在预算吃紧时优先舍弃；
  - `answer_directly`/`pause`/`independent_check` 不加载整套课堂工具规则；复测物理防泄题，组装后经 `verify_assembled_prompt` 复核并在极端小上下文下显式安全降级；
  - 裁剪诊断仅记录字段名、层级、原因与预算，不记录任何用户/原文内容，同时透传 `decision_id`/`action_id`/`context_version` 供 G7 配对。
- 验证：`test_g2_prompt_assembler_chat.py` + `test_adaptive_teaching_prompts.py` + `test_context_builder.py` 45 项通过；扩展聊天/人设回归 93 项通过。

## D08：错题练习、L1 巩固、手动标记与独立验证分离

- 在 `routers/wrong_questions.py`、`routers/learning.py`、`frontend/src/features/wrong/wrongModel.ts` 与 `WrongQuestionsPage.tsx` 统一接入 `derive_wrong_question_progress` 与 `compute_wrong_question_metrics`：
  - 每条错题分别呈现 `practice_count`、`consolidation_stage`、`progress_summary`、可追溯独立核验统计与 `manual_status`/`manual_source`，最近失败置 `needs_recheck` 而不抹除历史通过数；
  - 列表、筛选、摘要、导出与 `/api/learning` 指标口径一致，保留兼容字段 `wrong_fix_rate` 并新增 `wrong_question_metrics`（空分母返回 `null` 未知，不返回 100%）。
- 验证：`test_g2_wrong_question_progress_d08.py` 6 项（6 子测试）+ 相邻后端回归 125 项通过；前端 `wrongModel.test.ts` 11 项通过，`tsc --noEmit` 0 错误。

## C10 & F5：批量复测就绪校验与上下文查询收敛

- 在 `outcome_service.py` 新增 `batch_retest_readiness` 与 `batch_live_retest_question_ids`，消除 `_retest_options` 按条循环查库；在 `learning_focus_service.py`、`rolling_study_service.py`、`learning_session_context.py` 复用同请求范围/时区/就绪快照，并修正只读列投影（`load_only`）。
- 实测（`test_g2_c10_snapshot_queries.py`）：F5 单次上下文构建由 **83 条 SQL 降至 47 条 SQL（-43%）**；待复测从 **10 条增至 100 条** 时 `resolve_learning_focus` 查询数保持 **21 → 21（严格 O(1)，零逐条增长）**。
- 双库验证：隔离 PostgreSQL 16.15（`g2_c10_snapshot_queries`、`shared_learning_session_context`、`adaptive_teaching_multi_banks`、`unified_learning_focus_phase1`）**37 项全部通过**。
