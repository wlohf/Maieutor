# Mnemox 项目进度

> 状态：维护中
>
> 最近核查：2026-11-20
>
> 前端软件包仍标记 v1.3.0；**生产后端现已叠加 V2.2 Beta 的多轮学习纠错和外部 Embedding 隐私门禁（Alembic `20261118_78`），前端仍是 V2.1 基础版**。SiliconFlow 的 Qwen Embedding/Reranker 模型名已经预设，**API Key 未配置、外部数据传输开关全关闭**，所以还没有真实模型 A/B 质量结论，也尚未验证真实用户的长期学习提升。详见 [V2.2 模型与 P1 收口](updates/2026/2026-11-20_v22-siliconflow-p1-learning-closure.md)、[V2.1 基础版发布](updates/2026/2026-11-20_v21-production-release.md)。旧日期的记录均属历史快照。

需求范围见 [需求基线](requirements.md)，工程实现见 [技术基线](technical.md)，执行顺序以 [路线图](roadmap.md) 为唯一权威来源。

## 2026-12-12：学习成长闭环 1.2（用户路径复核，未发布）

已完成 [GPT-6.3 Astra 正常窗口 T01–T09 回放](updates/2026/2026-12-12-growth-12-live-model.md)，修复真实课堂暴露的题卡讲评、收尾与次日先讲、复测入口和证据归属问题。受限窗口、Windows 真机与连续自用未验。

第二轮复核已补上独立题库与交接归属、课堂追问和选项完整性、曝光回执时序、解锁唤醒。独立题库关键场景双库 8/8。

[五批修复与用户路径验收](updates/2026/2026-12-12-growth-12-entry-review.md)：`a7d59c4` 的模块验收遗漏了真实业务入口和边界。已将复现的 14 条反例、真实课堂挂卡与分流回流、F5 查询上限及未绑定题批查纳入 `qa_beta_core.sh` 双库门禁。下列各阶段结果保留为历史对照，真模型、Windows 休眠恢复和长期效果另验。

本地基线 `5b36232`，已将 M01–M09 复核结果与三项发布约束并入[产品设计](superpowers/specs/2026-12-12-learning-growth-design.md)和[实施与验收手册](superpowers/plans/2026-12-12-learning-growth-runbook.md)。A–D 内部验收，C 完成就开始连续真机自用。此前 13 项回归及 F1–F9 仅为基线。开工时抽查运行容器：`learning_focus_service.py`、`learning_session_context.py` 与 `6aefd77` 一致，尚无 `learning_candidates.py` 和 `rolling_study_service.py`。不据此推断完整部署版本。

- [G1/C01 目标隔离](updates/2026/2026-12-12-growth-g1-scope.md)：修复空目标借用其他课程的复习和开场，隔离双库定向通过，未发布。阶段状态见[路线图](roadmap.md)。
- [G1/D01 对话与默认主线](updates/2026/2026-12-12-growth-g1-scope.md)：首页保留阻塞性学习任务，已进入的无绑定对话可以独立继续。已验证到模型上下文，尚未发布。
- [G1/C02 长间隔续学](updates/2026/2026-12-12-growth-g1-scope.md)：无目标用户隔 4、7、30 天回来可恢复原对话位置，不再重放过期交接文本。双库定向通过，未发布。
- [G1/D02–D04 指令生命周期与 C03–C05 意图/时间冲突](updates/2026/2026-12-12-growth-g1-scope.md)：新增纯函数 `learning_directives.py`、`learning_intent.py`、`learning_decision_kernel.py`，修复 F3/F4/F7。纯单测 52 项 + SQLite 166 项 + PostgreSQL 16 28 项通过，G1 本地收口，未发布。
- [G2 统一决策、开放式 L1/L1.5、PromptAssembler 与错题分离](updates/2026/2026-12-12-growth-g2-evidence.md)：打通 F8 无题库教材与探索分流、L1.5 深度理解与异步乱序合并、分层动态 `PromptAssembler`、D08 错题前后端分离与 C10/F5 批量查询（F5 83→47 SQL，10→100 复测 21→21 O(1)）。SQLite 147+ 项、PostgreSQL 16 37 项、前端 `wrongModel` 11 项与 `tsc` 0 错误通过；里程碑 A/B 本地收口，未发布。
- [里程碑 C（G3–G5 日常体验、专注保护、桌面唤醒与堂内复习）](updates/2026/2026-12-12-growth-g3-g5-daily-loop.md)：完成内容优先微行动、海明威桥自然收尾、首课定位、今日页懒加载与快控、多目标共享时间窗、专注三点拦截、认知停车场、双轨计时、SQLite 唤醒信号与 F9 精修状态修复、随堂版本化一键提交、自然穿插与复习分流。SQLite 215 项、PostgreSQL 16 27 项、前端 Vitest 77 项与生产构建全通过，未发布。
- [里程碑 D（G6 真实迁移与作品核验、G7 执行回执与冷启动诊断）](updates/2026/2026-12-12-growth-g6-g7-transfer-metacognition.md)：阶段模块测试 SQLite 212 项 + PostgreSQL 16 25 项通过。真实任务入口、反馈回执、曝光与报表的一致性见上方入口复核。

## 2026-12-12：无感学习专项

- [M01 学习证据判定](updates/2026/2026-12-12-m01-learning-evidence.md)：普通自评只影响复习安排，能力验证单独判定。本地定向通过，未发布。
- [M02 每日交接](updates/2026/2026-12-12-m02-daily-handoff.md)：按目标或对话隔离，后台精修、原位纠偏。本地定向通过，未发布。
- [M03 统一决策](updates/2026/2026-12-12-m03-shared-focus.md)、[M04 动作直达](updates/2026/2026-12-12-m04-direct-study.md)：今日、教练与 MCP 共享续学建议；一次进入对应练习。本地定向通过，未发布。
- [M05–M09 教练闭环](updates/2026/2026-12-12-m05-m09-coach-loop.md)：按时间预算备课、严格等价复习、低打扰干预、按概念调整教法以及效果观察。实现与实际效果分开验收；尚未发布。

## 2026-11-20：V2.2 Beta 稳定化第一批（真实 Test 演示 / 记忆 / Coach）

- **已上线**：记忆后台无 Embedding 配置时停止重复索引重试（缺少 Key 的真实语义记忆尚未开放）；延迟独立复测失败后的 Coach 建议优先核对错因，绝不直接标记掌握。两次修复均以现网镜像作父层、精确白名单、单独备份、隔离编译镜像 14 项 E2E 通过后上线；生产仍为 Alembic v78，DB/前端不受影响。
- **Test 演示**：在现有 `test` 账号中增加 894 条明确 QA 合成数据，账号身份匹配、播种幂等、其他用户隔离、真实共享教学上下文和记忆 SQL 准入 12/12 符合预期。数据只用于功能/压力验收，不参与真实用户效果统计。
- **自动化门禁**：`bash scripts/qa_beta_core.sh core`，记忆/教练 135 项通过+10 子测试，SQLite 学习与 Coach 17 项通过、PostgreSQL 同样 17 项通过；真实账号效果指标见 `scripts/qa_real_learning_metrics.py`，当前输出评估和延迟复测仍为 0。
- **后续阻断**：真正的 Embedding Provider/记忆准确率、连续错误复测的再次补学与新题、真实模型/跨日学习效果、外部连接器与题卡开关灰度、Git 工作树发布可追溯性和全历史秘密扫描。**未推送 GitHub、未宣布 Beta 毕业。**
- 详见 [V2.2 Beta 进度与验收](updates/2026/2026-11-20_v22-beta-stability-and-demo-acceptance.md)。

## 2026-10-07：记忆学习修复、新版本刷新提示

- **记忆学习一直失败**：账号首次加载时两个请求同时写入，把“学习进度检查点”和“核心画像”各写成了两份，之后读取检查点每次都报 `MultipleResultsFound`，记忆学习从未推进（受影响：用户 2 自注册起、`test` 账号）。已备份后清理正式库里的重复行；代码改为读取时取最新一份、写入时自动删掉多余的旧份，以后即使再出现也会自愈。`test` 账号清理后已正常推进。
- **新版本刷新提示**：打开着的标签页会一直运行打开时的版本。现在页面每 5 分钟（以及回到页面时）不走缓存地检查一次服务器上的版本，发现更新就提示“Mnemox 有新版本 · 刷新”，同一个新版本只提示一次。提示框和其他弹窗都上移到悬浮球上方，不再挡住它。
- 已部署：后端 `fix-540cd45523f1`，前端 `fix-a01689328777`（提交 `540cd45`、`a016893`）；后端全量 `1079 passed`，前端 78 个文件 / 478 项通过。

## 2026-10-07：教练悬浮球

页面角落新增会眨眼的教练悬浮球：重要的教练建议由它用气泡说出来（可开始、稍后、太打扰、问问教练，排队、不重复、新账号前 7 天不说），点它随时提问，每天的随手问保存在同一段教练对话里、换设备也能接上；“今天”页底部的输入框由它代替；设置里可以关掉。已部署，详见[交付记录](updates/2026/2026-10-07_coach-orb.md)。

## 2026-10-07：降低上手难度——铃铛、“今天”一件事、六个入口

针对“新用户不知道从哪下手”：侧栏从 14 个入口收成 6 个（今天、教练对话、复习、资料、计划、洞察），同类页面在顶栏用标签切换，旧网址不变；“今天”页只给一件当下适用的事（有到期复习才提复习，可“换一件”，专注用用户自己的时长，做完最小一步即算完成）；新增铃铛通知中心，系统主动提醒都保留 30 天，只有高优先级教练建议会弹出且新账号前 7 天不弹。后端新增迁移 `20261007_38`（表 `user_notifications`）。已部署，详见[交付记录](updates/2026/2026-10-07_notification-bell.md)。

## 2026-10-07：最终发布结果

**已部署，可进入小范围 Web 内测。** 以[最终发布记录](updates/2026/2026-10-07_core-beta-release.md)和 `core-beta-20261007` 标签为准：真实浏览器 9 项、前端 386 项、核心后端及两库回归通过，线上源码/资源哈希一致。此后铃铛通知中心后端（迁移 38）在该发布版之上叠加部署，见[通知铃铛记录](updates/2026/2026-10-07_notification-bell.md)；前端部分尚未完成。下方执行记录保留历史时点。

## 2026-10-07：当前状态与内测放行标准

本节是当前状态；下方日期记录描述各次实现时点，不能把历史“未开始/未部署”直接当作今天的状态。详见[核心闭环交付记录](updates/2026/2026-10-07_core-loop-closure.md)。

- **用户已实测**：ChatGPT MCP 短对话可以正常同步；OAuth 确认页与已连接应用入口已经存在。长对话补齐、真实 checkpoint 及上下文完整性仍需客户端实测。
- **本轮实现**：设置页可选记忆来源并展示 checkpoint 来源；SQL 建议依据→行动→反馈→重评→回放；反馈全类型去重与锁顺序；独立记忆事务、声明一致性；UTC 上下文；RAG 评测隔离；镜像版本与前后端文件哈希核对。后端核心/两库回归及前端 70 文件 386 项测试已通过；浏览器额外发现并修复首次引导抢焦点和番茄钟后台任务提交顺序问题，正式构建及真实浏览器 9 项验收已通过；线上部署事实按交付记录中的固定版本验收标签核对。
- **内测门槛**：基础真实流程可用、数据隔离/幂等/冲突保护可验证、出错可重试。长期帮助程度、假设是否贴合个人和真实模型回答质量，随用户使用持续观察；不要求作者独自提前证明。
- **暂不纳入本轮完成声明**：DI-2 真实 Graphiti 模型与费用验收、DI-3 全部 Neo4j 补弱/重测路径、DI-4 长期效果、Windows 桌面完整验收。图实验开关仍默认关闭。

此前知识底座验收摘要（历史记录）：

正式发布候选验收准备 + Phase 2 受控纵向切片 + **Mnemox V2 Stage 7 工程收口完成**。Stage 6 的 Neo4j / Graphiti 默认 Runtime NO-GO 继续成立；Stage 7 在不改变 PostgreSQL / SQLite Canonical 的前提下完成 Optional Neo4j selector/readiness/fallback/rollout、Knowledge/Learning Path V1、Explainable Multi-hop Association V1 和 Graphiti Temporal/Episodic Slice。最终 Stage 0～7 Knowledge/Temporal 宽回归为 `149 passed, 1 warning`，真实 Neo4j/Graphiti 专项另有 `6 passed` 且显式真机运行，前端 `27 files / 93 tests`、production build 和 lint 全过；默认 Compose 不启动 Neo4j，`--profile graph` 才启用可选图服务。Graphiti 60/300 temporal declarations correctness 均 `1.0` 但显著慢于 SQL，继续 Experimental/default-off。后续按 2026-09-28 动态用户理解方向推进（见下方更新与路线图）；WebUI dogfooding 继续承担真实技术笔记的中文/双语产品人评。

## 2026-10-04：ChatGPT MCP 的 OAuth 与用户隔离（M2，仅后端）

此前的 MCP 桥与 M1 已在本地提交 `be5c008`（未推送）。M2 让每个 Mnemox 用户在 ChatGPT 里用自己的账号授权：Mnemox 后端同时充当授权服务器和资源服务器，配置 `PUBLIC_BASE_URL` 后开启。客户端只接受白名单内的 Client ID Metadata Document（默认只有 ChatGPT，以后可加 Claude、Gemini），不开放动态注册；授权走 PKCE S256，所有跳回都带 `iss`，令牌绑定本 MCP 地址，库里只存哈希。访问令牌 1 小时；刷新令牌每次使用都换新，旧的被重用就整条连接作废。连接不用即失效的时长由用户选 7、30 或 90 天。确认请求只能在发起它的浏览器里查看和同意，同一 ChatGPT 会话 id 在不同用户之间互不影响。scope 分为 `mnemox.read` 和 `mnemox.sync`，不够时工具返回 ChatGPT 能识别的重新授权提示。新增迁移 `20261004_37`、`/.well-known/oauth-*` 发现文档（`frontend/nginx.conf` 已加转发）、确认接口和“已连接应用”接口。

按“开发阶段先简单”的决定，`/api/mcp` 仍接受 Mnemox 登录 JWT 和开发免登录模式，令牌端点也不校验 ChatGPT 的客户端签名（`private_key_jwt`），正式开放前要收紧。**确认页和“已连接应用”的前端还没做，所以真实 ChatGPT 暂时走不完连接**，要等前端阶段单独设计、确认后再做。验证：OAuth 专项 45 个测试（含用官方 MCP SDK 客户端走完发现→授权→调用→刷新的全流程）、后端全量回归 `1039 passed`、对 PoC 库副本的 19 项真实进程演练（取 chatgpt.com 上真实的客户端文档）、39 处安全检查的变异检查（38 处被测试发现，剩 1 处为双重保护的等价改动）；临时 PoC 已迁移到 37（OAuth 仍关闭）；未提交、未部署。详情见[规格书](superpowers/specs/2026-09-29-chatgpt-mcp-learning-bridge.md) 11.1 和 [PoC 指南](evaluation/chatgpt-mcp-poc.md)。

同日补上前端：独立的确认页 `/oauth/consent`（谁在申请、哪个账号、哪些权限、保持连接多久，允许或拒绝）和“设置 → 已连接应用”（列出连接、改时长、断开）。顺带修了一个旧问题：以前任何 401 都整页跳到 `/login`，丢掉原来的页面，现在登录后会回到原页面（`/login?next=`，只接受站内路径）。前端 68 个测试文件、364 个测试，以及类型检查、lint、构建全部通过；真实浏览器演练 17 项全过（登录后回到原请求、允许后带 `code` 和 `iss` 回到 ChatGPT、换令牌、调用工具、改时长、断开后令牌立即失效、换个浏览器打开同一链接只显示“已失效”、拒绝时返回 `access_denied`）。临时 PoC 的 Web 入口已开启 OAuth，等真机连接测试；2026-10-06 本地提交（未推送），未部署到正式环境。

## 2026-10-03：ChatGPT MCP 记忆来源与 checkpoint（M1，仅后端）

同步来的聊天不再只是存原文：每个用户二选一决定谁来做二次记忆。默认 `internal`，由 Mnemox 里配置的 AI 提炼（每次同步后台至多 1 次抽取 + 至多 1 次反思，合并排队；没配置 AI 提供方时走规则兜底，不花钱；单次受限但没有每日上限）。可选 `mcp`：ChatGPT 在 `sync_conversation` 里附带结构化 `checkpoint`，Mnemox 侧 0 次模型调用、0 次向量计算；引用必须在已保存的聊天里逐字出现，否则丢弃并告诉模型原因；通过的内容只生成待确认记忆，误解变成一条待确认记忆加一个明天到期的复习项，**不自动生成错题**，同一份 checkpoint 重发是空操作。新增迁移 `20260930_36`（设置表、checkpoint 台账、`checkpointed_turns` 列）和 `GET/PUT /api/external-chat/settings`；工具仍是 3 个。顺带把误解记忆的键改为稳定的 sha256，已忽略的误解不再被重新排期（旧的 Python 哈希键不匹配，可能一次性多出重复项）。

边界：**未验证真实 ChatGPT 会不会按要求附带 checkpoint、引用是否逐字、长对话是否被截断、`anyOf [Checkpoint, null]` 参数能否正确填写**；`mcp` 来源下 ChatGPT 不带 checkpoint 就没有记忆产出且不回退。目前切换来源只能走接口或改库，没有网页开关，`chatgpt_checkpoint` 来源也还没有前端标签（均需另行设计确认）。验证：后端全量回归 `993 passed`（仅排除另一个会话正在修改的事务归属架构测试）、对 PoC 库副本的 26 项真实 HTTP 进程检查、临时 PoC 已迁移到 36；2026-10-04 本地提交 `be5c008`（未推送），未部署到正式环境。步骤见[真机实验二](evaluation/chatgpt-mcp-live-poc.md)，验收明细见[PoC 指南](evaluation/chatgpt-mcp-poc.md)，设计见[规格书](superpowers/specs/2026-09-29-chatgpt-mcp-learning-bridge.md)第 9 节。

## 2026-10-02：ChatGPT MCP 聊天同步改为“接触时补齐”

诊断：ChatGPT 只在 @Mnemox 的那条消息里调用 Mnemox，没有 @ 的追问一次请求都没有，所以“每轮自动 commit_turn”在普通聊天里无法成立。MCP 桥改为 3 个工具（`search_context`、`get_learning_state`、`sync_conversation`），每个工具的返回都带已保存轮数和锚点，一次 @ 即可补齐之前缺的聊天；合并对“从锚点起发”“只发新增”“整段历史”“文字轻微改写”都宽容，已保存文字不被覆盖；每次调用写一行不含聊天内容的审计日志。服务端与自动化测试已通过。**尚未在真实 ChatGPT 上验证“收尾 @ 一次”是否真的补齐，也未部署到正式环境**；该实验不通过时，改走官方数据导出导入或浏览器扩展（后者与规格书“不依赖浏览器脚本”的决定冲突，需另行确认）。操作与判定标准见[真机实验](evaluation/chatgpt-mcp-live-poc.md)，验证说明见[PoC 指南](evaluation/chatgpt-mcp-poc.md)，方案见[规格书](superpowers/specs/2026-09-29-chatgpt-mcp-learning-bridge.md)。

## 2026-09-30：AI 初评与人工抽检

RAG 评测增加独立 AI 评审、逐字证据校验、实际输入上下文快照、风险筛查与正常结果随机抽样。离线 HTML 页面可查看依据、记录同意/分歧并导出；人工检查绑定具体答案和初评，不把 AI 评分计为人工评分。附带 6 题项目资料 AI 草稿，标注与题目来源分别记录。当前仅工作区实现及受控测试，无真实付费模型调用，未部署，DI-2 最终验收状态不变。操作见[验收指南](evaluation/context-rag-acceptance.md)，边界与验证见[交付记录](updates/2026/2026-09-30_ai-assisted-evaluation.md)。

## 2026-09-29：上下文、派生记忆与评测入口

工作区新增统一上下文预算与来源清单、按问题情境检索假设、共享已确认记忆筛选、读取时重算的派生推断视图、工具 schema 验证和续跑来源重读。真实资料/回答评测使用临时 SQL/向量索引，工程演练与真实质量结论分开记录。具体实现及验证见[本轮记录](updates/2026/2026-09-29_context-memory-quality.md)；用户后续验收见[操作指南](evaluation/context-rag-acceptance.md)。未部署，DI-2 真实模型质量与费用验收仍待完成。

## 2026-09-28：DI-2 连续记忆功能补齐

图检索增加实体/关系关联与时间线，保留后来变化的原始依据；分批重建、全新投影空间、阶段检查点、抽取修订、用户重试和用量展示已补齐。SQL/图对照评测脚本和实际预检查记录已准备，当前仍缺少本人 AI 凭据，因此真实模型质量与费用验收未完成。详见[本轮交付与边界](updates/2026/2026-09-28_di2-continuous-memory-completion.md)。均未部署，默认开关保持关闭。

## 2026-09-28：DI-0 收口、DI-1 实现、DI-2 工程验证

工作区已完成可靠经历、版本化计划与真实任务联动、开放假设及后续分组评估；学习画像提供查看依据、纠正、忽略和删除入口。Graphiti 新经历通道完成真实 SDK episode 写入、保存抽取结果、免模型重建、来源失效、跨会话检索与聊天/Coach 可选消费，沿用现有持久任务和预算设施。旧统计与画像规则已进一步统一。

隔离数据库与图服务工程验证通过，未部署；当前没有可用的用户 AI 凭据，真实模型质量/费用仍待验收，DI-2 不标为最终完成。范围、限制、验收脚本见[本批交付](updates/2026/2026-09-28_dynamic-understanding-implementation.md)。

## 2026-09-28：首批动态理解证据基础

工作区已实现首批专注证据流程：计划/实际时长与来源分离、用户自然日、规范来源与同源分组、Demo/未知/异常说明；画像、今日统计、Coach 快照和聊天读取接入统一口径。旧画像评分退出新的 AI 证据入口，EDA 的固定人格类型与人为置信度已移除；新增两库迁移及行为/接口回归。详见[本次交付与验证](updates/2026/2026-09-28_behavior-evidence-foundation.md)。

以下是当时的 DI-0 首批部分交付，后续收口见上方更新；阶段状态按[路线图 0.2](roadmap.md)推进，不能将当前描述性统计视为动态理解闭环。

## 2026-09-28：确认动态用户理解与连续辅导方向

已将后续方向纳入[需求基线](requirements.md)、[路线图](roadmap.md)、[设计决策](superpowers/specs/2026-09-28-dynamic-user-understanding.md)和[实施计划](superpowers/plans/2026-09-28-dynamic-user-understanding-plan.md)：AI 开放提出候选规律，以独立证据、情境、反例和时间变化持续评估；Graphiti 组织连续经历与记忆，Neo4j 支持知识补弱路径，SQL 保持规范来源。采用轻量统计处理质量与不确定性，复杂模型按实际缺口评估。

本次交付为方向、契约和任务文档，不包含新增业务实现、模型调用或部署；现有画像、Coach 归因和 Graphiti Temporal V1 为可复用基础，不视为新方向已经完成。阶段状态统一维护在路线图 0.2；此前 WebUI 人评继续作为图质量证据收集渠道。验证范围见[本次记录](updates/2026/2026-09-28_dynamic-user-understanding-direction.md)。

## 2026-09-12：P0/P1 稳定化优先

按工程审查进入止损修复，第一批工作区实现和本地回归完成，尚未提交或部署：离线账号分库、会话代次/共享 Cookie 预期账号核对、AI 出站连接固定与禁重定向、删除失败保留、密码字节校验与线程池、历史图片默认拒绝和资料路径精确授权。后端定向 `83 passed, 2 subtests passed`，前端 `31 files / 122 tests`，类型检查/lint/build 与 mock API Chromium 五项验收通过。旧离线库和附件未删除、未自动迁移。详见 [第一阶段记录](updates/2026/2026-09-12_p0-p1-hardening-phase1.md)。

同日完成第二批同步协议工作区实现和本地验收：原子本地写入/入队、不可变领取与精准确认、五模块幂等回执与版本检查、UTC 边界、明确冲突处理及分页防误删。新增迁移 head `20260912_23`。前端全量 `32 files / 141 tests`，后端协议/迁移/事务 `31 passed, 10 subtests passed`，安全/兼容宽回归 `98 passed, 2 subtests passed`；SQLite 实际升级/降级/再升级及 drift 检查、类型/lint/build 通过。真实 Chromium + 独立 FastAPI + SQLite 五项同步验收通过，含实际提交后响应丢失、刷新重放、版本冲突与 UI 删除确认；不是生产多设备验收。回执隐私/容量策略、旧队列恢复、完整分页/多标签页、PostgreSQL 和 Electron 仍待收口。下一批为知识抽取 Unit 事务、租约/取消和执行日预算。未提交、合入或部署，未修改真实数据；详见 [第二阶段记录](updates/2026/2026-09-12_p0-p1-hardening-phase2.md)。

第三批知识抽取治理完成工作区实现与本地验收：独立 session factory、事务外模型调用/语义预取、逐 Unit 持久检查点、新 UUID 租约与来源 fencing、worker 有界停止、UTC 执行日原子预留、降级独立计费及迟到 usage 最终化。新增迁移 head `20260912_24`；旧 LLM 记录保留并标记待核账，同用户新 run 不能绕过，不自动恢复额度。最新 24 模块宽回归 **179 passed、12 subtests passed、97 warnings**；独立 PostgreSQL 16 **26 passed**（含两个 Python 进程竞争预算）；两库合成历史升级/降级/再升级及最终 drift 检查通过。模型均为替身，未验收真实供应商账单、正式生产库或完整后端；账本恢复/保留与可选 embedding 资源治理单列待办。未提交/部署，前端既有修改保留。详见[第三阶段记录](updates/2026/2026-09-12_p0-p1-hardening-phase3.md)。

## 1. 当前阶段

Mnemox 已具备基础学习工作台、AI 对话、FSRS 复习、Agent/Coach 原型，以及 Phase 1 的学习证据、用户概念状态、同事务 projection outbox、Vault 安全同步和 SQL 记忆声明。2026-08-22 合入的 [PR #8](https://github.com/wlohf/Mnemox/pull/8) 将资料、笔记、记忆、概念和学习者状态收敛到 `RetrievalRouter`；随后 [PR #9](https://github.com/wlohf/Mnemox/pull/9) 将资料投影生命周期、质量门禁及 Qdrant no-go 合入 `main@2a54349`。

随后 [PR #10](https://github.com/wlohf/Mnemox/pull/10) 完成概念图谱和学习推荐闭环：资料正文自动生成待审核概念、括号别名、先修关系与版本化来源；更新/删除同步清理旧图谱证据，人工可确认、改名、合并、拆分或删除。错题创建和复习自动回填概念与直接学习证据；学习建议按已确认先修、FSRS 到期、活跃目标、错误频率、遗忘风险与重复疲劳解释排序。

当前增量完成 SQL 时态记忆生命周期：稳定事实键和部分唯一索引保证每个用户、每个事实只有一条开放的已确认声明；跨来源冲突进入人工审核，确认前旧事实继续生效，确认后保留严格的替代时间边界。用户可填写纠错原因、设置有效期、拒绝不准确候选和追溯完整历史；到期或删除会同步退出聊天、Coach、Agent 和引用旧事实的派生画像。默认基础流程不强制依赖 Qdrant、Neo4j 或 Graphiti；现有可选图切片与后续动态理解范围分别见技术基线和最新决策。

本轮 Coach 闭环新增独立行动尝试：建议被展示、采纳和开始后会取得一个只属于该建议的关联标识；番茄钟开始/完成/中断、复习完成和日计划草案确认会在同一事务中把真实领域事件回连到该标识。无法由系统直接观察的动作仍保留用户“确认完成/不继续”的明确回退。建议详情可回放触发信号、行动尝试和最小化后的事件时间线；策略统计与北极星指标区分真实领域行为和用户确认。计划草案仍必须由用户确认才会写入。

2026-09-02 的 Mnemox V2 Stage 0 已固定 Claim 中心知识图谱的实施契约。两份脱敏合成语料提供 50 个带人工 Claim/Evidence 标注的 Unit 和 56 个跨来源联想问题；离线 runner 直接运行现有 Association V1。显式场景 Recall@5/MRR 为 `1.0`，隐式场景为 `0.0`，跨用户泄漏和删除残留为 `0`，两次结果摘要一致且外部模型调用为 `0`。九个 V2/Neo4j/Graphiti 开关全部默认关闭，抽取预算与长度/超时边界已记录。

同日按产品负责人明确授权完成 Stage 1：新增 `knowledge_sources`、`knowledge_source_revisions`、`knowledge_units`、`claims` 和 `claim_evidence` 五张规范 SQL 表及迁移 `20260902_19`。开启总开关时，Material、Note、Obsidian 导入/同步和受控 Agent/演示写入会在原事务登记稳定来源、不可变版本和可定位 Unit；重复内容不制造新版本，内容更新使旧版本和旧 Claim 失效，删除会先 tombstone 并清除正文/摘录。手工 Claim 只能绑定当前用户、当前来源版本及能在原文精确定位的 Evidence；没有 Evidence 的 Claim 不能确认为可见。Stage 1 不启动自动抽取、不写 Claim 关系、不改变 Association V1，也不安装或运行 Neo4j/Graphiti。二者已作为默认关闭、可重建的 Shadow 候选登记，实际关系能力要等 Stage 3～4 形成真实 Claim 图后再接入验证。

2026-09-03 按本轮明确授权完成 Stage 2：规则与可选 LLM 共用严格 Pydantic Extraction Schema；Evidence 采用精确后归一的定位流程，找不到原文位置的候选不写入，所有自动 Claim 保持 `pending`。新增迁移 `20260903_20` 和 `knowledge_extraction_runs`，提供幂等输入身份、租约、过期回收、有界重试、取消、usage/统计和 Unit 级 partial；PostgreSQL 用 `SKIP LOCKED` 协调多实例，SQLite 只启动单个应用内消费者。Material/Note 在总开关开启时创建本地确定性 run，LLM 仍需独立开关；缺少 AI Key 不影响资料保存或规则抽取。资料侧栏仅展示抽取状态与待审核数。Stage 2 不持久化 ClaimRelation，不实现 Entity Resolution、Association V2 或图运行时。

同日继续完成 Stage 3：迁移 `20260903_21` 新增解析候选、Claim-Concept 链接、四类对象的知识 embedding 投影元数据和 compact outbox。canonical/alias exact 与既有同来源人工决定可以自动确认；词法/向量候选只进入人工队列，绝不自动合并 Concept。知识 Chroma namespace 与资料 chunk 分离，所有命中必须回 SQL 复核当前用户和 active/confirmed 状态；配置、模型或维度变化会删除旧 collection 投影并从规范 SQL 重建。资料侧栏提供最小审核抽屉；Chroma、Key 或超时故障时，exact/alias 与 SQL 审核路径保持可用。Stage 3 不实现 ClaimRelation、Association V2、`SqlGraphStore` 或外部图运行时。

当前开发基线仍不是新版安装包。候选版本一致性、完整 CI、Windows 签名、安装包哈希和静默安装布局已形成独立自动门禁；本地历史 PostgreSQL 16 dump→restore→head 升级已完成，但正式 PostgreSQL 升级、远程候选 CI、真实 Windows Electron 启动/安装/升级 E2E、真实 Vault 冲突/删除和版本发布仍需按[正式发布验收](release-acceptance.md)执行。

当前新增的 AgentRuntime v0 不启用开放式自主写入：只有用户在设置中明确打开“定时评估”后，服务端才低频检查复习积压；每位用户持久化上次/下次评估和失败次数，成功、跳过与失败都保留可回放任务，失败使用有上限的指数退避。启动时会补扫尚无下次时间或已经到期的用户；每位用户可配置 IANA 时区，跨午夜免打扰会把评估原子延后到本地结束点，不创建任务或日志。单用户执行有硬超时，取消当前事务后进入安全重试；PostgreSQL 多实例用偏好行锁和 `SKIP LOCKED` 跳过正在处理的用户，幂等运行键继续充当第二道保护。Coach 的“今天”统计也按该时区的 UTC 边界计算。它把一条受 Coach 冷却、每日上限、稍后提醒和负反馈约束的建议放入 Agent 面板，不会自动开始番茄钟、修改计划、创建任务或发送网页推送。Agent 页还提供调试态的多步只读 AgentKernel：任务会先持久化，每个已完成工具步骤都保存受限上下文 checkpoint，短租约由当前执行实例续期；进程中断后，启动检查和常驻回收器只回收已过期租约，旧实例不能覆盖回收结果。步骤日志通过按用户隔离的 SSE 实时订阅，断线重连从数据库回放；运行中可协作取消，失败或取消后由用户确认从下一模型步骤精确继续。完成后的 Kernel 建议只能先生成用户自有的持久确认凭据；确认接口不接收前端草案正文，而从凭据快照重建并重新验证目标归属，原子幂等状态保证重复确认不重复创建任务。系统不会在无人确认时恢复模型调用或执行写入。“本周复盘”草案同样不写入学习数据。

2026-09-01 的用量对账切片保留“估算用于调用前硬停止、供应商 usage 用于调用后对账”的双轨语义。OpenAI-compatible、Claude 和 Gemini 的非流式响应会归一化真实输入/输出 Token；每次 Kernel 尝试分别持久化真实、估算和未取得 usage 的调用数，恢复时只累计本次增量。用户可为自己的 Provider 配置每百万输入/输出 Token 美元单价，系统据此计算参考成本；缺少单价时不猜价，缺少供应商 usage 时仍以保守估算计入预算。该参考成本不是供应商发票，真实密钥/账单环境验收仍待候选门禁。

同日完成旧 Planner 的规则降级产品化：Provider 不可用、模型错误、格式/步数失败或预算耗尽时，不再只返回空失败页，而是从稳定规则简报生成最多三条明确标注 `rules_fallback` 的行动。原 Kernel 任务仍保持失败状态和 checkpoint，可供用户稍后继续；降级行动则可立即进入同一套服务端草案、目标归属复核、确认凭据和幂等执行链路。取消、租约丢失和持久化异常不会自动生成行动，避免把并发/存储故障误当作正常降级。

干预效果自学习 v0 现以默认关闭的 A/A 观察开关落地。开启后，用户按实验 ID 和版本稳定进入 control 或 shadow 桶，但两组执行完全相同的 Coach 策略；分桶元数据随建议写入不可变生命周期事件，不包含用户标识、建议标题或正文。用户级报告只把已完整经过 7 天归因窗的曝光计入接受、开始、完成、真实领域完成、放弃和拒绝统计，并单列仍在归因中的曝光与历史未埋点覆盖。报告固定标记 `policy_behavior_changed=false` 和 `decision_readiness.ready=false`，不会依据小样本或相关性自动调参；Agent 页仅在服务器显式启用开关时展示观察状态。

知识巩固周报已完成第一条安全纵向切片：服务按用户 IANA 时区计算本地自然周的 UTC 半开扫描范围，只读取当前用户最近的笔记、已完成复习和错题线索，并排除其他用户、上周数据及 vault 中已标记 `missing` 的笔记。每条来源带稳定类型/ID/观察时间、内容版本指纹、页面路由和 `mnemox` / `obsidian_read_only` / `obsidian_conflict` 所有权；这些来源连同复盘结论形成稳定内容哈希与草案键，输入不变即可重复生成，来源变化会产生新键。Agent 页展示有限来源摘录并允许复制 Markdown；服务不会创建笔记、修改计划、隐式计算画像或回写 Obsidian，关闭或丢弃草案即完成回滚。四层路由的资料/概念/时态记忆扩展和任何写回协议仍未开放。

底层事务契约现已先在用户画像投影和 Agent 只读工具落地：`compute_and_save_profile` 只在当前 SQLAlchemy unit of work 中计算、upsert 和 `flush`，不再从服务层提交调用方事务；请求、后台 worker 或批处理入口统一决定何时 commit/rollback。过期画像刷新在 savepoint 中隔离失败，避免一次派生计算破坏外层事务；番茄钟提交后的独立画像 worker 显式提交并在失败时回滚。学习快照只读取已有画像，不再因为组装 Agent/Coach 上下文而产生隐式写入。`AgentManager.call_chat_tool` 同样只 flush 审计日志，避免 AgentKernel 的一次只读查询提前提交 checkpoint 或其他待处理状态。相关回归证明调用方回滚会同时撤销画像、工具日志和同事务业务数据。

画像首次写入的并发地基也已加固：PostgreSQL 与 SQLite 不再通过“先查、再插入/更新”决定写法，而是直接以 `user_profiles.user_id` 执行原子 upsert；两个请求同时首次生成同一用户画像时由数据库唯一约束仲裁。冲突更新使用显式字段所有权清单，不覆盖学习风格、AI 评估等其他画像生产者字段；服务仍保持 flush-only，未重新取得调用方事务的提交权。

为防止事务边界随着后续功能重新扩散，服务和 Agent 目录现有的每个 `.commit()` 都必须登记到事务所有权清单，并归类为跨存储恢复检查点或独立 worker 短事务。AST 架构门禁会同时拒绝未登记的新提交和已经不再存在的过期白名单；画像计算、学习快照和 Agent 只读工具另有反向约束。资料/检索跨 SQL 与向量库的提交点因此变成显式待收敛 saga，而不再是无法盘点的隐式副作用。

检索投影首次创建也已从“先查后插”改为 PostgreSQL/SQLite 原子冲突处理：数据库现有的用户/来源/后端唯一约束直接仲裁身份，每次确保后重新读取唯一生命周期行。重复或并发首次索引不会创建第二条 `retrieval_projections`，且不需要新增迁移。

长耗时检索变更现已增加同用户 fencing：SQLite/单进程用本地锁，PostgreSQL 用独立连接持有 session advisory lock，因此 manifest 与终态之间的提交不会释放顺序边界。等待完成后会重新读取规范 `materials`，旧 ORM 快照不能覆盖新版本；整用户 rebuild/purge 与单资料 ingest/forget 使用同一边界。取消或解锁失败不会把仍持锁的物理连接送回池。真实 PostgreSQL 的锁持有/释放断言已加入候选门禁，本地环境仍按外部专项跳过。

同一轮还建立了共享 UTC 时间契约：数据库时间继续使用兼容 SQLite/PostgreSQL 的 naive UTC，所有带偏移输入先换算到 UTC 后再去除 `tzinfo`，Agent、Coach、学习事件、记忆声明、画像、学习快照、检索投影和 projection outbox 的 API/健康快照时间统一输出 RFC 3339 `Z`。这些链路的“今天”不再依赖服务主机本地时区；Coach 免打扰、自然周和每日上限仍通过显式 IANA 用户时区计算 UTC 半开边界。旧报表中为兼容历史数据而明确采用本地墙上时间的统计语义暂不改动，后续须独立迁移并核对历史结果。

错误诊断边界也已统一：新的安全错误工具会在截断前清除 Authorization/Bearer、常见 API Key/Token/密码字段、URL 凭据与查询密钥、常见供应商 Token、JWT 和私钥块，并把控制字符与多行上游响应压成有界单行。Agent 失败任务与日志、Planner fallback、RAG 状态、检索投影、projection outbox、后台 worker、AI/RAG API 错误和关键降级日志已接入；关键任务不再把原始异常 traceback 直接写入日志。现有 Agent/outbox/检索投影读取边界也会再次脱敏，避免旧错误正文经 API 返回。

同一诊断边界现已增加结构化契约：错误码由业务调用点按恢复动作定义，摘要先脱敏限长，16 位关联指纹只对错误码和安全摘要计算。Agent 失败任务、RAG、检索投影、outbox/DLQ 与两个常驻 worker 已接入；worker 公开健康状态继续隐藏正文，只暴露类别和指纹。`[REDACTED]` 占位符的二次处理也已幂等，历史行读取不会因重复脱敏改变摘要或关联结果。

数据库中更早的诊断行现已具备受控清理路径：命令默认 dry-run 并只输出各表聚合计数，显式 `--apply` 后才由命令入口提交；底层服务分页 flush 但不拥有 commit，因此整批仍可回滚。清理只覆盖失败任务/日志的已知诊断键和两个投影的 `last_error`，不会递归修改 payload、用户业务正文或成功记录；重复运行保持幂等。外部集中日志、备份与历史导出仍需单独制定保留和访问策略。

运行时兼容边界同步清理了 Pydantic v2 的字段集合弃用警告：目标/任务、对话和笔记更新统一通过共享帮助函数读取 `model_fields_set`，仅在 v1 环境回退旧属性。显式 `null` 与未提供字段的更新语义保持不变；专项已在把弃用警告提升为错误的模式下通过。

为避免把“没有真人数据”误解为“无法测试”，开发基线另有隔离的虚拟学习者回放：固定场景覆盖建议的真实领域完成/用户确认/放弃、归因窗口、中断恢复、复习按时率、有效学习时段，以及复习积压触发、冷却和“太打扰”抑制。它直接通过真实事件账本和指标服务计算，但明确只作为回归测试，不能用来证明策略对真人有效或升级学习者模型版本。Agent 页面现在也展示四项行为指标及其观察范围，后台运行只在生成实际建议或失败重试时留下简洁记录。

## 2. 当前交付快照

| 范畴 | 状态 |
| --- | --- |
| 版本与发布 | `v1.3.0` 仍是唯一当前正式版本；已新增可重复的候选验收 workflow 和发布前置检查，且会拒绝新提交复用旧 tag。尚未选择下一版本，tag、GitHub Release 和公开安装资产保持不变。 |
| 统一检索 | `RetrievalRouter` 统一资料、笔记、概念、记忆与学习者状态；主聊天、ChatAgent、AgentKernel 和资料搜索均通过路由查询。 |
| 检索生命周期 | `retrieval_projections` 与 `retrieval_projection_chunks` 记录来源版本、配置指纹、状态、错误和分块；支持 ingest、refresh、forget、retry、rebuild 和用户隔离。 |
| 检索质量 | 16-case 固定质量集覆盖 Recall@5/10、MRR、NDCG、延迟、跨用户泄漏、删除残留、空查询和无 embedding 降级；hybrid Recall@5 为 `0.9833`。 |
| Qdrant 决策 | 真实 Qdrant Local 比较 dense+sparse+RRF、轻量词项重排和 sparse-only fallback；未满足明显优势门槛，不加入运行时依赖。 |
| 概念图谱 | SQL 概念、别名、五类关系、来源摘录、审核和操作审计已接入；支持资料更新/删除清理、人工身份治理、错题回填、先修缺口和跨用户/环路拦截。 |
| 学习推荐 | 强弱证据分别约束掌握与风险；状态保存答题/正确/提示计数，并结合 FSRS、目标、错误和已确认先修生成只读、逐项可解释的下一步建议。 |
| 时态记忆 | 稳定事实键、当前事实部分唯一约束、历史重复回填、冲突审核、旧事实保留、确认替代、纠错原因、到期失效、全入口过滤、派生画像删除和跨用户隔离均已实现。 |
| Mnemox V2 Stage 0～7 | ✅ **Stage 7 工程收口完成。** Stage 0～5 工程主链已收口；Stage 6 的 Neo4j/Graphiti 默认 Runtime NO-GO 证据保留；Stage 7 完成 Optional Neo4j Runtime、Knowledge/Learning Path V1、Explainable Multi-hop Association V1、Graphiti Temporal/Episodic Slice、默认/graph Compose 边界、真实 Neo4j/Graphiti integration 和 Architecture Story。最终宽回归 `149 passed, 1 warning`；真实 Neo4j Shadow/Knowledge Path `4 passed`，真实 Stage 6/7 Graphiti 各 `1 passed`；前端 `27 files / 93 tests` + build/lint 通过。Graphiti V1 不摄入 staged conflict/聊天原文，外部 LLM/embedding/reranker 调用为 0；60/300 temporal declarations correctness `1.0`，但 p95 `192.20/138.55ms` vs SQL `4.77/2.92ms`，故继续 Experimental/default-off。真实技术笔记的人评移交 WebUI dogfooding。 |
| 数据库 | SQLite lightweight migration 与 Alembic 唯一 head 为 `20260903_21`；全新一次性 PostgreSQL 16 通过 `alembic check` 和 10 项候选门禁，其中包含 extraction/projection worker 的真实 `SKIP LOCKED`。另已把旧迁移点的固定历史数据用 PostgreSQL 16 `pg_dump -Fc` 恢复到新库、升级至 head，并通过数据保留专项与 drift 检查。正式源库仍未升级。 |
| 前端 | 资料侧栏展示检索投影、知识抽取和待审核 Claim/概念解析状态；概念解析抽屉支持关联、关联并新增别名、新建、忽略及转到概念合并页，已用真实 Chromium 检查桌面与 `390px` 窄屏；`/mastery`、`/memory` 与 `/agent` 保持既有能力。 |
| 主动 AgentRuntime v0 | 服务端低频 worker 只扫描已明确 opt-in 且到期的用户；首个场景为复习积压，具备启动 catch-up、IANA 时区、跨午夜免打扰延后、单用户硬超时、完成/跳过/失败任务、有界重试，以及 PostgreSQL `SKIP LOCKED` 多实例防重复代码门禁。多步只读 Kernel 另具备预备任务、短租约/过期回收、受限上下文 checkpoint、下一步精确续跑、SSE 实时订阅/断线回放、取消、用户隔离、供应商真实 Token/配置单价参考成本对账、可重试的规则 Planner 降级和基于持久凭据的幂等行动确认；Coach 自学习新增默认关闭、永不改策略的 A/A 观察与 7 天成熟归因报告；知识巩固周报新增用户/自然周隔离、稳定来源版本和 copy-only Markdown 草案。续跑和写入均要求用户确认。 |
| 本地回归 | 2026-09-03 后端 `549 passed, 15 skipped, 58 subtests passed`，Stage 0～3/迁移/事务关键组合专项 `64 passed`；全新 PostgreSQL 16 候选门禁 `10 passed`，历史 dump 恢复升级专项 `1 passed`，`alembic check` 无 drift。前端 `27 files / 93 tests passed`，build、lint 与桌面/窄屏 Chromium 检查通过；桌面端最近一次为 `22 passed`。Stage 3 记录式合成 Top-5 Recall `1.0`、跨用户和自动语义合并 `0`，但尚未完成真实 embedding provider 质量抽样。版本一致性 preflight 通过；远程候选 workflow 仍待执行。 |
| 已通过 CI | PR #8、PR #9、PR #10 与 [PR #11](https://github.com/wlohf/Mnemox/pull/11) 均已通过 Backend、Frontend、PostgreSQL 16、多 worker、Chromium、Windows smoke 和 Repository integrity；新增时态记忆迁移已完成真实 PostgreSQL 16 验收。 |

## 3. 已通过的远程验收

PR #8 于 2026-08-22 07:32 UTC 合入 `main@5da524c`，对应 [GitHub Actions run 32559668354](https://github.com/wlohf/Mnemox/actions/runs/32559668354)。随后 PR #9 合入 `main@2a54349`，对应 [GitHub Actions run 32564219532](https://github.com/wlohf/Mnemox/actions/runs/32564219532)。SQL 时态记忆 [PR #11](https://github.com/wlohf/Mnemox/pull/11) 对新增 `20260823_12` 迁移再次执行并通过全部门禁，对应 [GitHub Actions run 32633212169](https://github.com/wlohf/Mnemox/actions/runs/32633212169)。每次远程验收中的六个任务均成功：

1. Frontend / Node 20。
2. Repository integrity。
3. Desktop / Windows / Node 20 smoke。
4. PostgreSQL 16 / migration and multi-worker acceptance。
5. Backend / Python 3.11。
6. Browser / Chromium / critical paths。

其中 PostgreSQL 任务已实际执行空库升级、`SKIP LOCKED`、共享重试策略、双 worker exactly-once、独立心跳和 `alembic check`；Chromium 已实际验证 Agent 草案取消无副作用、确认后恰好执行一次。上述结果不再标记为“待执行”。正式生产数据库升级和真实桌面安装验收仍未完成。

## 4. 检索质量与技术选型

| Backend | Recall@5 | MRR | NDCG@10 | P95 |
| --- | ---: | ---: | ---: | ---: |
| SQL keyword | 0.9833 | 1.0000 | 0.9158 | 13.69 ms |
| Chroma dense | 0.8500 | 0.8800 | 0.7782 | 8.19 ms |
| Chroma + keyword + RRF | 0.9833 | 0.9667 | 0.8782 | 9.12 ms |
| Hybrid，无 embedding | 0.9833 | 1.0000 | 0.9158 | 6.53 ms |
| Qdrant dense + sparse + RRF | 0.9500 | 0.9667 | 0.8912 | 12.79 ms |
| Qdrant + 轻量词项重排 | 0.9833 | 0.9667 | 0.8932 | 9.38 ms |
| Qdrant sparse-only | 0.9833 | 1.0000 | 0.9158 | 5.04 ms |

所有后端的跨用户泄漏、删除后残留均为 0，空查询兼容。该质量集使用小型合成语料和确定性本地 embedding；延迟为单次进程内采样，不能外推为生产性能或 Windows 打包证据。详细步骤、约束和 no-go 决策见 [检索生命周期与质量 ADR](superpowers/specs/2026-08-22-retrieval-lifecycle-quality-adr.md)。

```bash
cd backend
python evaluate_retrieval.py --backend hybrid --min-recall-at-5 0.75 --summary-only
pip install -r requirements-spike.txt
python evaluate_retrieval.py --backend all --include-qdrant --summary-only
```

常规 CI 只运行现有生产 hybrid 质量门禁；Qdrant 依赖和实验明确保持可选。

本地全量回归的 15 个跳过项均属于当前环境未提供的外部平台、真实凭据或可选依赖专项；本轮另用一次性 PostgreSQL 16 完成 Stage 3 本地数据库门禁与历史 dump 恢复升级，远程候选验收仍须由 GitHub Actions 执行。Qdrant 继续只保留为已否决的可选 Spike，不进入发布运行时。

## 5. 历史验证与发布边界

- v1.3.0 发布时后端为 `152 passed, 53 subtests passed`，前端为 `19 files / 60 tests passed`，桌面端为 `21 passed`。
- 2026-08-05 完成学习者模型、同事务 outbox、525 条事件分页重放、SQLite/Alembic 升级和一次性 PostgreSQL 16 数据保留演练。
- 2026-08-13 完成 Phase 1 主线整合与 outbox 运维收口；聚焦后端回归为 `61 passed`，前端为 `22 files / 67 tests passed`。
- 2026-08-19 通过 PR #5 收敛 ContextStore、Coach 归因、Vault 安全和 SQL 记忆声明；当时 head `20260816_09` 仅为历史记录，不是当前数据库版本。
- 2026-08-22 PR #8 交付统一 `RetrievalRouter`，并完成 PostgreSQL 16、Chromium 和 Windows smoke 的真实远程 CI 验收。
- 2026-08-22 PR #9 完成 SQL 检索投影、更新/删除/重建生命周期、状态 UI、离线质量门禁与 Qdrant no-go。
- 当前增量完成可审核 SQL 概念图谱、来源生命周期、身份治理、先修缺口、错题/FSRS 证据回填及解释型推荐；尚未单独创建新版 tag、安装包或 GitHub Release。
- 2026-08-23 完成 SQL 时态记忆事实身份、部分唯一约束、冲突审核、确认替代、纠错原因、自动失效和派生画像清理；Graphiti 不进入运行时依赖。
- 2026-09-03 完成 Mnemox V2 Stage 0～3：在 Claim 评测契约、规范 SQL、统一抽取和可恢复 run 之上，新增不自动语义合并的 Entity Resolution、ClaimConceptLink、知识专用 Chroma 投影、compact outbox 与人工审核；SQLite/PostgreSQL 门禁及本地历史 dump 恢复升级已通过。
- 2026-09-04 完成 Mnemox V2 Stage 6：Neo4j / Graphiti 均完成真实 SDK/数据库 Shadow 门禁并得出“默认 Runtime NO-GO”；原因是当前净收益与运维成本门槛失败，而非正确性失败。同日新增图架构演进决策：为了真实 graph-native 产品能力、系统学习与工程作品集价值，Stage 7 重新打开为 Optional Neo4j Backend + Graphiti Temporal Slice，默认产品路径仍保持 SQL。

## 6. 下一阶段执行顺序

1. **发布候选验收**：选择 `v1.3.0` 之后的新版本，在干净候选提交上运行完整远程 CI、签名 Windows 构建、哈希和静默安装门禁；随后完成真实 Electron E2E。本地历史 PostgreSQL 恢复升级已通过，不替代发布窗口中的正式快照核验。
2. **AgentRuntime 单场景验收**：验证 opt-in 的“复习积压 → Agent 面板建议 → 用户确认草案 → 行动/反馈 → 回放”链路，以及 Kernel SSE、租约过期回收、checkpoint 精确续跑、取消、失败重试和规则 Planner 降级；预算会在调用前硬停止，调用后会归一化供应商真实 usage 并按用户配置单价计算参考成本。下一步补真实密钥/账单抽样核对与原生/LangGraph 对照，不扩大到开放式自动执行或通用多 Agent。
3. **生产升级与发布**：候选全部通过后，冻结写入、保留快照、显式升级正式源库，再创建新 tag、Release 和公开安装资产；全过程按[正式发布验收](release-acceptance.md)停止条件执行。
4. **云端 WebUI dogfooding / 真实笔记人评**：Stage 7 工程收口已完成。下一步优先准备云端可测试入口，让用户直接导入自己的中文/英文技术笔记，观察 Claim、Concept/Relation、Association、Knowledge Path、Multi-hop explanation 与 Temporal Memory 的真实效果；真实人评结果与长期灰度数据单独记录，不回写成 Stage 7 合成工程结论。默认部署继续不强制 Neo4j/Graphiti。
5. **Mnemox V2 Stage 4/5 真实质量验收**：继续并行补真实匿名中文/双语语料、真人牵强率和产品灰度。Graph backend 深化不能替代产品质量验收。

Stage 6 的“双 NO-GO”继续作为重要历史证据：它回答的是“是否应该默认切流”；Stage 7 的重新打开回答的是“是否值得把目标技术做成真实可选能力并承载 graph-native 场景”。两者不冲突。
