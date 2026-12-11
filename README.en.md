<div align="center">

**English** · [中文](README.md)

<img src="frontend/public/favicon.svg" alt="Maieutor Logo" width="68" />

# Maieutor

**Don't let AI learn for you — learn how to learn.**

**An open-source, self-hostable AI learning coach built for real mastery: priority PDF chapter queues & lazy visual OCR, unified Materials/Notes file tree with Obsidian-style live Markdown editing, zero-popup XMind-style canvas mindmaps, 3-tier habit-aware Month/Week/Day plans, lossless anti-misjudgment settlement, nightly note diagnosis, 3-layer cross-window continuation, 48h concept-lineage + variant retests, and a converged PostgreSQL/SQL single-database architecture.**

[![License: MIT](https://img.shields.io/badge/License-MIT-2f6f4e.svg)](LICENSE)
[![Docker](https://img.shields.io/badge/Docker-GHCR%20Prebuilt-2496ed.svg)](#5-minute-deployment-copy-to-your-ai-agent)
[![Backend](https://img.shields.io/badge/Backend-FastAPI%20%2B%20SQLAlchemy%202-009688.svg)](#tech-stack--repository-map)
[![Frontend](https://img.shields.io/badge/Frontend-React%2018%20%2B%20TypeScript-3178c6.svg)](#tech-stack--repository-map)

[Live Demo](https://maieutor.com) · [Windows Desktop](https://github.com/wlohf/Maieutor/releases/latest) · [Why Maieutor](#why-maieutor) · [Core Capabilities](#core-capabilities--differentiators) · [Agent Deployment](#5-minute-deployment-copy-to-your-ai-agent) · [Common Pitfalls](#common-pitfalls)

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

**Maieutor's philosophy**: Embed cognitive science (Socratic probing, Feynman recall, active retrieval, FSRS spacing, scenario-transfer retests) silently into the workflow. **You decide what to learn; Maieutor handles chapter splitting, hierarchical planning, dependency-aware routing, structured questioning, lossless anti-misjudgment settlement, cross-window continuity, and 48h variant verification.**

---

## Core Capabilities & Differentiators

| Dimension | Generic AI Chat / Note Apps | Maieutor |
|---|---|---|
| **Large & Scanned PDFs** | Whole-book prompts overflow context; scanned PDFs break | **P0/P1/P2 priority chapter queue + jump preemption + incremental chapter search**; built-in **scanned PDF lazy visual OCR, instant page capture & vision fallback chain** |
| **Materials & Notes** | Reference sources mixed with personal notes; clunky toolbars | **Unified Materials & Notes file tree** (strict ground-truth vs learner-note isolation) + **Obsidian-style toolbar-free live Markdown editor** (live `- [ ] ` checkboxes, inline Mermaid/mindmaps, silent autosave) |
| **Mindmaps & Roadmaps** | Static, uneditable outline dumps | **XMind-style zero-popup canvas mindmap editor** (in-place add/edit/delete/undo, multiline nodes, coach `present_mindmap`), **folder-level mindmaps** & zero-hallucination full-book merge |
| **Study Plans & Habits** | Manual checklists disconnected from real pace | **3-tier Month/Week/Day plans + habit-aware AI hierarchical planner** synthesizing upstream plans, Pomodoro rhythm, completion rate & due reviews |
| **Mistakes & Memory** | Mid-chat misjudgments corrupt decks; manual tagging chores | **30-min lossless raw-transcript settlement** (final-consensus override, retroactive retraction, message provenance) + **silent AI auto-classification/tagging** + **nightly note diagnosis with next-day Socratic probes** |
| **Long-Term Governance** | New chats lose context; bloated memory stores | **3-layer zero-loss cross-window handoff** + **proactive metacognitive radar, reversible memory compaction, cross-domain transfer, daily decision limits & single-layer AI observer insights** |
| **Verification & Ops** | Isolated verbatim flashcards; heavy multi-DB infra | **48h concept-lineage + variant retests**; **converged PostgreSQL / SQL single-database architecture** (zero external vector/graph DBs, dramatically lower RAM & simpler self-hosting) |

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
- **XMind-Style Zero-Popup Graphical Mindmap Editor**: Coaches can proactively render structured mindmaps with cross-branch relations via `present_mindmap`. Every mindmap view (coach, chapter, folder, note) supports **in-place double-click editing, node add/delete, undo/redo, auto-growing multiline nodes (`Shift+Enter`)**, and zero-hallucination programmatic full-book merge.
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

### 4. Lossless Full-Session Settlement, Silent Auto-Tagging & Nightly Note Diagnosis

- **30-Min Lossless Settlement (Anti-Misjudgment & Provenance)**: Scans raw uncompressed messages via an independent watermark (`settled_until_message_id`) with final-consensus override (0 cards for corrected AI misjudgments) and automatic retroactive retraction after later clarification — every card links directly to **`[Source turn]`** and **`[× Misjudged, remove]`**.
- **Silent AI Auto-Classification & Tagging**: Newly created or imported Anki flashcards and wrong questions are automatically categorized and tagged in the background with zero manual deck housekeeping.
- **Nightly Background Note Diagnosis + Next-Day Socratic Probes**: Analyzes your daily notes overnight to spot hidden misconceptions or reasoning leaps, surfacing a single gentle **Socratic counterexample probe** on the Today page the next morning.

<p align="center">
  <img src="docs/assets/maieutor-cards.png" alt="FSRS Spaced-Repetition Cards, Auto-Tagging & Mistake Distillation" width="49%" />
  <img src="docs/assets/maieutor-graph.png" alt="Knowledge Nebula Concept Graph & Cross-Domain Connections" width="49%" />
</p>

### 5. 3-Layer Zero-Loss Cross-Window Continuation & Long-Term Memory Governance

- **Multi-Window Same-Chapter Learning**: Progress attaches to chapters rather than one endless chat. Open a fresh continuation window anytime and automatically carry over **① an uncompressed Structured Chapter Handoff Card + ② Verbatim Tail Hot Replay (last 4–6 turns) + ③ Citation-Anchored Summary (`[conv#ID msg#range]`) backed by `read_conversation`**.
- **Memory Governance & Adaptive Coaching**: Features **proactive metacognitive radar, reversible memory compaction, and cross-domain transfer**; caps daily decision-queue items and streamlines reviews into a **single-layer AI observer insight panel**; unifies **5-tab batch multi-select delete & collapsible category groups**; and equips the agent with internal adaptive distillation-policy tools.

### 6. 48h Concept-Lineage Retests, Today Cockpit & Converged PostgreSQL Architecture

- **Automated 48h Concept-Lineage + Variant Retests**: Opens every due retest with a clickable **Concept Lineage Bar** (`Prerequisite → [Current] → Downstream / Confusable`), followed by a **scenario-shifted variant** (never verbatim repetition). Honest mastery tracking records hint-assisted passes as **`Solved with hint`** and preserves an independent 48h check.
- **Single-Primary-Action Today Cockpit & 4-Item Sidebar**: Arbitrates **`Due lineage retest > Resume unfinished chapter > Next AI roadmap step`** into one focused hero card; folds Today's tasks, monthly square focus heatmap, and project progress neatly underneath.
- **Converged PostgreSQL / SQL Storage, Offline Sync & Open Ecosystem**: RAG (`pg_trgm` sparse matching + SQL retrieval projection + RRF + optional rerank), concept graph, and temporal memory all run natively on **PostgreSQL 16 / SQLite** — zero external vector or graph databases required. Includes Dexie IndexedDB offline sync, per-scenario BYOK routing (**OpenAI / Claude / Gemini / DeepSeek / SiliconFlow / Ollama / LM Studio**), **ChatGPT MCP / OAuth**, and **Obsidian** sync under the MIT license.

<p align="center">
  <img src="docs/assets/maieutor-today.png" alt="Today Primary-Action Cockpit, Synced Tasks & Monthly Heatmap" width="49%" />
  <img src="docs/assets/maieutor-roadmap.png" alt="Adaptive Learning Roadmap & Mastery Progress" width="49%" />
</p>

---

## 5-Minute Deployment (Copy to Your AI Agent)

Instead of manually typing commands step by step, pick your scenario and **copy-paste the prompt straight to your AI coding agent** (Claude Code, Codex, Cursor, Windsurf, Antigravity, etc.).

### Scenario 1: Local Self-Hosting with Prebuilt Docker Images (Fastest)

> **First-Time Setup (Copy to Agent)**
> ```text
> Please deploy https://github.com/wlohf/Maieutor.git locally using its prebuilt Docker images:
> 1. Clone the repo and create .env from .env.example with a strong random DB_PASSWORD and a 48+ char SECRET_KEY (never commit .env).
> 2. Start it with: docker compose -f docker-compose.yml -f docker-compose.prebuilt.yml -f docker-compose.local.yml up -d
> 3. Wait for the database, verify backend /health returns 200 and `alembic current` is at head, then give me the local URL and remind me where to add my AI key in Settings.
> ```

> **Upgrade to Latest Release (Copy to Agent)**
> ```text
> Please upgrade my local Maieutor prebuilt Docker deployment safely: back up PostgreSQL to backups/ first, run git pull, pull and recreate containers with docker compose -f docker-compose.yml -f docker-compose.prebuilt.yml -f docker-compose.local.yml pull && up -d, then verify `alembic current` and `/health`.
> ```

### Scenario 2: Public HTTPS Server (Build from Source + Reverse Proxy)

> **Production Build + Domain HTTPS (Copy to Agent)**
> ```text
> Please deploy https://github.com/wlohf/Maieutor.git in production mode on this Linux server for https://<YOUR_DOMAIN>:
> 1. Clone the repo, create .env from .env.example with strong DB_PASSWORD and SECRET_KEY, and set CORS_ORIGINS='["https://<YOUR_DOMAIN>"]', PUBLIC_BASE_URL="https://<YOUR_DOMAIN>", TRUST_PROXY_HEADERS=true, TRUSTED_PROXY_HOPS=2.
> 2. Build and start with: REV=$(git rev-parse HEAD) && MNEMOX_REVISION="$REV" docker compose -f docker-compose.yml -f docker-compose.public.yml up -d --build (publishes only 127.0.0.1:18181).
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
| **Production Reverse Proxy** | `REV=$(git rev-parse HEAD) && MNEMOX_REVISION="$REV" docker compose -f docker-compose.yml -f docker-compose.public.yml up -d --build` (`127.0.0.1:18181`) |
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
    subgraph Client["Client & External Entry Layer"]
        Web["Web Workspace<br/>React 18 · TypeScript · Vite · 4-Core Sidebar · Persistent Utility Rail · IndexedDB Sync"]
        Desktop["Windows Desktop App<br/>Electron · Splash · Auto-Update · Explorer File Actions · Managed Local Backend"]
        Ext["External Ecosystem<br/>ChatGPT MCP / OAuth · Scheduled Obsidian Sync"]
    end

    subgraph Gateway["API & Protocol Gateway (FastAPI · Uvicorn · Pure ASGI Middleware)"]
        REST["REST API & SSE Streaming Engine<br/>JWT Auth · Rate Limiting · Mid-Stream Steering · 3-Stage Digest Timeouts"]
        MCP["Streamable HTTP MCP Server<br/>OAuth 2.0 / PAT · External Learning Memory Bridge"]
    end

    subgraph Core["Core Intelligence & Teaching Engine (app/services & app/agents)"]
        Coach["Proactive Study Coach Agent<br/>teaching-v2 Policy · Auto Prompt Activation · Form Quizzes · present_mindmap · Vision Fallback"]
        Continuity["Lossless Settlement & Memory Governance<br/>30-Min Sliding Settlement · Nightly Note Diagnosis · 3-Layer Handoff · Metacognitive Radar · Compaction"]
        RAG["Priority Material Prep & Unified Retrieval<br/>P0/P1/P2 Chapter Queue · Scanned Lazy OCR · Unified Library Tree · pg_trgm + SQL Projection + RRF"]
        Loop["Learning Loop & Hierarchical Planner<br/>3-Tier Habit-Aware AI Plans · Folder/Book Mindmaps · FSRS · 48h Lineage Retests · Today Cockpit"]
    end

    subgraph AI["AI Model & Tool Routing (app/ai)"]
        Router["Multi-Scenario Model Router & Probing<br/>Chat / Fast Digest / Vision OCR / Rerank · 30-Min Cached Preflight & Post-Failure Triage"]
        Providers["Multi-Protocol Providers<br/>OpenAI · Claude · Gemini · DeepSeek · SiliconFlow · Ollama / LM Studio (Editable Display Names)"]
        WebTools["Safe External Tools<br/>Multi-Source Web Search · Cache · SSRF-Safe Web Fetch"]
    end

    subgraph Storage["Converged PostgreSQL / SQL Storage & Async Projection"]
        SQL[("Canonical SQL Single Source of Truth<br/>SQLite (Local/Desktop) / PostgreSQL 16 + pg_trgm (Prod)<br/>102 Alembic Revisions · RAG Projections · Concept Graph · Temporal Memory")]
        Files[("Local Upload & Media Volumes<br/>Source Docs · Extracted Page Figures · Note Images · OCR Cache")]
        Outbox["Projection Outbox & Background Workers<br/>Priority Chapter Queue · Retrieval Projection · Nightly Diagnosis · Auto-Tagging · Memory Consolidation"]
    end

    Web -->|REST / SSE| REST
    Desktop -->|Loopback| Web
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

### Core Learning Loop & Data Flow

```mermaid
flowchart LR
    A["1. Ingest & Priority Prep<br/>Unified Materials/Notes Tree · P0 Chapter Preempt · Lazy Visual OCR"] --> B["2. Mindmaps, Roadmap & 3-Tier Plans<br/>XMind Canvas Maps · AI Roadmap · Habit-Aware Month/Week/Day Planner"]
    B --> C["3. Guided Chapter Study<br/>Seamless Prompt Templates · Form Cards<br/>Toolbar-Free Live Notes + Side Threads"]
    C --> D["4. Lossless Settlement & Diagnosis<br/>30-Min Sliding Window · Silent Auto-Tagging<br/>Nightly Note Diagnosis · 3-Layer Handoff"]
    D --> E["5. 48h Lineage + Variant Retest<br/>FSRS Scheduling · Concept Lineage<br/>Novel-Scenario Variants · Honest Mastery"]
    E --> F["6. Today Single Primary Action<br/>Next-Day Counterexample Probe + #1 Highest-Leverage Step"]
    F -.->|Closed Loop| C
```

### Tech Stack & Repository Map

- **Backend**: Python 3.12 · FastAPI · SQLAlchemy 2 (Async) · Alembic (102 revisions) · PostgreSQL 16 (`pg_trgm` + converged SQL retrieval, concept graph & temporal memory) / SQLite · `py-fsrs` · `pypdf`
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
│   ├── app/services/         # Lossless settlement, 3-layer handoff, lineage retests, priority PDF prep & lazy OCR, PostgreSQL RAG, nightly diagnosis
│   └── alembic/versions/     # Unified SQLite / PostgreSQL migrations (102 revisions)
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
