<div align="center">

[English](README.en.md) · **中文**

<img src="frontend/public/favicon.svg" alt="启问 Maieutor 标志" width="68" />

# 启问 Maieutor

**不替你学，教你会学。** · *Learn how to learn*

**面向真实掌握的开源、可自部署 AI 学习教练：全链路静默蒸馏教材认知骨架与个人学习 DNA（支持一键导出 `SKILL.md`），按需现场生成任意学科通用交互式学习卡片（Intelligent UI），结合静默备课、夜间笔记诊断、跨日续学与 48h 变式复测，验证你能否真正独立做到。**

[![License: MIT](https://img.shields.io/badge/License-MIT-2f6f4e.svg)](LICENSE)
[![Docker](https://img.shields.io/badge/Docker-Compose-2496ed.svg)](#自部署直接复制给-ai-agent)
[![Backend](https://img.shields.io/badge/Backend-FastAPI%20%2B%20SQLAlchemy%202-009688.svg)](#技术栈与目录速览)
[![Frontend](https://img.shields.io/badge/Frontend-React%2018%20%2B%20TypeScript-3178c6.svg)](#技术栈与目录速览)

[在线体验](https://maieutor.com) · [Windows v2.5.2](https://github.com/wlohf/Maieutor/releases/tag/v2.5.2) · [为什么做启问](#为什么做启问) · [核心能力](#核心能力与差异化优势) · [自部署](#自部署直接复制给-ai-agent) · [高频避坑](#高频避坑)

注册后可以免 Key 试做样题。自由对话需要连接自己的模型，备课和课后整理也可能消耗模型额度。网页版独立更新，桌面功能以对应版本的发布说明为准。

<br />

<img src="docs/assets/maieutor-landing.png" alt="启问 Maieutor 首页与核心学习闭环" width="96%" />

</div>

---

## 为什么做启问？

学习本身是一件反人性的事。但现有的学习方式和 AI 工具，普遍存在四个绕不开的痛点：

1. **「看懂了」的流利度错觉**：直接问通用 AI 拿标准答案、刷课或反复划线，当下觉得全懂了，合上书或换一道题立刻卡壳。
2. **学习软件越做越重，工具本身变成负担**：为了让 AI 配合学习，用户要自己拆大纲、挑方法论按钮、管错题本、填计划表——还没开始学，精力已经耗光在「学怎么用软件」上。
3. **大资料失焦、长对话失真、AI 误判污染记录**：几百页 PDF 丢给普通聊天窗容易超上下文或抓不住重点；聊到几十轮一压缩，前面的具体案例和卡点就丢了；AI 中途误解用户意思，还会把「假错题」写进复习库和长期记忆。
4. **只背孤立卡片，无法真正迁移**：脱离上下文脉络死背零散 Anki 卡，很容易只记得原题措辞，换个真实场景照样不会。

**启问的核心思路只有一句话**：把认知科学里真正有效的机制（苏格拉底追问、费曼复述、主动回忆、FSRS 间隔重复、变式迁移）全部隐藏在交互背后——**你只需要决定「我想学什么」，拆章、排路线、做计划、出题、防误判沉淀、跨窗口接续与 48 小时后换情境复测，全部交给系统闭环完成。**

---

## 核心能力与差异化优势

### 最新核心能力升级（含 2026-12 全链路蒸馏与 Intelligent UI）

- **全链路静默知识与学习 DNA 蒸馏引擎（支持导出 `SKILL.md`）**：导入教材、单篇资料或整个文件夹后，优先蒸馏当前聚焦章节、后台空闲静默并拢全书与跨篇认知骨架（双进度条 + 在线认知骨架抽屉），自动提炼核心心智模型、易混边界、概念先修链与试卷题眼；同步将长期对话、错题与卡点蒸馏为透明可查看、可手工微调、可一键恢复的**「我的学习 DNA」**；单章/整书/文件夹支持一键导出标准 **`SKILL.md`**，带去 Claude / ChatGPT / Cursor / Obsidian 复用。全系统 7 大模块动态联动（真实模型盲测 A/B 教学评分 **6.4 → 9.3，+2.9 分**）。
- **通用交互式学习卡片（Intelligent UI）**：告别早期固定的几个学科小演示——无论财报毛利率/净利润模拟、函数切线、概率分布还是算法步骤，需要看变化时教练可在安全沙盒中按需现场生成**可调参数、实时计算、图表联动**的交互式学习卡片，并支持「引用这一步」连当时的数字一起带进追问。
- **自然语言松绑 + 工具/Skill 渐进式披露 & 每日自复盘**：拆除大量僵硬正则拦截，准确理解打断纠偏、否定、改口、复合需求与简短专业回答；工具与教学 Skill 改为首轮 ≤ 10 个渐进式披露（教练按需调用 `read_distilled_knowledge` 等工具，不塞爆提示词），每日零额外 Token 复盘调用习惯，常用能力自动靠前；采用**弹性分段教学节奏**，告别长文刷屏且不设生硬字数截断。
- **后台静默备课、夜间笔记诊断与原答反馈闭环**：空闲时结合蒸馏骨架与上次停点按章备课；默认启用主模型夜间轻读个人笔记，次日自然抛出反例追问（原笔记绝不擅自篡改）；识别教材课后习题、按难度筛选随堂题，并用 48 小时无提示防泄题独立复测验证真实掌握。
- **四大主流协议与生产级并发加固**：精简为 OpenAI Chat Completions / OpenAI Responses / Anthropic Messages / Gemini 四大主流协议（兼容自定义厂商与本地 Ollama / LM Studio）；消除后台任务持写锁调用模型，完善预算退避、错误精细分类与断线重放恢复。

[v2.5.2 发布说明](release-notes-v2.5.2.md) · [v2.5.1 发布说明](release-notes-v2.5.1.md) · [v2.5.0 发布说明](release-notes-v2.5.0.md) · [近两周完整更新与推广亮点汇总](docs/updates/2026/2026-12-20-promotion-14day-summary.md)


| 维度 | 传统 AI 聊天 / 普通笔记工具 | 启问 Maieutor |
|---|---|---|
| **静默知识与学习 DNA 蒸馏** | 每次重新猜你是谁、每轮生吞零散切片；数据锁死在平台 | **随学随蒸当前章 + 后台蒸全书/单篇/文件夹骨架** + **透明可改「我的学习 DNA」** + **一键导出标准 `SKILL.md`**；全系统 7 大模块按需联动 |
| **交互式理解体验** | 纯文字刷屏或只支持极少数固定学科工具 | **通用交互式学习卡片（Intelligent UI）**：任意学科在安全沙盒按需现场生成可调参数、实时计算的交互卡片，并支持引用参数继续追问 |
| **超大与扫描 PDF** | 通读整本书易超上下文、扫描版无法读 | **P0/P1/P2 章节优先异步预处理 + 跳章抢占 + 按章增量检索**；扫描版内置**懒视觉 OCR、阅读页即时截取与视觉降级链** |
| **资料与笔记管理** | 原文与个人笔记混杂，编辑割裂 | **统一资料库与笔记文件树**（权威原文与个人笔记隔离）+ **Obsidian 风格无工具栏实时 Markdown 编辑器**（手打 `- [ ] ` 勾选、原位 Mermaid/导图、一键拖拽图表进笔记、静默自动保存） |
| **路线与导图** | 导图静态空泛不可改 | **XMind 风格零弹窗画布思维导图编辑**（原位增删改撤销、多行节点、节点插入教材原图、`present_mindmap` 主动呈现）、**文件夹级导图** + 结合蒸馏先修链的 AI 动态路线 |
| **学习计划与节律** | 手工填表脱离真实习惯 | **月 / 周 / 日三层计划 + 习惯感知 AI 分层规划器** + **主题融合番茄钟统计环图**：结合上游月/周重点、跨午夜/分峰作息节律、完成率与到期复习生成计划 |
| **错题与记忆沉淀** | 边聊边写易受误判污染；人工分类繁琐 | **基于原话的课后整理**（跨时段撤回、原话溯源）+ **结合蒸馏边界的 AI 静默自动打标** + **夜间笔记诊断（默认开启主模型）次日反例追问** |
| **长期记忆与续学** | 开新窗丢上下文；硬规则机械拦截 | **三层跨窗口续接** + **工具/Skill 渐进式披露 & 教练每日零成本自复盘** + **主动元认知雷达 / 无锁可逆记忆压缩 / 跨学科迁移** |
| **跨日复习与部署** | 孤立背题；依赖多套外置向量/图库 | **48h 知识脉络 + 防泄题换情境变式复测**；**PostgreSQL / SQL 单一存储收敛架构（110 版迁移）**，零外置向量/图数据库，支持 4 大主流协议与本地 Ollama |

---

### 0. 全链路静默蒸馏引擎：把厚书蒸成认知骨架，把你蒸成学习 DNA

- **随学随蒸 + 全书后台无感蒸馏（双进度条 + 认知骨架抽屉）**：打开想学的章节，系统优先蒸馏该章细粒度心智模型、易混边界与反例；其余章节在空闲时自动 Map-Reduce 并拢成整书概念依赖链，并完整支持**无章节单篇资料直蒸**、**文件夹跨资料横向蒸馏**与**试卷题眼套路提炼**。
- **「我的学习 DNA」透明可控**：从真实对话、错题与纠偏中静默提纯你的思维切入路径、弹性分段节奏、高频盲区与正反对照校准样本；在「记忆与洞察」页支持**在线展开查看、手工微调、一键刷新、一键恢复 AI 自动版**。
- **按需查阅 + 一键导出标准 `SKILL.md`**：主教练通过 1 行渐进式索引提示与 `read_distilled_knowledge` 工具按需查阅蒸馏骨架，绝不塞爆系统提示词；任意章节、整书或文件夹骨架均可**一键导出为标准 `SKILL.md`**，直接带去 Claude / ChatGPT / Cursor / Obsidian 复用。

<p align="center">
  <img src="docs/assets/maieutor-materials.png" alt="启问资料工作区：全书 6/6 章蒸馏完成进度条与展开的 7 大核心心智模型认知骨架抽屉" width="49%" />
  <img src="docs/assets/maieutor-memory.png" alt="启问记忆与洞察页：透明可查看、可手工微调的我的学习 DNA v1 档案" width="49%" />
</p>

<p align="center">
  <img src="docs/assets/maieutor-distillation.png" alt="启问全链路静默蒸馏展示：认知骨架、学习 DNA 与 SKILL.md 导出" width="49%" />
  <img src="docs/assets/maieutor-intelligent-ui.png" alt="启问通用交互式学习卡片（Intelligent UI）：可调参数实时计算的生意利润模拟器示例" width="49%" />
</p>

---

### 1. 统一资料库与笔记文件树、大 PDF 优先预处理与扫描版懒 OCR

- **权威资料与个人笔记统一树 & 严格隔离**：在同一文件树下分栏管理「学习资料」与「我的笔记」，既能把整夹资料一次性或动态绑定到多个项目，又确保个人笔记绝不污染权威原文检索；桌面端支持系统资源管理器直开文件与一键复制路径。
- **Obsidian 风格无工具栏实时 Markdown 编辑器**：去掉冗余工具栏，提供原位所见即所得写作体验——手打 `- [ ] ` 自动转为可点击任务勾选框，原位渲染 Mermaid 图表与交互式思维导图，支持图片粘贴拖拽上传、静默后台自动保存与秒开切换。
- **长 PDF 章节优先异步预处理队列（P0/P1/P2）**：上传大型 PDF 秒建目录树后，后台按章节优先队列增量切分检索分片与提取插图；学习者跳转任意章节时触发 **P0 跳章抢占**，无需等待整本书解析即可边读边搜；同步内置后台零 LLM 费用护栏。
- **扫描版 PDF 按页识别**：自动识别无文本层扫描版 PDF，按阅读页触发视觉 OCR 与截图精讲；未配视觉模型或识别失败时仍可阅读原始页面。
- **多源导入与文件夹级导图**：覆盖 **PDF / DOCX / PPTX / EPUB / Markdown / HTML / TXT / 代码文件**、嵌套文件夹、`.zip` 压缩包与 SSRF 安全网页剪藏，并支持生成「全书静态导图」「文件夹级聚合导图」与「AI 动态学习路线」。

<p align="center">
  <img src="docs/assets/maieutor-materials.png" alt="启问统一资料库与笔记文件树、目录精读与知识点掌握进展" width="96%" />
</p>

### 2. 隐式教学教练、XMind 风格画布导图与可调宽沉浸工作台

- **隐藏方法论，保留好节奏**：默认自动激活你在设置中配置的提示词模板，按「大白话与实例 → 苏格拉底追问 → 划词临时追问小窗 → 费曼输出验收」推进；内置 `/mindmap`、`/diagram` 等 Skill 与自定义 `.md/.json` Skill 随时按需调用。
- **XMind 风格零弹窗画布思维导图编辑**：教练可通过 `present_mindmap` 主动呈现带跨分支关联线的交互导图；在对话、章节、笔记等导图视图中支持**原位双击编辑、增删节点、撤销/重做、`Shift+Enter` 自动增高多行节点**，也可按章节拼接全书导图。
- **AI 结构化表单题卡（QuestionSetCard）与可调宽对话栏**：自测时 AI 主动下发单选/判断/简答交互题卡，点选即整理进输入框；支持自由拖拽调节对话栏宽度与可调宽右侧精读分栏。
- **会话摘要流式架构与模型体验增强**：采用三段流式超时、30 分钟缓存模型前测 + 失败后反测分诊机制，完整兼容推理/思考模型；支持在模型供应商创建后随时修改自定义显示名称。

<p align="center">
  <img src="docs/assets/maieutor-coach.png" alt="启问学习教练对话、XMind 风格可编辑交互导图与临时概念追问" width="96%" />
</p>

### 3. 月 / 周 / 日三层学习计划与习惯感知 AI 分层规划器

- **三层联动计划体系**：在「计划与目标」页提供 **月 / 周 / 日三段式切换**，联动月历与可折叠周带，在写「日计划」时自动承接「本周聚焦」与「本月目标」上游语境，与目标任务卡、今日页清单双向实时同步。
- **习惯感知 AI 分层规划器**：规划器不只机械拆目标，还会自动读取你的**月/周上游计划、近期番茄钟专注节律、任务完成率与到期 FSRS 复习压力**，生成符合个人节奏的可执行清单，一键勾选复盘。

<p align="center">
  <img src="docs/assets/maieutor-plans.png" alt="启问月周日三层学习计划、习惯感知 AI 规划器与实时勾选清单" width="96%" />
</p>

### 4. 课后整理、AI 静默分类打标与夜间笔记诊断

- **课后核对原答**：整理时直接读取原始消息，结合后续澄清减少误判。可以通过 **`[溯源原话]`** 核对上下文，用 **`[× 误判，移出]`** 纠正记录。
- **AI 静默自动分类打标**：新沉淀与导入的 Anki 记忆卡、错题由后台静默完成学科/主题归类与标签补全，告别手工整理错题本的繁琐负担。
- **夜间笔记后台诊断 + 次日反例追问**：夜间在后台静默诊断你当天写下的学习笔记，识别潜在概念盲区或逻辑跳跃，次日在「今天」页柔和注入 1 个**苏格拉底反例追问**，把写笔记从「记完就忘」变成真正的主动检验。

<p align="center">
  <img src="docs/assets/maieutor-cards.png" alt="启问 FSRS 间隔记忆卡、自动分类标签与错因沉淀" width="49%" />
  <img src="docs/assets/maieutor-graph.png" alt="启问多领域知识星图与跨学科概念脉络" width="49%" />
</p>

### 5. 多窗口三层续接、长期记忆治理与教练自主调优

- **多窗口学同一章**：进度绑定章节而非单个聊天窗。切换窗口时结合结构化章节交接卡、近期原话与带 `[conv#ID msg#range]` 坐标的摘要，通过 `read_conversation` 回查原文。
- **长期记忆治理与主动元认知**：内置**主动元认知雷达、可逆记忆压缩、跨学科结构迁移**；通过**每日需决策条目上限**与**单层 AI 旁观者洞察面板**避免记忆审核疲劳；提供 **5-Tab 统一多选批量删除与可折叠分类分组**；支持 Agent 内部自适应调优记忆提炼策略。

### 6. 48h 脉络变式复测、「今天」单主行动驾驶舱与单库轻量化生态

- **48 小时自动化脉络 + 换情境变式复测**：到期复测顶部嵌入 **`前置概念 → [当前概念] → 下游/易混概念`** 脉络定位条，先串联关系再做换情境变式题；看提示答对记为 **`提示后答对`** 保留独立复测，绝不拿虚假百分比糊弄自己。
- **「今天」页唯一主行动卡 + 折叠次级详情**：按 **`到期脉络变式复测 > 继续上次未完章节 > AI 路线下一节`** 只裁决 1 个主行动，打开 3 秒直接开练；待办清单、月度方形专注热力图与项目进度整齐收纳在次级折叠区。
- **单库、离线同步与自选模型**：RAG（`pg_trgm` 稀疏词法 + SQL 检索投影 + RRF + 可选重排）、概念图谱与时态记忆使用 **PostgreSQL 16 / SQLite**。支持 Dexie IndexedDB 离线同步、多场景 BYOK（OpenAI / Claude / Gemini / DeepSeek / 硅基流动 / 本地 **Ollama & LM Studio**）、**ChatGPT MCP / OAuth** 与 **Obsidian** 同步。自部署可自行管理存储，使用云端 AI 时相关内容会发给所选供应商。

<p align="center">
  <img src="docs/assets/maieutor-today.png" alt="启问社论风今日主行动驾驶舱与交接续学" width="49%" />
  <img src="docs/assets/maieutor-focus.png" alt="启问主题融合番茄钟统计环图与学习时长分布" width="49%" />
</p>

---

## 自部署（直接复制给 AI Agent）

现在大多数部署工作都可以直接交给 AI Agent（如 **Claude Code / Codex / Cursor / Windsurf / Antigravity**）自动完成。选择你的场景，**复制对应提示词直接发给你的 AI Agent 即可**。

### 场景一：本机 Docker 源码构建

> **首次一键部署（复制给 AI Agent）**
> ```text
> 请帮我把 https://github.com/wlohf/Maieutor.git 用 Docker 部署到本机：
> 1. 克隆仓库并进入目录，运行 python3 scripts/init_local_env.py 初始化密钥（保留已有 .env，不要将它提交到 git）。
> 2. 使用 docker compose -f docker-compose.yml -f docker-compose.local.yml up -d --build 启动服务。
> 3. 等待数据库就绪并检查 backend 容器的 /health 返回 200 以及 alembic current 在 head，最后告诉我访问地址和下一步在网页里配置 AI Key 的方式。
> ```

> **已有 GHCR 拉取权限的预构建部署升级（复制给 AI Agent）**
> ```text
> 先备份 PostgreSQL 和上传资料，保留现有 .env。更新代码后依次执行以下命令，拉取失败就停止，最后验证 alembic current 和 /health：
> docker compose -f docker-compose.yml -f docker-compose.prebuilt.yml -f docker-compose.local.yml pull
> docker compose -f docker-compose.yml -f docker-compose.prebuilt.yml -f docker-compose.local.yml up -d --no-build
> ```

### 场景二：云服务器公网 HTTPS 部署（源码构建 + 域名反代）

> **云服务器源码构建 + 反向代理（复制给 AI Agent）**
> ```text
> 请帮我把 https://github.com/wlohf/Maieutor.git 以生产模式部署到这台 Linux 服务器，绑定域名 https://<你的域名>：
> 1. 克隆仓库，基于 .env.example 创建 .env，生成强随机 DB_PASSWORD 与 SECRET_KEY，设置 CORS_ORIGINS='["https://<你的域名>"]'、PUBLIC_BASE_URL="https://<你的域名>"、TRUST_PROXY_HEADERS=true、TRUSTED_PROXY_HOPS=2。
> 2. 用 MNEMOX_REVISION="$(git rev-parse HEAD)" docker compose -f docker-compose.yml -f docker-compose.selfhost.yml up -d --build 启动（前端仅监听 127.0.0.1:18181），先完成管理员注册。
> 3. 配置宿主机 Caddy（或 Nginx）将 https://<你的域名> 反向代理到 127.0.0.1:18181 并开启自动 HTTPS（确保关闭 SSE 缓冲以支持流式对话），完成后验证外网可访问且 /health 返回 200。
> ```

> **接入本机/内网 Ollama 或 LM Studio（复制给 AI Agent）**
> ```text
> 请帮我让当前 Docker 部署的 Maieutor 能够访问宿主机上运行的 Ollama（11434 端口）或 LM Studio（1234 端口）：检查 .env 中是否开启 ALLOW_PRIVATE_AI_ENDPOINTS=true，核对 docker-compose 的 host.docker.internal 映射，重启 backend 后在容器内测试连通性，并告诉我网页「设置 → AI 模型」里应填写的 Base URL。
> ```

> **日常源码更新并重启上线（复制给 AI Agent）**
> ```text
> 请帮我备份当前 Maieutor 的 PostgreSQL 数据库，拉取最新代码（git pull），用完整 40 位 commit hash 传入 MNEMOX_REVISION 重建并重启 backend 和 frontend 容器，最后确认 alembic current 为最新 head 且 /health 返回 200。
> ```

### 场景三：本地二次开发调试（SQLite 免 Docker）

> **启动本地前后端开发服务（复制给 AI Agent）**
> ```text
> 请帮我在本地以开发模式启动 Maieutor（无需 Docker，后端默认使用 SQLite）：
> 1. 在 backend/ 创建 Python 虚拟环境并安装 requirements.txt，使用 uvicorn app.main:app --reload --port 8000 启动后端。
> 2. 在 frontend/ 安装 npm 依赖并运行 npm run dev 启动前端开发服务。
> 3. 确认前端页面与后端 /health 均可正常访问后告诉我地址。
> ```

> **改完代码后跑全套校验（复制给 AI Agent）**
> ```text
> 请针对 Maieutor 运行完整质量检查：在 backend/ 用虚拟环境跑 pytest 回归测试；在 frontend/ 依次运行 tsc --noEmit、vitest、npm run i18n:audit、npm run css:audit 和 vite build，汇总任何报错并修复。
> ```

后端全量回归请在 Git 克隆目录或独立 worktree 中运行。记忆评测会用 `git rev-parse HEAD` 核对基线，直接在 `git archive` 解压目录运行会因缺少提交信息而失败。

### 场景四：Windows 桌面版（免环境双击安装）

前往 [GitHub Releases](https://github.com/wlohf/Maieutor/releases/latest) 下载最新的 **`Maieutor-Setup-x.y.z.exe`** 安装包，双击即可本地运行（内置 SQLite 与后端服务，无需安装 Python / Node.js / Docker）。

<details>
<summary><strong>部署参数与手工命令速查（供 AI Agent 或手动运维直接参考）</strong></summary>

| 项 | 说明 |
|---|---|
| **预构建镜像启动** | `docker compose -f docker-compose.yml -f docker-compose.prebuilt.yml -f docker-compose.local.yml up -d`（默认访问 `http://localhost`） |
| **本地源码构建启动** | `docker compose -f docker-compose.yml -f docker-compose.local.yml up -d --build` |
| **公网反代生产启动** | `MNEMOX_REVISION="$(git rev-parse HEAD)" docker compose -f docker-compose.yml -f docker-compose.selfhost.yml up -d --build`（绑定 `127.0.0.1:18181`） |
| **必填 `.env` 密钥** | `DB_PASSWORD`（强随机密码）、`SECRET_KEY`（≥32 位随机串，如 `python -c "import secrets; print(secrets.token_urlsafe(48))"`） |
| **公网反代必配** | `CORS_ORIGINS`、`PUBLIC_BASE_URL`、`TRUST_PROXY_HEADERS=true`、`TRUSTED_PROXY_HOPS=2` |
| **本地模型穿透** | `ALLOW_PRIVATE_AI_ENDPOINTS=true`，网页内填 `http://host.docker.internal:11434/v1`（Ollama） |
| **模型 Key 配置位置** | 登录网页后在 **「设置 → AI 模型」** 按场景配置（主对话 / 结算与摘要 / 视觉 OCR / 重排），**无需**在 `.env` 里写个人 API Key |
| **详细运维文档** | [部署指南](docs/deployment.md) · [备份与恢复](docs/daily-backup.md) · [安全说明](docs/security.md) |

</details>

---

## 高频避坑

> 只保留真正容易踩坑、经常导致部署或使用受阻的 5 件事：

1. **`.env` 必须改掉示例密码和密钥，且切勿写个人 API Key**：Docker 启动强校验 `DB_PASSWORD` 和 ≥32 位 `SECRET_KEY`；登录用户的模型 Key 统一在网页 **「设置 → AI 模型」** 加密保存，写在 `.env` 里的模型 Key 不会作用于登录后的用户请求。
2. **Docker 里连不上本机 Ollama / LM Studio**：容器里的 `localhost` 是容器自身，地址必须填 `http://host.docker.internal:11434/v1`（LM Studio 为 `1234`），**同时**必须在 `.env` 开启 `ALLOW_PRIVATE_AI_ENDPOINTS=true`（默认出于 SSRF 防护会拦截内网地址）。
3. **公网挂了 Nginx / Caddy 反代后登录异常或流式输出卡顿**：必须设置 `CORS_ORIGINS`、`PUBLIC_BASE_URL`、`TRUST_PROXY_HEADERS=true` 和 `TRUSTED_PROXY_HOPS=2`；反代层需关闭响应缓冲（如 Nginx `proxy_buffering off;`）以保证 SSE 流式回复实时输出。
4. **管理员权限与密码重置**：仅全新空库时首位注册用户会自动成为管理员；已有用户的实例不会自动提权，需在服务器执行 `docker compose exec backend python -m app.cli.accounts promote <用户名>`。忘记密码且未配 SMTP 时，可直接执行 `reset-link <用户名>` 或 `set-password <用户名>`。
5. **纯图片扫描版 PDF 的阅读与视觉 OCR**：现已内置**扫描版 PDF 懒视觉 OCR、阅读页即时截取与视觉降级链**（并在后台默认启用零 LLM 费用护栏，避免整本扫描书在后台误烧额度）。在 **「设置 → AI 模型」** 配置支持视觉的模型后，翻阅或精读扫描页即可按需触发识别；若暂未配置视觉模型，也可随时将当前学习页截图粘贴进对话或随手笔记继续精讲。

---

## 系统架构与技术栈

### 整体分层架构

```mermaid
flowchart TB
    subgraph Client["客户端与外部入口"]
        Web["Web 工作台<br/>React 18 · TypeScript · IndexedDB"]
        Desktop["Windows 桌面端<br/>Electron · 本地后端托管"]
        Ext["外部生态<br/>ChatGPT MCP · Obsidian"]
    end

    subgraph Gateway["API 与协议网关 · FastAPI"]
        REST["REST 与 SSE 流式引擎<br/>JWT · 限流 · 中途转向"]
        MCP["Streamable HTTP MCP<br/>OAuth 2.0 · PAT"]
    end

    subgraph Core["核心教学与静默蒸馏引擎"]
        Coach["主动学习教练 Agent<br/>渐进式工具披露 · 每日自复盘<br/>Intelligent UI · 交互题卡"]
        Distill["全链路静默蒸馏与记忆<br/>教材与文件夹认知骨架<br/>学习 DNA · SKILL.md 导出"]
        RAG["大资料与统一检索<br/>P0 跳章抢占 · 扫描懒 OCR<br/>pg_trgm + SQL 混合检索"]
        Loop["学习闭环与分层规划<br/>月周日 AI 规划 · XMind 导图<br/>FSRS · 48h 防泄题复测"]
    end

    subgraph AI["AI 模型路由与外部工具"]
        Router["多场景路由与探测<br/>主对话 · 蒸馏 · 视觉 OCR"]
        Providers["四大主流协议与本地模型<br/>OpenAI · Anthropic · Gemini · Ollama"]
        WebTools["安全外部工具<br/>多源搜索 · SSRF 安全剪藏"]
    end

    subgraph Storage["单 PostgreSQL 存储与后台任务"]
        SQL[("Canonical SQL 真相库<br/>PostgreSQL 16 或 SQLite · 110 版迁移")]
        Files[("本地媒体卷<br/>原文档 · 教材插图 · OCR 缓存")]
        Outbox["异步后台 Worker<br/>优先预处理 · 静默蒸馏 · 夜间诊断"]
    end

    Web -->|"REST / SSE"| REST
    Desktop -->|"本地回环"| Web
    Ext -->|"MCP / OAuth"| MCP

    REST --> Coach
    REST --> Distill
    REST --> RAG
    REST --> Loop
    MCP --> Coach

    Coach --> Router
    Distill --> Router
    RAG --> Router
    Loop --> Router
    Router --> Providers
    Coach --> WebTools

    Coach --> SQL
    Distill --> SQL
    RAG --> SQL
    Loop --> SQL
    RAG --> Files
    Outbox --> SQL
    Outbox --> Files
```

### 核心学习闭环与数据流

```mermaid
flowchart LR
    A["1. 资料输入与静默蒸馏<br/>P0 跳章抢占 · 扫描懒 OCR<br/>随学随蒸当前章与全书骨架"] --> B["2. 导图、路线与三层计划<br/>XMind 画布导图 · 蒸馏先修路线<br/>月周日习惯感知规划"]
    B --> C["3. 章节沉浸共学<br/>渐进式工具披露 · Intelligent UI 卡片<br/>无工具栏实时笔记 + 划词小窗"]
    C --> D["4. 课后整理与夜间诊断<br/>学习 DNA 动态提纯 · 原话溯源<br/>夜间读笔记 · 自动打标"]
    D --> E["5. 48h 脉络变式复测<br/>FSRS 调度 · 防泄题护栏<br/>全新场景变式题 · 诚实掌握态"]
    E --> F["6. 今日单一主行动<br/>次日反例追问 + 交接续学<br/>一键导出 SKILL.md"]
    F -.->|"持续迭代"| C
```

### 技术栈与目录速览

- **后端**：Python 3.12 · FastAPI · SQLAlchemy 2 (Async) · Alembic（110 版迁移）· PostgreSQL 16（`pg_trgm` + 单一 SQL 检索/蒸馏/图谱/时态记忆收敛） / SQLite · `py-fsrs` · `pypdf`
- **前端**：React 18 · TypeScript · Vite · TanStack Query · Zustand · Dexie (IndexedDB 离线同步) · CodeMirror 无工具栏实时 Markdown 编辑器 · KaTeX · Mermaid · 自研 XMind 风格交互导图画布
- **桌面与生态**：Electron (Windows) · Streamable HTTP MCP Server (OAuth 2.0 / PAT) · Obsidian Sync

```text
Maieutor/
├── backend/
│   ├── app/ai/               # 多模型 Provider 适配、场景路由、前测/反测分诊、流式摘要协议与视觉降级链
│   ├── app/agents/           # Agent Kernel、记忆提炼策略工具、复习调度与分层计划执行器
│   ├── app/mcp/              # ChatGPT MCP Server、OAuth 鉴权与学习导入协议
│   ├── app/models/           # SQLAlchemy 领域模型（PeriodPlan、ChapterPrepJob、NoteDiagnosis、SQL 概念图谱与时态记忆等）
│   ├── app/routers/          # REST / SSE 路由（chat / materials / plans / memory / review / today / anki / wrong_questions ...）
│   ├── app/services/         # 课后整理、三层章节续接、脉络变式复测、PDF 优先预处理与懒 OCR、PostgreSQL 混合 RAG、夜间诊断、FSRS
│   └── alembic/versions/     # SQLite / PostgreSQL 统一增量迁移脚本（110 版）
├── frontend/src/
│   ├── app/                  # 4 入口精简导航、Shell、常驻右侧工具栏、命令面板与离线 Query 配置
│   ├── features/             # today / coach / materials / notes / plans / memory / review / cards / wrong / roadmap / graph / focus / report / settings
│   └── sync/                 # Dexie 本地库与幂等增量同步引擎
├── desktop/                  # Windows Electron 桌面端壳、资源管理器动作与本地后端托管
├── docs/                     # 架构决策、技术基线、部署与备份运维指南
└── docker-compose*.yml       # 本地自部署、GHCR 预构建镜像与公网反向代理编排
```

---

## 文档、社区与开源协议

- **更多文档**：[文档总导航](docs/README.md) · [技术基线](docs/technical.md) · [部署指南](docs/deployment.md) · [备份与恢复](docs/daily-backup.md) · [安全说明](docs/security.md) · [贡献指南](CONTRIBUTING.md)
- **社区交流**：[LINUX DO](https://linux.do/)
- **开源协议**：[MIT License](LICENSE)

> **名字的由来**：「启」源自《论语》“不愤不启，不悱不发”；**Maieutor** 源自苏格拉底的产婆术（*maieutics*）——不直接把结论塞给你，而是用恰到好处的追问与验证，帮助你把知识真正想明白。
>
> 微信交流群：
> <img width="1272" height="2800" alt="5ffddf098edb34e0cf3985c489023b20" src="https://github.com/user-attachments/assets/ff1937bd-4d83-4a39-8466-d2a4a5b302d4" />

