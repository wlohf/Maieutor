<div align="center">

[English](README.en.md) · **中文**

<img src="frontend/public/favicon.svg" alt="启问 Maieutor 标志" width="68" />

# 启问 Maieutor

**不替你学，教你会学。** · *Learn how to learn*

**面向真实掌握的开源 AI 学习教练：自带大资料自动拆章、单章精读与测漏、表单题卡交互、无损防误判沉淀、跨窗口零失真续接、48h 知识脉络+变式复测与「今天」单主行动驾驶舱。**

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

**启问的核心思路只有一句话**：把认知科学里真正有效的机制（苏格拉底追问、费曼复述、主动回忆、FSRS 间隔重复、变式迁移）全部隐藏在交互背后——**你只需要决定「我想学什么」，拆章、排路线、出题、防误判沉淀、跨窗口接续与 48 小时后换情境复测，全部交给系统闭环完成。**

---

## 核心能力与差异化优势

| 维度 | 传统 AI 聊天 / 普通笔记工具 | 启问 Maieutor |
|---|---|---|
| **超大资料学习** | 通读整本书易超上下文、响应慢、失焦 | **PDF 目录秒级自动拆章 + 按章懒提取页码正文**，精读时仅加载当前章 + 300 字全书定位锚点 |
| **路线与导图** | 路线死板照搬目录，导图空泛不可改 | 区分 **全书静态大纲导图** 与 **AI 按前置依赖重排的动态路线**；单章细粒度导图可在线编辑并**程序化零幻觉合并全书** |
| **交互与输入成本** | 满屏方法论按钮 + 长篇大论纯打字 | 隐藏方法论术语，底层自动驱动大白话举例+反问+测漏；AI 主动下发 **交互式表单题卡**，勾选提交免手打 |
| **错题与记忆沉淀** | 边聊边写易受 AI 误判污染；压缩后漏记 | **30 分钟无损全会话结算**：直读原始消息、终态覆写防误判、支持**午后澄清自动撤回上午误判卡**，每条强制溯源原话 |
| **跨窗口续学** | 开新对话要重新交代背景，细节全丢 | 进度绑定章节而非单个窗口；新窗口自动注入 **章节交接卡 + 末尾 4~6 轮原话尾巴 + 带坐标自感知摘要** |
| **跨日复习检验** | 孤立卡片重考原题，看提示答对也算学会 | **48h 自动延迟复测**：顶部嵌入**知识脉络定位条** + **换情境变式题**；严守诚实状态，提示后答对绝不冒充独立掌握 |
| **日常打开体验** | 多页面来回翻找今天该学什么 | **「今天」单主行动驾驶舱** + **默认 4 入口极简侧边栏**，系统自动生成 1 句交接语，3 秒直接开练 |

---

### 1. 超大资料自动拆章、全书导图与 AI 动态路线

- **100MB+ 大文件秒级拆章与按需懒提取**：上传大型 PDF 时仅解析书签/TOC 秒级建章节树，学习某一章时再实时按页码提取正文并二次切分超长小节，彻底告别通读等待与失焦；自动识别纯图片扫描版 PDF。
- **多源批量导入 & 文件夹动态绑定项目**：支持拖拽上传单个文件、嵌套文件夹与 `.zip`（覆盖 **PDF / DOCX / PPTX / EPUB / Markdown / HTML / TXT / 常见代码文件**）以及安全网页剪藏；支持把整个文件夹**一次性加入**或**动态绑定**到多个项目，后续往文件夹里新增的资料会自动归入对应项目。
- **「全书静态导图」与「AI 动态路线」分离**：导入即生成全书大纲导图建立全局观，同时由 AI 按知识点前置依赖与学习目标生成推荐学习路线，跳过冗长审批墙直接开始。
- **单章精读隔离 + 零基础/测漏双入口**：进入新章节时仅加载本章原文与 300 字全书定位锚点，提供 **「从头带我学（零基础）」** 与 **「我学过，直接测漏」** 二选一入口，兼顾系统学习与查漏补缺。

<p align="center">
  <img src="docs/assets/maieutor-materials.png" alt="启问私有资料库、章节目录、全书导图与学习路线" width="96%" />
</p>

### 2. 隐式教学闭环、交互表单题卡、细粒度导图与图文笔记

- **隐藏方法论，保留好节奏**：默认折叠复杂方法论按钮，底层教学策略按「大白话与实际例子 → 追问引发思考 → 划词支线小窗澄清生僻术语 → 费曼输出验收」自然推进；高级 `/mindmap`、`/diagram` 等工具与自定义 `.md/.json` Skill 依然可在收纳菜单按需调用。
- **AI 结构化表单题卡（QuestionSetCard）**：自测或摸底时，AI 可主动下发包含单选、判断与简答的交互题卡，用户点选提交后自动整理进输入框（支持继续补充再发送），大幅降低思考时的打字摩擦。
- **细粒度章节导图在线编辑 & 全书零幻觉拼接**：章节思维导图聚焦核心细节与重难点，支持在画布中直接修改并回写到章节，学完多章后可一键程序化合并为完整的全书思维导图并导出为笔记。
- **侧边栏 Markdown 图文随手笔记**：全局随手记升级为所见即所得 Markdown 编辑器，支持直接复制粘贴/拖拽截图自动上传、对话结论与导图一键追加，默认入库笔记并自动关联当前资料与章节。

<p align="center">
  <img src="docs/assets/maieutor-coach.png" alt="启问学习教练对话、交互式思维导图与划词追问小窗" width="96%" />
</p>

### 3. 30 分钟无损全会话结算（防 AI 误判 + 溯源原话 + 跨时段撤回）

- **直接扫描无损原文，不受上下文压缩影响**：结算器维护独立水位线（`settled_until_message_id`），通过滑动重叠窗口直接读取数据库中的原始未压缩聊天记录；即便对话长达 60 轮且已触发摘要压缩，压缩区间内的核心错点依然完整提取。
- **终态覆写 + 跨时段自动撤回**：通读完整对话终态后才做裁决——前文 AI 误判、后文用户澄清且 AI 认可的点 **0 入卡**；如果午饭前空闲结算写入了某张误判卡、饭后回来澄清了误解，再次结算时系统自动撤回上午的误判卡且不再重复生成。
- **Tier-1 自述优先 + 零弹窗微确认**：用户明确自述“我弄错了/我忘了/之前一直以为”时优先提炼为「常见直觉误区 vs 正确本质」对比型 Anki 卡；单次最多沉淀 3 条，默认直接生效并在对话末尾展示轻量 **「本节沉淀条」**（也可随时点 **「本节学完了 · 生成小结」** 主动触发），每条均带 **`[溯源原话]`**（直跳高亮对应消息）与 **`[× 误判，移出]`**。
- **长期记忆防单次失误污染**：单次做题偶然失误不会直接写成永久弱项画像，由错题与跨日复测追踪真实稳定度。

### 4. 多窗口学同一章 + 三层零失真续接架构

- **进度跟着章节走，长对话随时换清爽窗口**：从章节进入学习默认回到最近活跃对话；当单对话超过 40 轮或跨天时，顶部温和提示 **「开启清爽新窗口继续学本章」**。
- **三层零失真续接**：开启新窗口后，AI 自动获得三层上下文，用户直接说「接着刚才那个例子往下讲」或追问上一窗口第 3 轮细节也无需复述：
  1. **第 1 层 · 结构化章节交接卡**（`chapter_learning_states`，永不压缩）：记录已掌握要点、当前停点、未解疑惑（含原话坐标）、待验证点与偏好的例子风格；
  2. **第 2 层 · 末尾原话热回放**：自动拉取上一窗口最后 4~6 轮未压缩原始问答；
  3. **第 3 层 · 带引用坐标的自感知摘要**：压缩摘要强制保留 `[conv#ID msg#start-end]` 坐标，追问早期细节时自动调用 `read_conversation` 回查原话，不编造记忆。

### 5. 48 小时自动化脉络 + 换情境变式复测

- **默认自动排期，真实跳过不骚扰**：练习出错、仅靠提示答对、以及对话沉淀的核心错因卡，默认自动排入 48 小时延迟复测队列；用户点击 **「跳过」** 后永久跳过，绝不偷偷重排。
- **两步迁移复测（脉络串联 → 换情境变式）**：
  - 复测卡片顶部嵌入轻量 **「知识脉络定位条」**（`前置概念 → [当前概念] → 下游/易混概念`），点击任意节点立即展开一句话关联解释；
  - **Step 1** 先用一句话说清上下游/易混概念联系；**Step 2** 做一道换了全新情境的变式题（不重考原题措辞），内置 **「我卡住了，给我一点提示」** 开关。
- **严守诚实掌握态**：移除误导性的百分比掌握度展示；看提示答对只记为 **`提示后答对`** 并保留后续 48h 独立复测，独立答对并说清原因才升级为 **`已独立掌握`**。

<p align="center">
  <img src="docs/assets/maieutor-cards.png" alt="启问 FSRS 间隔记忆卡与错因沉淀" width="49%" />
  <img src="docs/assets/maieutor-graph.png" alt="启问多领域知识星图与概念脉络" width="49%" />
</p>

### 6. 「今天」单主行动驾驶舱、极简 4 入口与隐私可控生态

- **「今天」页唯一主行动卡**：系统按 **`到期脉络变式复测 > 继续上次未完章节 > AI 路线下一节`** 只裁决出 **1 个主行动**，自动附上 1 句交接语（无需手写交接卡），打开 3 秒直接接着学；待办清单、专注热力图与项目进度收敛到次级折叠区。
- **默认 4 入口极简侧边栏**：仅保留 **`今天` / `学习` / `资料` / `复习`** 四个核心入口，将 `番茄钟`、`计划与目标`、`知识星图`、`学习报告`、`长期记忆` 收纳进底部 **「更多工具」**（所有原深链与 `Ctrl+K` 命令面板直达，设置 → 外观可随时切换「显示全部菜单」）。
- **私有混合 RAG + 离线优先 + BYOK & MCP 生态**：PostgreSQL `pg_trgm` + ChromaDB 向量 + RRF + 重排；IndexedDB 离线同步；支持 OpenAI / Claude / Gemini / DeepSeek / 硅基流动 / 本地 **Ollama & LM Studio** 分场景模型路由；支持 **ChatGPT MCP / OAuth** 与 **Obsidian** 同步；MIT 开源，所有学习数据只留在你自己的服务器与存储卷中。

<p align="center">
  <img src="docs/assets/maieutor-today.png" alt="启问今日单主行动与学习进展" width="49%" />
  <img src="docs/assets/maieutor-roadmap.png" alt="启问自适应学习路线与节点进度" width="49%" />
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
| **模型 Key 配置位置** | 登录网页后在 **「设置 → AI 模型」** 按场景配置（主对话 / 结算与摘要 / Embedding / 重排），**无需**在 `.env` 里写个人 API Key |
| **详细运维文档** | [部署指南](docs/deployment.md) · [备份与恢复](docs/daily-backup.md) · [安全说明](docs/security.md) |

</details>

---

## 高频避坑

> 只保留真正容易踩坑、经常导致部署或使用受阻的 5 件事：

1. **`.env` 必须改掉示例密码和密钥，且切勿写个人 API Key**：Docker 启动强校验 `DB_PASSWORD` 和 ≥32 位 `SECRET_KEY`；登录用户的模型 Key 统一在网页 **「设置 → AI 模型」** 加密保存，写在 `.env` 里的模型 Key 不会作用于登录后的用户请求。
2. **Docker 里连不上本机 Ollama / LM Studio**：容器里的 `localhost` 是容器自身，地址必须填 `http://host.docker.internal:11434/v1`（LM Studio 为 `1234`），**同时**必须在 `.env` 开启 `ALLOW_PRIVATE_AI_ENDPOINTS=true`（默认出于 SSRF 防护会拦截内网地址）。
3. **公网挂了 Nginx / Caddy 反代后登录异常或流式输出卡顿**：必须设置 `CORS_ORIGINS`、`PUBLIC_BASE_URL`、`TRUST_PROXY_HEADERS=true` 和 `TRUSTED_PROXY_HOPS=2`；反代层需关闭响应缓冲（如 Nginx `proxy_buffering off;`）以保证 SSE 流式回复实时输出。
4. **管理员权限与密码重置**：仅全新空库时首位注册用户会自动成为管理员；已有用户的实例不会自动提权，需在服务器执行 `docker compose exec backend python -m app.cli.accounts promote <用户名>`。忘记密码且未配 SMTP 时，可直接执行 `reset-link <用户名>` 或 `set-password <用户名>`。
5. **纯图片扫描版 PDF 无法直接提取文字**：系统会自动检测并提示；遇到扫描版教材时，直接把当前学习页截图粘贴进对话输入框或侧边栏随手笔记，配合支持视觉的模型即可正常精讲。

---

## 系统架构与技术栈

### 整体分层架构

```mermaid
flowchart TB
    subgraph Client["客户端与外部入口层"]
        Web["Web 工作台<br/>React 18 · TypeScript · Vite · 4 入口极简导航 · 常驻右侧工具栏 · IndexedDB 离线同步"]
        Desktop["Windows 桌面端<br/>Electron · 启动画面 · 自动更新 · 本地后端托管"]
        Ext["外部协同生态<br/>ChatGPT MCP / OAuth · Obsidian 定时同步"]
    end

    subgraph Gateway["API 与协议网关层 (FastAPI · Uvicorn)"]
        REST["REST API & SSE 流式引擎<br/>JWT 认证 · 速率限制 · 流式中途转向"]
        MCP["Streamable HTTP MCP Server<br/>OAuth 2.0 / PAT · 外部学习记忆桥接"]
    end

    subgraph Core["核心智能与教学引擎 (app/services & app/agents)"]
        Coach["主动学习教练 Agent<br/>teaching-v2 策略 · 无感方法路由 (自动加载设置模板) · 表单题卡 · 红线护栏"]
        Continuity["无损结算与跨窗续接引擎<br/>30 分钟静默滑窗结算 · 原文溯源/纠错撤回 · 三层章节交接 · 跨会话回溯"]
        RAG["大资料与混合 RAG 引擎<br/>大 PDF 懒拆章 · 文件夹动态绑定 · pg_trgm + 向量召回 · RRF · 重排"]
        Loop["学习闭环与复测调度引擎<br/>静态导图 / AI 动态路线 · FSRS 调度 · 48h 自动脉络+变式复测 · 今日主行动"]
    end

    subgraph AI["AI 模型与工具路由层 (app/ai)"]
        Router["多场景模型路由<br/>主对话 / 结算与摘要快模型 / 向量化 / 重排独立配置"]
        Providers["多协议 Provider 适配<br/>OpenAI · Claude · Gemini · DeepSeek · 硅基流动 · Ollama / LM Studio"]
        WebTools["安全外部工具<br/>多源联网搜索 · 缓存 · SSRF 安全网页剪藏"]
    end

    subgraph Storage["规范存储与异步投影层"]
        SQL[("Canonical SQL 数据库<br/>SQLite (本地) / PostgreSQL 16 (生产)<br/>92 版 Alembic 迁移")]
        Vector[("向量与文件存储<br/>ChromaDB · 本地加密上传卷")]
        Outbox["Projection Outbox & 后台 Worker<br/>检索投影 · 记忆巩固 · 会话结算 · 外部事件收件箱"]
        Graph[("可选图扩展后端<br/>Neo4j 路径查询 · Graphiti 时态切片")]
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
    Router --> Providers
    Coach --> WebTools

    Coach --> SQL
    Continuity --> SQL
    Loop --> SQL
    RAG --> SQL
    RAG --> Vector
    SQL --> Outbox
    Outbox --> Vector
    Outbox -.->|可选灰度| Graph
```

### 核心学习闭环与数据流

```mermaid
flowchart LR
    A["1. 资料输入与懒拆章<br/>PDF / Office / ZIP / 文件夹动态绑定 / 网页剪藏"] --> B["2. 全局导图与动态路线<br/>静态书目导图 · AI 学习顺序规划 · 混合 RAG"]
    B --> C["3. 章节沉浸共学<br/>主对话无感激活费曼 / 苏格拉底 / 出题模板<br/>侧边目录精读 + 表单题卡 + 划词小窗"]
    C --> D["4. 无损结算与跨窗续接<br/>30 分钟静默滑窗结算 · 纠错撤回<br/>三层结构化交接 · 带引用溯源"]
    D --> E["5. 48h 脉络+变式复测<br/>FSRS 调度 · 知识脉络回溯<br/>全新场景变式题 · 诚实掌握态"]
    E --> F["6. 今日单一主行动<br/>聚焦最重要的一步 · 驱动下一次有效闭环"]
    F -.->|持续迭代| C
```

### 技术栈与目录速览

- **后端**：Python 3.12 · FastAPI · SQLAlchemy 2 (Async) · Alembic · PostgreSQL 16 (`pg_trgm`) / SQLite · ChromaDB · `py-fsrs` · `pypdf`
- **前端**：React 18 · TypeScript · Vite · TanStack Query · Zustand · Dexie (IndexedDB 离线同步) · CodeMirror / Markdown Live Editor · KaTeX · Mermaid
- **桌面与生态**：Electron (Windows) · Streamable HTTP MCP Server (OAuth 2.0 / PAT) · Obsidian Sync

```text
Maieutor/
├── backend/
│   ├── app/ai/               # 多模型 Provider 适配、场景路由、Token 预算与协议编解码
│   ├── app/agents/           # Agent Kernel、复习调度与计划执行器
│   ├── app/mcp/              # ChatGPT MCP Server、OAuth 鉴权与学习导入协议
│   ├── app/models/           # SQLAlchemy 领域模型（含 ChapterLearningState、AnkiCard/WrongQuestion 溯源字段等）
│   ├── app/routers/          # REST / SSE 路由（chat / materials / review / today / anki / wrong_questions / conversations ...）
│   ├── app/services/         # 无损全会话结算、三层章节续接、脉络变式复测、大 PDF 拆章、混合 RAG、FSRS、Outbox Worker
│   └── alembic/versions/     # SQLite / PostgreSQL 统一增量迁移脚本
├── frontend/src/
│   ├── app/                  # 4 入口精简导航、Shell、命令面板与离线 Query 配置
│   ├── features/             # today / coach / materials / review / cards / wrong / roadmap / notes / graph / report / settings
│   └── sync/                 # Dexie 本地库与幂等增量同步引擎
├── desktop/                  # Windows Electron 桌面端壳与本地后端托管
├── docs/                     # 架构决策、技术基线、部署与备份运维指南
└── docker-compose*.yml       # 本地自部署、GHCR 预构建镜像与公网反向代理编排
```

---

## 文档、社区与开源协议

- **更多文档**：[文档总导航](docs/README.md) · [技术基线](docs/technical.md) · [部署指南](docs/deployment.md) · [备份与恢复](docs/daily-backup.md) · [安全说明](docs/security.md) · [贡献指南](CONTRIBUTING.md)
- **社区交流**：[LINUX DO](https://linux.do/)
- **开源协议**：[MIT License](LICENSE)

> **名字的由来**：「启」源自《论语》“不愤不启，不悱不发”；**Maieutor** 源自苏格拉底的产婆术（*maieutics*）——不直接把结论塞给你，而是用恰到好处的追问与验证，帮助你把知识真正想明白。
