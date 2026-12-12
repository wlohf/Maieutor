# M03 · 下一步学习决策

基线 `8b3eab6`，对应[实施手册 A08、A09](../../superpowers/plans/2026-12-12-coach-led-learning-runbook.md)。

- `resolve_learning_focus` 负责默认行动。今天、教练、MCP 简报、未指定主题的续学上下文及交接按钮共享动作身份及落点。今日页仅映射展示字段，轻量选择不生成模型请求、不计算非必要的干预策略。明确主题仍保持原有受限上下文；查看建议不提交作答。
- 无目标、有独立对话和无关教材时，不再把人带到教材第一章。先确认补学与到期条件，能拿到有效题源才提示直接复测；缺题提示核对题源。复习和卡片先检查归属、撤回与状态再计数，避免最旧一页里无效记录挡住后续行动。
- 反例：同一学习者先有跨日交接，再到期一道独立复测。先去复测，独立通过后再接续原计划；同一题的动作标识不随入口改变。旧断点不当作当天的新成果。
- 验证涉及 `test_unified_learning_focus_phase1.py`、`test_shared_learning_session_context.py`、`test_learning_handoffs.py`、`test_phase4_retest_today.py`，覆盖 SQLite 和独立 PostgreSQL 的关键路径。异常或无证据时仍可主动进入课程和资料。没有新增数据表、模型推理或部署步骤。
