# 学习成长 1.2 · 里程碑 D（G6 真实迁移与作品核验、G7 执行回执与冷启动诊断）

本地开发基线 `594932f`，对应[产品设计 1.2](../../superpowers/specs/2026-12-12-learning-growth-design.md)与[实施手册 1.2](../../superpowers/plans/2026-12-12-learning-growth-runbook.md)的 G6–G7（C26–C35、D20–D21、K09–K11、第 9.2 节冷启动诊断）。本地双库全部通过，未发布；真实模型 T01–T09、真实桌面休眠唤醒与长期效果观察单列待真机验收。

## G6：真实迁移、交错辨析与开放任务作品核验（C26–C30、D20、K09–K10）

- **5 维正交迁移证据与曝光校验**：新建 `transfer_verification_service.py`，区分 `original_recall`、`same_family_variant`、`unfamiliar_scenario`、`integrated_application`、`real_artifact` 五项独立正交维度（可缺项、非逐级解锁）。严格遵循 C26/C27：换数字、改写、新 ID 同题族、历史已见、未核验模型标签、提示方法名、非独立或缺失判据均不计入严格陌生情境迁移；缺失曝光历史记 `novelty_status="unknown"` 并保留普通独立通过，不视作失败。
- **开放任务真实作品核验（C29–C30、D20）**：支持 `record_artifact_verification`、`revoke_artifact_verification`、`rebuild_artifact_projections`；拒绝 AI 演示成品、口述与无来源提交冒充正式通过，L1 永不自动升级；可验证但帮助未知标 `artifact_verified_independence_unknown`，部分覆盖仅认可对应判据项；按 `submission_id` 幂等与冲突 409 防重，撤回只移除对应派生证据并保留历史记录与其他有效证据。
- **题源绑定与交错辨析（C28）**：扩展 `outcome_question_service.py`、`outcome_attempt_service.py` 保留可核验题族/情境/判据版本；在 `cross_domain_transfer_service.py` 新增 `select_interleaving_discrimination` 与 `validate_cross_domain_analogy`，初学者先分别示范，有基础后在同一辨析维度隐藏方法名交错训练，跨学科类比强制说明共性与差异且永不直接加掌握分。
- **验证**：`test_g6_transfer_and_artifacts.py` + `first_party_outcome_loop` + `a02_evaluation_attempts` + `proactive_metacognition_compaction_transfer` 共 **89 项通过**；隔离 **PostgreSQL 16.15**（`g6_transfer_and_artifacts` + `first_party_outcome_loop`）**24 项全部通过**。

## G7：执行回执单次归因、跨概念策略经验、前后对比镜与冷启动诊断（C31–C35、D21、K11）

- **5 态执行回执与单次归因（C31–C32）**：新建纯函数模块 `teaching_feedback_loop_service.py`，严格拆分 `planned_only`、`interrupted`、`displayed_no_attempt`、`attempted_no_posttest`、`complete_chain` 五组，仅完整链路进入策略结果，缺失值不计 0 分；同人同范围同能力首次可核验机会至多归因一次给最近满足条件的执行，跨目标与不可比难度不配对。
- **Must-Have 第一/二层 + 休眠 Post-1.2 第三层（C33–C35）**：第一层按当轮表现与用户纠偏立即生效（绝不写永久人格标签或换渠道重发）；第二层先逐概念配对再按任务类型（初学/辨析/推导/迁移）跨概念聚合，至多提出一次可撤销尝试、遇连续两次反证/否认/撤回即停止；`Post12LongTermContract` 显式关闭多周自动调权与主动询问节律。落实基于可比真实输出的前后对比镜（不按周硬发）、真实自主验证推进与校准差距检测。
- **服务接入与 A/A 归因护栏**：接入 `metacognitive_synthesis_service.py`、`coach_learning_service.py`、`coach_experiment_service.py`（新增 A/A 归因完整性检查，禁止按点击率提高打扰或降低核验标准）。
- **迁移兼容与第 9.2 节冷启动诊断（D21）**：`north_star_metrics_service.py` 保留 `seven_day_transfer`（标明“七日异题表现”）并新增版本化 `strict_scenario_transfer`；新增 `build_cold_start_diagnostics` 覆盖 G1–G5 六类冷启动观测信号，严格按身份去重、零原文复制、分题库与非题库及教学覆盖/核验覆盖分别报告、空分母返回 `null` 未知。
- **验证**：`test_g7_metacognition_and_metrics.py` 13 项通过 + 相邻回归 110 项通过；隔离 **PostgreSQL 16.15** K11 契约通过。
