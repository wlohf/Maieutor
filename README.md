<div align="center">

[English](README.en.md) · **中文**

<img src="frontend/public/favicon.svg" alt="启问 Maieutor 标志" width="68" />

# 启问 Maieutor

**不替你学，教你会学。** · *Learn how to learn*

**面向真实掌握的开源 AI 学习教练：内置大 PDF 章节优先队列与懒视觉 OCR、统一资料/笔记文件树与无工具栏实时 Markdown 编辑、XMind 风格画布导图、月/周/日习惯感知三层计划、无损防误判沉淀、夜间笔记反例诊断、跨窗口零失真续接、48h 知识脉络+变式复测与 PostgreSQL 单一存储收敛架构。**

[![License: MIT](https://img.shields.io/badge/License-MIT-2f6f4e.svg)](LICENSE)
[![Docker](https://img.shields.io/badge/Docker-GHCR%20Prebuilt-2496ed.svg)](#5-分钟部署直接复制给-ai-agent)
[![Backend](https://img.shields.io/badge/Backend-FastAPI%20%2B%20SQLAlchemy%202-009688.svg)](#技术栈与目录速览)
[![Frontend](https://img.shields.io/badge/Frontend-React%2018%20%2B%20TypeScript-3178c6.svg)](#技术栈与目录速览)

[在线体验](https://maieutor.com) · [Windows 桌面版](https://github.com/wlohf/Maieutor/releases/latest) · [为什么做启问](#为什么做启问) · [核心能力](#核心能力与差异化优势) · [Agent 一键部署](#5-分钟部署直接复制给-ai-agent) · [高频避坑](#高频避坑)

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

| 维度 | 传统 AI 聊天 / 普通笔记工具 | 启问 Maieutor |
|---|---|---|
| **超大与扫描 PDF** | 通读整本书易超上下文、扫描版无法读 | **P0/P1/P2 章节优先异步预处理 + 跳章抢占 + 按章增量检索**；扫描版内置**懒视觉 OCR、阅读页即时截取与视觉降级链** |
| **资料与笔记管理** | 原文与个人笔记混杂，编辑割裂 | **统一资料库与笔记文件树**（权威原文与个人笔记隔离）+ **Obsidian 风格无工具栏实时 Markdown 编辑器**（手打 `- [ ] ` 勾选、原位 Mermaid/导图、静默自动保存） |
| **路线与导图** | 导图静态空泛不可改 | **XMind 风格零弹窗画布思维导图编辑**（原位增删改撤销、多行节点、`present_mindmap` 主动呈现）、**文件夹级导图** + 全书零幻觉合并 |
| **学习计划与节律** | 手工填表脱离真实习惯 | **月 / 周 / 日三层计划 + 习惯感知 AI 分层规划器**：结合上游月/周重点、番茄钟节律、完成率与到期复习生成计划 |
| **错题与记忆沉淀** | 边聊边写易受误判污染；人工分类繁琐 | **30 分钟无损全会话结算**（终态覆写/跨时段撤回/原话溯源）+ **AI 静默自动分类打标** + **夜间笔记诊断次日反例追问** |
| **长期记忆与续学** | 开新窗丢上下文；记忆库越积越乱 | **三层零失真跨窗口续接** + **主动元认知雷达 / 可逆记忆压缩 / 跨学科迁移 / 每日决策上限与单层 AI 旁观者洞察** |
| **跨日复习与部署** | 孤立背题；依赖多套外置向量/图库 | **48h 知识脉络 + 换情境变式复测**；**PostgreSQL / SQL 单一存储收敛架构**，零外置向量/图数据库，自部署更轻更稳 |

---

### 1. 统一资料库与笔记文件树、大 PDF 优先预处理与扫描版懒 OCR

- **权威资料与个人笔记统一树 & 严格隔离**：在同一文件树下分栏管理「学习资料」与「我的笔记」，既能把整夹资料一次性或动态绑定到多个项目，又确保个人笔记绝不污染权威原文检索；桌面端支持系统资源管理器直开文件与一键复制路径。
- **Obsidian 风格无工具栏实时 Markdown 编辑器**：去掉冗余工具栏，提供原位所见即所得写作体验——手打 `- [ ] ` 自动转为可点击任务勾选框，原位渲染 Mermaid 图表与交互式思维导图，支持图片粘贴拖拽上传、静默后台自动保存与秒开切换。
- **长 PDF 章节优先异步预处理队列（P0/P1/P2）**：上传大型 PDF 秒建目录树后，后台按章节优先队列增量切分检索分片与提取插图；学习者跳转任意章节时触发 **P0 跳章抢占**，无需等待整本书解析即可边读边搜；同步内置后台零 LLM 费用护栏。
- **扫描版 PDF 懒视觉 OCR 与视觉降级链**：自动识别无文本层扫描版 PDF，按阅读页懒触发视觉 OCR 与阅读页即时截图精讲；未配视觉模型或失败时平滑降级，零静默卡死。
- **多源导入与文件夹级导图**：覆盖 **PDF / DOCX / PPTX / EPUB / Markdown / HTML / TXT / 代码文件**、嵌套文件夹、`.zip` 压缩包与 SSRF 安全网页剪藏，并支持生成「全书静态导图」「文件夹级聚合导图」与「AI 动态学习路线」。

<p align="center">
  <img src="docs/assets/maieutor-materials.png" alt="启问统一资料库与笔记文件树、目录精读与知识点掌握进展" width="96%" />
</p>

### 2. 隐式教学教练、XMind 风格画布导图与可调宽沉浸工作台

- **隐藏方法论，保留好节奏**：默认自动激活你在设置中配置的提示词模板，按「大白话与实例 → 苏格拉底追问 → 划词临时追问小窗 → 费曼输出验收」推进；内置 `/mindmap`、`/diagram` 等 Skill 与自定义 `.md/.json` Skill 随时按需调用。
- **XMind 风格零弹窗画布思维导图编辑**：教练可通过 `present_mindmap` 主动呈现带跨分支关联线的交互导图；在对话、章节、笔记等全部导图视图中均支持**原位双击编辑、增删节点、撤销/重做、`Shift+Enter` 自动增高多行节点**与全书零幻觉拼接。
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

### 4. 无损全会话结算、AI 静默分类打标与夜间笔记诊断

- **30 分钟无损全会话结算（防误判 + 原话溯源 + 跨时段撤回）**：独立水位线（`settled_until_message_id`）直接扫描原始未压缩消息，终态覆写确保前文误判 **0 入卡**；午后澄清自动撤回上午误判卡；每条沉淀附 **`[溯源原话]`** 与 **`[× 误判，移出]`**。
- **AI 静默自动分类打标**：新沉淀与导入的 Anki 记忆卡、错题由后台静默完成学科/主题归类与标签补全，告别手工整理错题本的繁琐负担。
- **夜间笔记后台诊断 + 次日反例追问**：夜间在后台静默诊断你当天写下的学习笔记，识别潜在概念盲区或逻辑跳跃，次日在「今天」页柔和注入 1 个**苏格拉底反例追问**，把写笔记从「记完就忘」变成真正的主动检验。

<p align="center">
  <img src="docs/assets/maieutor-cards.png" alt="启问 FSRS 间隔记忆卡、自动分类标签与错因沉淀" width="49%" />
  <img src="docs/assets/maieutor-graph.png" alt="启问多领域知识星图与跨学科概念脉络" width="49%" />
</p>

### 5. 多窗口三层零失真续接、长期记忆治理与教练自主调优

- **多窗口学同一章 + 三层零失真续接**：进度绑定章节而非单个聊天窗；超过 40 轮或跨天时可一键开启清爽新窗，自动注入 **① 永不压缩的结构化章节交接卡 + ② 末尾 4~6 轮原话热回放 + ③ 带 `[conv#ID msg#range]` 坐标的自感知摘要与 `read_conversation` 回查**。
- **长期记忆治理与主动元认知**：内置**主动元认知雷达、可逆记忆压缩、跨学科结构迁移**；通过**每日需决策条目上限**与**单层 AI 旁观者洞察面板**避免记忆审核疲劳；提供 **5-Tab 统一多选批量删除与可折叠分类分组**；支持 Agent 内部自适应调优记忆提炼策略。

### 6. 48h 脉络变式复测、「今天」单主行动驾驶舱与单库轻量化生态

- **48 小时自动化脉络 + 换情境变式复测**：到期复测顶部嵌入 **`前置概念 → [当前概念] → 下游/易混概念`** 脉络定位条，先串联关系再做换情境变式题；看提示答对记为 **`提示后答对`** 保留独立复测，绝不拿虚假百分比糊弄自己。
- **「今天」页唯一主行动卡 + 折叠次级详情**：按 **`到期脉络变式复测 > 继续上次未完章节 > AI 路线下一节`** 只裁决 1 个主行动，打开 3 秒直接开练；待办清单、月度方形专注热力图与项目进度整齐收纳在次级折叠区。
- **PostgreSQL 单一存储收敛 + 离线优先 + BYOK & MCP 生态**：RAG（`pg_trgm` 稀疏词法 + SQL 检索投影 + RRF + 可选重排）、概念图谱与时态记忆全面收敛至 **PostgreSQL 16 / SQLite** 单库，自部署内存占用大幅降低；支持 Dexie IndexedDB 离线同步、多场景 BYOK 路由（OpenAI / Claude / Gemini / DeepSeek / 硅基流动 / 本地 **Ollama & LM Studio**）、**ChatGPT MCP / OAuth** 与 **Obsidian** 同步；MIT 开源，数据完全私有。

<p align="center">
  <img src="docs/assets/maieutor-today.png" alt="启问今日单主行动驾驶舱、任务同步与专注热力图" width="49%" />
  <img src="docs/assets/maieutor-roadmap.png" alt="启问自适应学习路线与节点掌握进度" width="49%" />
</p>

---

## 5 分钟部署（直接复制给 AI Agent）

现在大多数部署工作都可以直接交给 AI Agent（如 **Claude Code / Codex / Cursor / Windsurf / Antigravity**）自动完成。选择你的场景，**复制对应提示词直接发给你的 AI Agent 即可**。

### 场景一：本机快速自部署（Docker 预构建镜像，免编译，推荐）

> **首次一键部署（复制给 AI Agent）**
> ```text
> 请帮我把 https://github.com/wlohf/Maieutor.git 用 Docker 预构建镜像部署到本机：
> 1. 克隆仓库并进入目录，基于 .env.example 生成 .env（自动生成高强度随机 DB_PASSWORD 和至少 48 位的 SECRET_KEY，不要把 .env 提交到 git）。
> 2. 使用 docker compose -f docker-compose.yml -f docker-compose.prebuilt.yml -f docker-compose.local.yml up -d 启动服务。
> 3. 等待数据库就绪并检查 backend 容器的 /health 返回 200 以及 alembic current 在 head，最后告诉我访问地址和下一步在网页里配置 AI Key 的方式。
> ```

> **拉取最新版无损升级（复制给 AI Agent）**
> ```text
> 请帮我把当前目录的 Maieutor Docker 预构建部署升级到最新版：先备份当前 PostgreSQL 数据库到 backups/ 目录，再执行 git pull 和 docker compose -f docker-compose.yml -f docker-compose.prebuilt.yml -f docker-compose.local.yml pull && up -d，最后验证 alembic current 和 /health 正常。
> ```

### 场景二：云服务器公网 HTTPS 部署（源码构建 + 域名反代）

> **云服务器源码构建 + 反向代理（复制给 AI Agent）**
> ```text
> 请帮我把 https://github.com/wlohf/Maieutor.git 以生产模式部署到这台 Linux 服务器，绑定域名 https://<你的域名>：
> 1. 克隆仓库，基于 .env.example 创建 .env，生成强随机 DB_PASSWORD 与 SECRET_KEY，设置 CORS_ORIGINS='["https://<你的域名>"]'、PUBLIC_BASE_URL="https://<你的域名>"、TRUST_PROXY_HEADERS=true、TRUSTED_PROXY_HOPS=2。
> 2. 用 REV=$(git rev-parse HEAD) && MNEMOX_REVISION="$REV" docker compose -f docker-compose.yml -f docker-compose.public.yml up -d --build 启动（前端仅监听 127.0.0.1:18181，不直接暴露端口）。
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
| **公网反代生产启动** | `REV=$(git rev-parse HEAD) && MNEMOX_REVISION="$REV" docker compose -f docker-compose.yml -f docker-compose.public.yml up -d --build`（绑定 `127.0.0.1:18181`） |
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
    subgraph Client["客户端与外部入口层"]
        Web["Web 工作台<br/>React 18 · TypeScript · Vite · 4 入口极简导航 · 常驻右侧工具栏 · IndexedDB 离线同步"]
        Desktop["Windows 桌面端<br/>Electron · 启动画面 · 自动更新 · 资源管理器直开 · 本地后端托管"]
        Ext["外部协同生态<br/>ChatGPT MCP / OAuth · Obsidian 定时同步"]
    end

    subgraph Gateway["API 与协议网关层 (FastAPI · Uvicorn · 纯 ASGI 中间件)"]
        REST["REST API & SSE 流式引擎<br/>JWT 认证 · 速率限制 · 流式中途转向 · 三段流式摘要超时"]
        MCP["Streamable HTTP MCP Server<br/>OAuth 2.0 / PAT · 外部学习记忆桥接"]
    end

    subgraph Core["核心智能与教学引擎 (app/services & app/agents)"]
        Coach["主动学习教练 Agent<br/>teaching-v2 策略 · 自动加载设置模板 · 表单题卡 · present_mindmap · 视觉降级链"]
        Continuity["无损结算与记忆治理引擎<br/>30 分钟静默结算 · 夜间笔记诊断 · 三层章节续接 · 元认知雷达 · 可逆记忆压缩"]
        RAG["大资料队列与统一检索引擎<br/>P0/P1/P2 章节预处理 · 扫描版懒视觉 OCR · 统一资料/笔记树 · pg_trgm + SQL 投影 + RRF"]
        Loop["学习闭环与分层规划引擎<br/>月/周/日习惯感知 AI 规划器 · 文件夹/全书导图 · FSRS · 48h 脉络变式复测 · 今日主行动"]
    end

    subgraph AI["AI 模型与工具路由层 (app/ai)"]
        Router["多场景模型路由与探测<br/>主对话 / 摘要结算 / 视觉 OCR / 重排 · 30 分钟缓存前测 + 失败反测分诊"]
        Providers["多协议 Provider 适配<br/>OpenAI · Claude · Gemini · DeepSeek · 硅基流动 · Ollama / LM Studio（支持自定义名称）"]
        WebTools["安全外部工具<br/>多源联网搜索 · 缓存 · SSRF 安全网页剪藏"]
    end

    subgraph Storage["PostgreSQL / SQL 单一规范存储与异步投影层"]
        SQL[("Canonical SQL 单一真相库<br/>SQLite (本地/桌面) / PostgreSQL 16 + pg_trgm (生产)<br/>102 版 Alembic 迁移 · 承载 RAG 投影 / 概念图谱 / 时态记忆")]
        Files[("本地上传与媒体存储卷<br/>原文档 · 按页插图 · 笔记截图 · OCR 缓存")]
        Outbox["Projection Outbox & 后台 Worker<br/>章节优先队列 · 检索投影 · 夜间笔记诊断 · 会话结算 · 自动分类打标 · 记忆巩固"]
    end

    Web -->|REST / SSE| REST
    Desktop -->|本地回环| Web
    Ext -->|MCP / OAuth| MCP

    REST --> Coach
    REST --> Continuity
    REST --> RAG
    REST --> Loop
    MCP --> Coach
    MCP --> Loop

    Coach --> Router
    Continuity --> Router
    RAG --> Router
    Loop --> Router
    Router --> Providers
    Coach --> WebTools

    Coach --> SQL
    Continuity --> SQL
    Loop --> SQL
    RAG --> SQL
    RAG --> Files
    SQL --> Outbox
    Outbox --> SQL
    Outbox --> Files
```

### 核心学习闭环与数据流

```mermaid
flowchart LR
    A["1. 资料输入与优先预处理<br/>统一资料/笔记树 · P0 跳章抢占 · 扫描版懒 OCR"] --> B["2. 导图、路线与三层计划<br/>XMind 画布导图 · AI 动态路线 · 月/周/日习惯感知规划"]
    B --> C["3. 章节沉浸共学<br/>无感激活教学模板 · 交互表单题卡<br/>无工具栏实时笔记 + 划词小窗"]
    C --> D["4. 无损结算与夜间诊断<br/>30 分钟滑窗结算 · 自动分类打标<br/>夜间笔记诊断 · 三层跨窗续接"]
    D --> E["5. 48h 脉络+变式复测<br/>FSRS 调度 · 知识脉络回溯<br/>全新场景变式题 · 诚实掌握态"]
    E --> F["6. 今日单一主行动<br/>次日反例追问 + 唯一最重要一步<br/>驱动持续掌握闭环"]
    F -.->|持续迭代| C
```

### 技术栈与目录速览

- **后端**：Python 3.12 · FastAPI · SQLAlchemy 2 (Async) · Alembic（102 版迁移）· PostgreSQL 16（`pg_trgm` + 单一 SQL 检索/图谱/时态记忆收敛） / SQLite · `py-fsrs` · `pypdf`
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
│   ├── app/services/         # 无损全会话结算、三层章节续接、脉络变式复测、PDF 优先预处理与懒 OCR、PostgreSQL 混合 RAG、夜间诊断、FSRS
│   └── alembic/versions/     # SQLite / PostgreSQL 统一增量迁移脚本（102 版）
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
