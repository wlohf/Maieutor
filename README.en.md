<div align="center">

**English** · [中文](README.md)

<img src="frontend/public/favicon.svg" alt="Maieutor Logo" width="68" />

# Maieutor

**Don't let AI learn for you — learn how to learn.**

**An open-source, self-hostable AI learning coach for real mastery: silent knowledge & Learner DNA distillation (with one-click `SKILL.md` export), on-demand Intelligent UI interactive cards for any subject, silent lesson prep, nightly note diagnosis, cross-day continuation, and 48h spoiler-free transfer checks.**

[![License: MIT](https://img.shields.io/badge/License-MIT-2f6f4e.svg)](LICENSE)
[![Docker](https://img.shields.io/badge/Docker-Compose-2496ed.svg)](#deployment-copy-to-your-ai-agent)
[![Backend](https://img.shields.io/badge/Backend-FastAPI%20%2B%20SQLAlchemy%202-009688.svg)](#tech-stack--repository-map)
[![Frontend](https://img.shields.io/badge/Frontend-React%2018%20%2B%20TypeScript-3178c6.svg)](#tech-stack--repository-map)

[Live Demo](https://maieutor.com) · [Windows v2.5.2](https://github.com/wlohf/Maieutor/releases/tag/v2.5.2) · [Why Maieutor](#why-maieutor) · [Core Capabilities](#core-capabilities--differentiators) · [Agent Deployment](#deployment-copy-to-your-ai-agent) · [Common Pitfalls](#common-pitfalls)

Try a sample exercise after signup without a key. Chat requires your own model. Preparation and follow-up may use your model credits. The web app updates separately from Windows releases.

<br />

<img src="docs/assets/maieutor-landing.png" alt="Maieutor Landing & Core Learning Loop" width="96%" />

</div>

---

## Why Maieutor?

Real learning takes effort, yet most study apps and generic AI chats fail in four predictable ways:

1. **The Fluency Illusion**: Getting direct answers from a chatbot or passively highlighting feels productive, but falls apart the next day or on an unfamiliar problem.
2. **Tool Overhead Kills Momentum**: Requiring learners to split textbooks, pick methodology buttons, curate error logs, and manage review schedules turns the study tool itself into work.
3. **Lost Focus, Lossy Compression & AI Misjudgments**: Feeding a 400-page PDF into a chat window loses focus; compressing a 50-turn thread erases key examples; and mid-chat AI misunderstandings pollute review decks and long-term memory with false mistakes.
4. **Isolated Flashcards Don't Transfer**: Drilling disconnected prompts teaches verbatim recall rather than understanding how concepts connect and applying them in new scenarios.

**Maieutor's philosophy**: You decide what to learn. Maieutor helps organize the chapters, plan the next lesson, practice recall, review original answers and try a variation later.

---

## Core Capabilities & Differentiators

### Latest Highlights (Silent Distillation Engine & Intelligent UI)

- **Full-Loop Silent Knowledge & Learner DNA Distillation (`SKILL.md` Export):** Import a textbook, standalone doc, or entire folder to distill your current chapter first while the full book and cross-doc folder synthesize silently in the background (with dual book/chapter progress bars and an inline cognitive skeleton drawer). Simultaneously distills your conversations, mistakes, and bottlenecks into a transparent, editable, revertible **Learner DNA** profile — and exports any chapter, book, or folder skeleton as portable **`SKILL.md`** for Claude, ChatGPT, Cursor, or Obsidian. Dynamically wired into 7 core modules (verified blind live-model A/B score jumped from **6.4 → 9.3, +2.9**).
- **Universal Interactive Learning Cards (Intelligent UI):** Moves far beyond fixed single-subject demos — from profit-margin simulators and calculus secants to algorithms, the coach generates interactive sandbox cards on demand with live sliders, real-time calculations, and charts, plus one-click **"Quote this step"** follow-ups carrying exact parameter snapshots.
- **Unshackled NLU + Progressive Tool/Skill Disclosure & Daily Self-Review:** Removes brittle regex hard-blocks so natural interruptions, negations, topic changes, and terse expert answers work naturally. Tools and study skills load progressively (≤ 10 on turn 1, with on-demand `read_distilled_knowledge`), while the coach runs a zero-token daily self-review so your most useful capabilities surface first — paired with flexible chunked pacing instead of rigid length caps.
- **Silent Lesson Prep, Nightly Note Diagnosis & Recall Feedback:** Prepares chapter briefs from distilled skeletons and prior stopping points; uses your main model overnight by default to surface one gentle next-day counterexample probe without editing your notes; pairs textbook exercise extraction with 48h spoiler-free independent transfer retests.
- **4 Major AI Protocols & Production Concurrency Hardening:** Streamlined provider configuration across OpenAI Chat Completions, OpenAI Responses, Anthropic Messages, and Gemini (plus local Ollama / LM Studio), with zero-lock background model calls, unified backoff, and reconnect replay.

[v2.5.2 Release Notes (Chinese)](release-notes-v2.5.2.md) · [v2.5.1 Release Notes (Chinese)](release-notes-v2.5.1.md) · [v2.5.0 Release Notes (Chinese)](release-notes-v2.5.0.md) · [2-Week Promotion & Upgrade Summary (Chinese)](docs/updates/2026/2026-12-20-promotion-14day-summary.md)


| Dimension | Generic AI Chat / Note Apps | Maieutor |
|---|---|---|
| **Silent Distillation & Learner DNA** | Re-guesses who you are every chat; raw chunk dumps locked in-app | **Distills current chapter first + silent full-book/doc/folder cognitive skeletons** + **editable/revertible Learner DNA** + **one-click `SKILL.md` export** wired across 7 modules |
| **Interactive Understanding** | Walls of text or a handful of hardcoded widgets | **Universal Intelligent UI Cards**: on-demand sandbox cards with live parameters & charts for any domain, plus parameter-quoted follow-up |
| **Large & Scanned PDFs** | Whole-book prompts overflow context; scanned PDFs break | **P0/P1/P2 priority chapter queue + jump preemption + incremental chapter search**; built-in **scanned PDF lazy visual OCR, instant page capture & vision fallback chain** |
| **Materials & Notes** | Reference sources mixed with personal notes; clunky toolbars | **Unified Materials & Notes file tree** (strict ground-truth vs learner-note isolation) + **Obsidian-style toolbar-free live Markdown editor** (live `- [ ] ` checkboxes, inline Mermaid/mindmaps, drag-and-drop charts into notes, silent autosave) |
| **Mindmaps & Roadmaps** | Static, uneditable outline dumps | **XMind-style canvas editor** (in-place add/edit/delete/undo, multiline nodes, inline textbook images, coach `present_mindmap`), **folder-level mindmaps** and distillation-ordered AI roadmaps |
| **Study Plans & Habits** | Manual checklists disconnected from real pace | **3-tier Month/Week/Day plans + habit-aware AI hierarchical planner** + **theme-matched Pomodoro donut analytics** with cross-midnight & weekday/weekend rhythm learning |
| **Mistakes & Memory** | Misjudgments and manual tagging | **Transcript-based lesson review** (source-turn audit & undo) + **distillation-aware silent auto-tagging** + **default-on nightly note diagnosis with next-day Socratic probes** |
| **Long-Term Governance** | New chats lose context; brittle rule blocks | **3-layer cross-window handoff** + **progressive tool/skill disclosure & zero-token daily self-review** + **proactive metacognitive radar & lock-free reversible compaction** |
| **Verification & Ops** | Isolated verbatim flashcards; heavy multi-DB infra | **48h concept-lineage + spoiler-free variant retests**; **converged PostgreSQL / SQL single-database architecture (110 migrations)**, zero external vector/graph DBs, 4 major protocols + Ollama |

---

### 0. Full-Loop Silent Distillation Engine: Cognitive Skeletons & Learner DNA

- **Distill-as-You-Read + Silent Full-Book Synthesis (Dual Progress Bars & Skeleton Drawer):** Open any chapter to distill its fine-grained mental models, misconception boundaries, and counterexamples first, while the background Map-Reduce queue merges remaining chapters into a book-wide prerequisite graph. Also supports **chapterless single documents**, **folder-wide cross-doc distillation**, and **exam playbook extraction**.
- **Transparent, Editable Learner DNA:** Silently distills your entry-point preferences, flexible chunked pacing, recurring blind spots, and good/bad calibration shots from real study history — inspect, hand-edit, refresh, or revert to the AI version anytime on the Memory page.
- **On-Demand Lookup + Portable `SKILL.md` Export:** The coach sees only a one-line progressive index hint and calls `read_distilled_knowledge` when needed — never bloating the system prompt. Export any chapter, book, or folder cognitive skeleton as standard **`SKILL.md`** for Claude, ChatGPT, Cursor, or Obsidian.

<p align="center">
  <img src="docs/assets/maieutor-materials.png" alt="Materials Workspace: 6/6 Chapter Distillation Complete & Expanded 7-Model Cognitive Skeleton Drawer" width="49%" />
  <img src="docs/assets/maieutor-memory.png" alt="Memory & Insights: Transparent, Editable Learner DNA v1 Profile" width="49%" />
</p>

<p align="center">
  <img src="docs/assets/maieutor-distillation.png" alt="Full-Loop Silent Distillation Showcase: Cognitive Skeleton, Learner DNA & SKILL.md Export" width="49%" />
  <img src="docs/assets/maieutor-intelligent-ui.png" alt="Universal Interactive Learning Cards (Intelligent UI): Live Business Profit Simulator Example" width="49%" />
</p>

---

### 1. Unified Materials & Notes Tree, Priority PDF Prep & Scanned Lazy OCR

- **Unified Library & Ground-Truth Isolation**: Manage authoritative study materials and personal Markdown notes side by side in one persistent file tree while strictly isolating personal notes from reference retrieval. Bind folders to projects once or dynamically; on Windows Desktop, open files directly in Explorer or copy paths in one click.
- **Obsidian-Style Toolbar-Free Live Markdown Editor**: Distraction-free live preview where typing `- [ ] ` instantly renders interactive task checkboxes, Mermaid diagrams and interactive mindmaps render in place, screenshots paste/drop seamlessly, and edits autosave silently in the background with instant note switching.
- **Priority Chapter Preparation Queue (P0/P1/P2)**: Large PDFs build their TOC tree in seconds and prepare retrieval chunks & page figures incrementally in the background. Jumping to any chapter immediately preempts at **P0 priority** so you can study and search without waiting for the entire book — protected by background zero-LLM-cost guardrails.
- **Scanned PDF Lazy Visual OCR & Vision Fallback Chain**: Automatically detects image-only scanned PDFs and supports on-demand lazy visual OCR plus instant reading-pane page capture, gracefully falling back when no vision model is configured.
- **Multi-Format Batch Import & Folder-Level Mindmaps**: Drag-and-drop files, nested folders, or `.zip` archives (**PDF, DOCX, PPTX, EPUB, Markdown, HTML, TXT, source code**) plus SSRF-safe web clipping, generating static book maps, folder-level aggregated mindmaps, and AI dependency roadmaps.

<p align="center">
  <img src="docs/assets/maieutor-materials.png" alt="Unified Materials & Notes Tree, Outline Reader & Mastery Progress" width="96%" />
</p>

### 2. Implicit Coaching Loop, XMind-Style Canvas Mindmaps & Resizable Workspace

- **Pedagogy Built In, Not Bolted On**: Automatically activates your configured prompt templates and moves naturally from plain-language analogies and Socratic probing to side-thread concept clarifications and Feynman checks. Power skills (`/mindmap`, `/diagram`, custom `.md/.json` skills) stay neatly tucked in the skill picker.
- **Graphical Mindmap Editor**: Coaches can render structured mindmaps with cross-branch relations via `present_mindmap`. Edit nodes in place, undo or redo changes, enter multiple lines with `Shift+Enter`, and combine chapter maps into a book outline.
- **Interactive Form Cards (`QuestionSetCard`) & Resizable Chat Column**: The AI coach emits structured single-choice, true/false, and short-answer cards straight into the composer; drag to resize both the chat column and the side-by-side reader pane.
- **Streaming Conversation Digests & Provider UX**: 3-stage streaming digest timeouts with 30-minute cached preflight probes + post-failure triage and full thinking-model compatibility; rename custom AI provider display names anytime after creation.

<p align="center">
  <img src="docs/assets/maieutor-coach.png" alt="Coach Socratic Dialogue, Editable XMind-Style Mindmap & Side-Thread Clarification" width="96%" />
</p>

### 3. 3-Tier Month / Week / Day Plans & Habit-Aware AI Hierarchical Planner

- **Cohesive 3-Tier Planning Workspace**: Switch smoothly across **Month / Week / Day** plans with an Apple-grade calendar & collapsible week strip. Daily plans automatically surface upstream weekly focus and monthly goals while staying in live two-way sync with goal tasks and the Today checklist.
- **Habit-Aware AI Hierarchical Planner**: Instead of generating generic checklists, the planner reads your **upstream month/week priorities, Pomodoro focus rhythm, recent completion rate, and due FSRS review load** to draft realistic, actionable plans.

<p align="center">
  <img src="docs/assets/maieutor-plans.png" alt="3-Tier Month/Week/Day Study Plans & Habit-Aware AI Planner" width="96%" />
</p>

### 4. Lesson Review, Silent Auto-Tagging & Nightly Note Diagnosis

- **Post-lesson review**: The coach checks original messages and later clarifications before suggesting review cards. Check the **`[Source turn]`** or use **`[× Misjudged, remove]`** to correct an entry.
- **Silent AI Auto-Classification & Tagging**: Newly created or imported Anki flashcards and wrong questions are automatically categorized and tagged in the background with zero manual deck housekeeping.
- **Nightly Background Note Diagnosis + Next-Day Socratic Probes**: Analyzes your daily notes overnight to spot hidden misconceptions or reasoning leaps, surfacing a single gentle **Socratic counterexample probe** on the Today page the next morning.

<p align="center">
  <img src="docs/assets/maieutor-cards.png" alt="FSRS Spaced-Repetition Cards, Auto-Tagging & Mistake Distillation" width="49%" />
  <img src="docs/assets/maieutor-graph.png" alt="Knowledge Nebula Concept Graph & Cross-Domain Connections" width="49%" />
</p>

### 5. 3-Layer Cross-Window Continuation & Long-Term Memory Governance

- **Multi-Window Same-Chapter Learning**: Progress attaches to chapters rather than one endless chat. Open a fresh continuation window anytime and automatically carry over **① an uncompressed Structured Chapter Handoff Card + ② Verbatim Tail Hot Replay (last 4–6 turns) + ③ Citation-Anchored Summary (`[conv#ID msg#range]`) backed by `read_conversation`**.
- **Memory Governance & Adaptive Coaching**: Features **proactive metacognitive radar, reversible memory compaction, and cross-domain transfer**; caps daily decision-queue items and streamlines reviews into a **single-layer AI observer insight panel**; unifies **5-tab batch multi-select delete & collapsible category groups**; and equips the agent with internal adaptive distillation-policy tools.

### 6. 48h Concept-Lineage Retests, Today Cockpit & Converged PostgreSQL Architecture

- **Automated 48h Concept-Lineage + Variant Retests**: Opens every due retest with a clickable **Concept Lineage Bar** (`Prerequisite → [Current] → Downstream / Confusable`), followed by a **scenario-shifted variant** (never verbatim repetition). Honest mastery tracking records hint-assisted passes as **`Solved with hint`** and preserves an independent 48h check.
- **Single-Primary-Action Today Cockpit & 4-Item Sidebar**: Arbitrates **`Due lineage retest > Resume unfinished chapter > Next AI roadmap step`** into one focused hero card; folds Today's tasks, monthly square focus heatmap, and project progress neatly underneath.
- **Converged PostgreSQL / SQL Storage, Offline Sync & Open Ecosystem**: RAG (`pg_trgm` sparse matching + SQL retrieval projection + RRF + optional rerank), concept graph, and temporal memory all run natively on **PostgreSQL 16 / SQLite** — zero external vector or graph databases required. Includes Dexie IndexedDB offline sync, per-scenario BYOK routing (**OpenAI / Claude / Gemini / DeepSeek / SiliconFlow / Ollama / LM Studio**), **ChatGPT MCP / OAuth**, and **Obsidian** sync under the MIT license.

<p align="center">
  <img src="docs/assets/maieutor-today.png" alt="Editorial Today Primary-Action Cockpit & Daily Handoff" width="49%" />
  <img src="docs/assets/maieutor-focus.png" alt="Theme-Matched Pomodoro Donut Analytics & Focus History" width="49%" />
</p>

---

## Deployment (Copy to Your AI Agent)

Instead of manually typing commands step by step, pick your scenario and **copy-paste the prompt straight to your AI coding agent** (Claude Code, Codex, Cursor, Windsurf, Antigravity, etc.).

### Scenario 1: Local Docker Build from Source

> **First-Time Setup (Copy to Agent)**
> ```text
> Please deploy https://github.com/wlohf/Maieutor.git locally using Docker:
> 1. Clone the repo and run python3 scripts/init_local_env.py from the root. Keep any existing .env private and intact.
> 2. Start it with: docker compose -f docker-compose.yml -f docker-compose.local.yml up -d --build
> 3. Wait for the database, verify backend /health returns 200 and `alembic current` is at head, then give me the local URL and remind me where to add my AI key in Settings.
> ```

> **Upgrade an existing prebuilt deployment with GHCR pull access**
> ```text
> Back up PostgreSQL and uploads, keep the existing .env and update the repo. Run these commands in order, stopping on failure. Verify `alembic current` and `/health` afterwards.
> docker compose -f docker-compose.yml -f docker-compose.prebuilt.yml -f docker-compose.local.yml pull
> docker compose -f docker-compose.yml -f docker-compose.prebuilt.yml -f docker-compose.local.yml up -d --no-build
> ```

### Scenario 2: Public HTTPS Server (Build from Source + Reverse Proxy)

> **Production Build + Domain HTTPS (Copy to Agent)**
> ```text
> Please deploy https://github.com/wlohf/Maieutor.git in production mode on this Linux server for https://<YOUR_DOMAIN>:
> 1. Clone the repo, create .env from .env.example with strong DB_PASSWORD and SECRET_KEY, and set CORS_ORIGINS='["https://<YOUR_DOMAIN>"]', PUBLIC_BASE_URL="https://<YOUR_DOMAIN>", TRUST_PROXY_HEADERS=true, TRUSTED_PROXY_HOPS=2.
> 2. Build and start with: MNEMOX_REVISION="$(git rev-parse HEAD)" docker compose -f docker-compose.yml -f docker-compose.selfhost.yml up -d --build (publishes only 127.0.0.1:18181). Register the first administrator before opening access.
> 3. Configure host Caddy (or Nginx with proxy_buffering off for SSE) to reverse proxy https://<YOUR_DOMAIN> to 127.0.0.1:18181, then verify HTTPS access and /health 200.
> ```

> **Connect Local Ollama / LM Studio on Host (Copy to Agent)**
> ```text
> Please enable my Dockerized Maieutor instance to reach Ollama (port 11434) or LM Studio (port 1234) on the host: set ALLOW_PRIVATE_AI_ENDPOINTS=true in .env, verify host.docker.internal mapping, restart backend, test connectivity from inside the container, and tell me the exact Base URL to enter under Settings -> AI Models.
> ```

### Scenario 3: Local Dev Mode (SQLite, No Docker)

> **Run Backend + Frontend Locally (Copy to Agent)**
> ```text
> Please start Maieutor locally in dev mode without Docker (SQLite default):
> 1. Set up a Python venv in backend/, install requirements.txt, and start uvicorn app.main:app --reload --port 8000.
> 2. Install npm packages in frontend/ and run npm run dev.
> 3. Confirm both the frontend URL and backend /health work.
> ```

### Scenario 4: Windows Desktop App

Download the latest **`Maieutor-Setup-x.y.z.exe`** from [GitHub Releases](https://github.com/wlohf/Maieutor/releases/latest) and run it directly (bundled SQLite & backend — no Python, Node.js, or Docker required).

<details>
<summary><strong>Quick Reference for Agents & Manual Ops</strong></summary>

| Item | Value |
|---|---|
| **Prebuilt Local** | `docker compose -f docker-compose.yml -f docker-compose.prebuilt.yml -f docker-compose.local.yml up -d` (`http://localhost`) |
| **Source Build Local** | `docker compose -f docker-compose.yml -f docker-compose.local.yml up -d --build` |
| **Production Reverse Proxy** | `MNEMOX_REVISION="$(git rev-parse HEAD)" docker compose -f docker-compose.yml -f docker-compose.selfhost.yml up -d --build` (`127.0.0.1:18181`) |
| **Required `.env` Secrets** | `DB_PASSWORD`, `SECRET_KEY` (≥32 chars) |
| **Public Proxy `.env`** | `CORS_ORIGINS`, `PUBLIC_BASE_URL`, `TRUST_PROXY_HEADERS=true`, `TRUSTED_PROXY_HOPS=2` |
| **Host Ollama / LM Studio** | `ALLOW_PRIVATE_AI_ENDPOINTS=true` + `http://host.docker.internal:11434/v1` in Settings → AI Models |
| **Ops Guides** | [Deployment](docs/deployment.md) · [Backup & Restore](docs/daily-backup.md) · [Security](docs/security.md) |

</details>

---

## Common Pitfalls

Only the real gotchas that frequently trip people up:

1. **Replace `.env` placeholder secrets & keep personal AI keys out of `.env`**: Startup requires strong `DB_PASSWORD` and ≥32-char `SECRET_KEY`. Logged-in users configure their own encrypted model keys in **Settings → AI Models**; `.env` AI keys are not used for authenticated user chats.
2. **Docker cannot reach host Ollama / LM Studio**: Use `http://host.docker.internal:11434/v1` (not `localhost`) **and** set `ALLOW_PRIVATE_AI_ENDPOINTS=true` in `.env` (private endpoints are blocked by default for SSRF safety).
3. **Public reverse proxy breaks auth/OAuth or stalls streaming**: Always set `CORS_ORIGINS`, `PUBLIC_BASE_URL`, `TRUST_PROXY_HEADERS=true`, and `TRUSTED_PROXY_HOPS=2`, and disable response buffering (`proxy_buffering off;`) for SSE streaming.
4. **Admin promotion & password recovery without SMTP**: Only the very first registered user on a fresh database becomes admin. On existing instances, run `docker compose exec backend python -m app.cli.accounts promote <username>` (or `reset-link` / `set-password` for recovery).
5. **Image-only scanned PDFs & visual OCR**: Maieutor now includes **scanned PDF lazy visual OCR, instant reading-pane page capture, and a vision fallback chain** (with background zero-LLM-cost guardrails by default so whole scanned textbooks never silently drain API credits). Configure a vision-capable model under **Settings → AI Models** to recognize pages on demand; if no vision model is configured yet, you can still paste screenshots of any page into chat or quick notes.

---

## Architecture & Tech Stack

### Layered System Architecture

```mermaid
flowchart TB
    subgraph Client["Client and External Entry"]
        Web["Web Workspace<br/>React 18 · TypeScript · IndexedDB"]
        Desktop["Windows Desktop<br/>Electron · Managed Local Backend"]
        Ext["External Ecosystem<br/>ChatGPT MCP · Obsidian Sync"]
    end

    subgraph Gateway["API and Protocol Gateway · FastAPI"]
        REST["REST and SSE Streaming<br/>JWT · Rate Limit · Mid-Stream Steer"]
        MCP["Streamable HTTP MCP<br/>OAuth 2.0 · PAT"]
    end

    subgraph Core["Core Teaching and Silent Distillation Engine"]
        Coach["Proactive Study Coach<br/>Progressive Tool Disclosure · Self-Review<br/>Intelligent UI · Form Cards"]
        Distill["Silent Distillation and Memory<br/>Book and Folder Cognitive Skeletons<br/>Learner DNA · SKILL.md Export"]
        RAG["Large Materials and Retrieval<br/>P0 Preemption · Scanned Lazy OCR<br/>pg_trgm + SQL Hybrid RAG"]
        Loop["Learning Loop and Planner<br/>3-Tier AI Plans · XMind Canvas<br/>FSRS · 48h Spoiler-Free Retests"]
    end

    subgraph AI["AI Routing and Safe Tools"]
        Router["Multi-Scenario Model Router<br/>Chat · Distillation · Vision OCR"]
        Providers["4 Major Protocols + Local<br/>OpenAI · Anthropic · Gemini · Ollama"]
        WebTools["Safe External Tools<br/>Multi-Source Search · SSRF Fetch"]
    end

    subgraph Storage["Single PostgreSQL Storage and Workers"]
        SQL[("Canonical SQL Truth Store<br/>PostgreSQL 16 or SQLite · 110 Migrations")]
        Files[("Local Media Volume<br/>Source Docs · Figures · OCR Cache")]
        Outbox["Async Background Workers<br/>Priority Prep · Distillation · Nightly Diagnosis"]
    end

    Web -->|"REST / SSE"| REST
    Desktop -->|"Loopback"| Web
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

### Core Learning Loop & Data Flow

```mermaid
flowchart LR
    A["1. Ingest and Silent Distill<br/>P0 Preempt · Scanned Lazy OCR<br/>Chapter and Full-Book Skeletons"] --> B["2. Mindmaps and 3-Tier Plans<br/>XMind Canvas · Distilled Roadmap<br/>Habit-Aware Month/Week/Day Plans"]
    B --> C["3. Guided Chapter Study<br/>Progressive Tools · Intelligent UI<br/>Toolbar-Free Notes + Side Threads"]
    C --> D["4. Review and Nightly Check<br/>Live Learner DNA · Source Audit<br/>Nightly Note Diagnosis · Auto-Tag"]
    D --> E["5. 48h Spoiler-Free Retest<br/>FSRS Schedule · Concept Lineage<br/>Novel Variants · Honest Mastery"]
    E --> F["6. Today Primary Action<br/>Next-Day Probe + Daily Handoff<br/>One-Click SKILL.md Export"]
    F -.->|"Closed Loop"| C
```

### Tech Stack & Repository Map

- **Backend**: Python 3.12 · FastAPI · SQLAlchemy 2 (Async) · Alembic (110 revisions) · PostgreSQL 16 (`pg_trgm` + converged SQL retrieval, distillation, concept graph & temporal memory) / SQLite · `py-fsrs` · `pypdf`
- **Frontend**: React 18 · TypeScript · Vite · TanStack Query · Zustand · Dexie (IndexedDB sync) · CodeMirror Toolbar-Free Live Markdown Editor · KaTeX · Mermaid · Custom XMind-Style Mindmap Canvas
- **Desktop & Ecosystem**: Electron (Windows) · Streamable HTTP MCP Server (OAuth 2.0 / PAT) · Obsidian Sync

```text
Maieutor/
├── backend/
│   ├── app/ai/               # Multi-provider adapters, scenario routing, preflight/post-failure probing & vision fallback
│   ├── app/agents/           # Agent kernel, adaptive memory distillation tools, review & hierarchical plan executors
│   ├── app/mcp/              # Streamable HTTP MCP server, OAuth 2.0 / PAT auth & external learning memory bridge
│   ├── app/models/           # SQLAlchemy models (PeriodPlan, ChapterPrepJob, NoteDiagnosis, SQL concept graph & temporal memory)
│   ├── app/routers/          # REST / SSE routers (chat, materials, plans, memory, review, today, anki, wrong_questions ...)
│   ├── app/services/         # Lesson review, 3-layer handoff, lineage retests, priority PDF prep & lazy OCR, PostgreSQL RAG, nightly diagnosis
│   └── alembic/versions/     # Unified SQLite / PostgreSQL migrations (110 revisions)
├── frontend/src/
│   ├── app/                  # 4-core sidebar, AppShell, Right Utility Rail, command palette & offline Query client
│   ├── features/             # today / coach / materials / notes / plans / memory / review / cards / wrong / roadmap / graph / focus / report / settings
│   └── sync/                 # Dexie local DB & idempotent incremental sync engine
├── desktop/                  # Windows Electron shell, native Explorer actions & managed local backend
├── docs/                     # Architecture notes, deployment, backup & security guides
└── docker-compose*.yml       # Local, prebuilt GHCR & public reverse-proxy Compose overlays
```

---

## Docs, Community & License

- **Docs**: [Docs Index](docs/README.md) · [Technical Baseline](docs/technical.md) · [Deployment](docs/deployment.md) · [Backup & Restore](docs/daily-backup.md) · [Security](docs/security.md) · [Contributing](CONTRIBUTING.md)
- **Community**: [LINUX DO](https://linux.do/)
- **License**: [MIT License](LICENSE)

> **Origin of the name**: **Maieutor** comes from Socratic *maieutics* (midwifery of ideas) — instead of handing you answers to memorize, it asks the right questions and verifies real transfer.
