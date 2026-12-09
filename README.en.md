<div align="center">

**English** · [中文](README.md)

<img src="frontend/public/favicon.svg" alt="Maieutor Logo" width="68" />

# Maieutor

**Don't let AI learn for you — learn how to learn.**

**An open-source, self-hostable AI learning coach built for real mastery: fast chapter splitting for 100MB+ materials, single-chapter focused study & gap diagnostics, interactive question forms, lossless anti-misjudgment settlement, 3-layer zero-loss cross-window continuation, 48h concept-lineage + variant retests, and a single-primary-action Today cockpit.**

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

**Maieutor's philosophy**: Embed cognitive science (Socratic probing, Feynman recall, active retrieval, FSRS spacing, scenario-transfer retests) silently into the workflow. **You decide what to learn; Maieutor handles chapter splitting, dependency-aware routing, structured questioning, lossless anti-misjudgment settlement, cross-window continuity, and 48h variant verification.**

---

## Core Capabilities & Differentiators

| Dimension | Generic AI Chat / Note Apps | Maieutor |
|---|---|---|
| **Large Materials (100MB+)** | Whole-book prompts overflow context or stall | **Instant PDF TOC chapter tree + lazy per-chapter page extraction**, isolating active chapter + 300-char book anchor |
| **Mindmaps & Roadmaps** | Static outline dumps | Separate **static book mindmap** vs **AI dependency-reordered roadmap**; inline chapter mindmap editing + zero-hallucination programmatic book merge |
| **Interaction Friction** | Cluttered methodology buttons & wall-of-text typing | Hidden pedagogy engine (plain-language examples + probing + side threads); AI emits **interactive form cards (`QuestionSetCard`)** |
| **Mistakes & Memory** | Mid-chat misjudgments corrupt decks; compression drops gaps | **30-min lossless raw-transcript settlement**: final-consensus override, **retroactive retraction** after later clarification, strict message provenance |
| **Long / Multi-Window Study** | New chats lose context & examples | Chapter-scoped state + **3-layer zero-loss handoff** (handoff card + verbatim tail 4–6 turns + `[conv#ID msg#range]` cited summary + `read_conversation`) |
| **Delayed Verification** | Re-testing identical wording; fake % mastery | **Auto 48h delayed retest** with **concept lineage bar** + **scenario-shifted variant**; honest status (`Solved with hint` never fakes `Independently mastered`) |
| **Daily Entry** | Hunting across 10+ sidebar pages | **Single-primary-action Today cockpit** with auto-generated 1-line handoff + **4-item default sidebar** |

---

### 1. Fast Large-Material Splitting, Book Mindmap & AI Dynamic Roadmap

- **Instant TOC Tree & Lazy Page Extraction**: Large PDFs build their chapter tree from bookmarks/TOC in seconds and extract chapter pages on demand, automatically splitting oversized chapters and flagging pure image-scanned PDFs.
- **Multi-Format Batch Import & Dynamic Folder-to-Project Sync**: Drag-and-drop files, nested folders, or `.zip` archives (**PDF, DOCX, PPTX, EPUB, Markdown, HTML, TXT, source code**) plus SSRF-safe web clipping. Bind folders to one or more projects **once or dynamically** so newly added files auto-sync into those projects.
- **Static Outline Mindmap vs. AI Dependency Roadmap**: Get a full-book mental model immediately alongside an AI-reordered study path — with zero upfront diagnostic wall or manual approval friction.
- **Focused Single-Chapter Study & Dual Entry**: First visit to any chapter offers **Guided from Scratch** vs. **Quick Gap Check** (skipping what you already know).

<p align="center">
  <img src="docs/assets/maieutor-materials.png" alt="Materials Library, Chapter Outline & Dynamic Roadmap" width="96%" />
</p>

### 2. Implicit Coaching Loop, Interactive Question Cards, Editable Mindmaps & Rich Quick Notes

- **Pedagogy Built In, Not Bolted On**: Moves naturally from plain-language analogies and probing questions to side-thread concept clarifications and Feynman checks without forcing users to learn methodology jargon. Power skills (`/mindmap`, `/diagram`, custom `.md/.json` skills) stay neatly tucked in the skill picker.
- **Interactive Form Cards (`QuestionSetCard`)**: The AI coach sends structured single-choice, true/false, and short-answer cards that format your selections straight into the composer so you can add thoughts and send effortlessly.
- **Editable Fine-Grained Chapter Mindmaps & Programmatic Merge**: Edit chapter mindmap nodes inline right on the canvas, write back to the chapter, and merge multiple chapters programmatically into a complete book mindmap note.
- **Markdown + Image Quick Notes**: Global side-rail quick notes support live Markdown, paste/drag image uploads, one-click append from coach turns/diagrams, and automatic material/chapter linking.

<p align="center">
  <img src="docs/assets/maieutor-coach.png" alt="Coach Conversation, Interactive Mindmap & Side-Thread Clarification" width="96%" />
</p>

### 3. 30-Minute Lossless Full-Session Settlement (Anti-Misjudgment & Provenance)

- **Reads Raw Uncompressed Messages**: Tracks an independent watermark (`settled_until_message_id`) and scans verbatim DB messages in overlapping windows — so even 60+ turn compressed chats never lose gaps hidden inside compressed ranges.
- **Final-Consensus Override & Retroactive Retraction**: Reads to the end before creating cards; points where the learner corrected an AI misunderstanding produce **zero** cards. Clarifications after a break automatically retract earlier misjudged cards and prevent re-creation.
- **Tier-1 Self-Report Priority & Zero-Modal Control**: Explicit learner admissions (*"I forgot / I confused / I always thought..."*) distill into misconception-comparison Anki cards (capped at 3 per settlement). Results appear cleanly in an inline session strip with **`[Source turn]`** (scroll-highlights original message) and **`[× Misjudged, remove]`**.

### 4. Multi-Window Same-Chapter Learning (3-Layer Zero-Loss Continuation)

- **Fresh Windows Without Losing a Single Detail**: Progress attaches to chapters rather than one endless chat. After 40+ turns or across days, a gentle banner invites you to open a clean continuation window.
- **3-Layer Handoff Context**:
  1. **Structured Chapter Handoff Card** (`chapter_learning_states`, never compressed): mastered points, stop point, open confusions with message coordinates, pending checks, preferred example style.
  2. **Verbatim Tail Hot Replay**: Automatically replays the last 4–6 raw Q&A turns from the previous window.
  3. **Citation-Anchored Summary + `read_conversation`**: Compressed history preserves `[conv#ID msg#start-end]` coordinates and instructs the coach to inspect verbatim turns on demand instead of guessing.

### 5. Automated 48h Concept-Lineage + Variant Retests

- **Auto-Scheduled by Default, True Skip**: Missed answers, hint-assisted answers, and settled core cards automatically enter the 48h delayed retest queue. Clicking **Skip** genuinely skips without silent rescheduling.
- **Two-Step Transfer Verification**:
  - Top **Concept Lineage Bar** (`Prerequisite → [Current] → Downstream / Confusable`) with click-to-expand one-sentence explanations.
  - **Step 1**: Recall how the concept connects to or differs from its neighbors. **Step 2**: Solve a **scenario-shifted variant** (never repeating the original wording), with an explicit **Give me a hint** toggle.
- **Honest Mastery States**: No misleading mastery percentages. Solving with a hint is recorded as **`Solved with hint`** and retains a 48h independent retest; only unassisted independent mastery upgrades to **`Independently mastered`**.

### 6. Single-Primary-Action Today Cockpit, 4-Item Sidebar & Private BYOK Ecosystem

- **One Clear Action on Today**: Arbitrates **`Due lineage retest > Resume unfinished chapter > Next AI roadmap step`** into a single hero card with an auto-generated 1-line handoff — ready in 3 seconds without writing manual handoff cards.
- **Minimal 4-Item Default Sidebar**: **`Today` / `Learn` / `Materials` / `Review`**, with `Focus`, `Plans & Goals`, `Knowledge Nebula`, `Reports`, and `Long-Term Memory` folded under **More tools** (all deep links & `Ctrl+K` work directly; toggle **Show all menu items** in Settings → Appearance).
- **Hybrid RAG, Offline Sync & Open Ecosystem**: PostgreSQL `pg_trgm` + ChromaDB + RRF + reranking; Dexie IndexedDB offline sync; per-scenario BYOK routing (**OpenAI / Claude / Gemini / DeepSeek / SiliconFlow / Ollama / LM Studio**); **ChatGPT MCP / OAuth** & **Obsidian** sync; MIT licensed.

<p align="center">
  <img src="docs/assets/maieutor-today.png" alt="Today Primary-Action Cockpit" width="49%" />
  <img src="docs/assets/maieutor-graph.png" alt="Knowledge Nebula Concept Graph" width="49%" />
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
5. **Image-only scanned PDFs**: Scanned PDFs without an embedded text layer are automatically flagged; paste screenshots of the active page directly into chat or quick notes to study with a vision-capable model.

---

## Architecture & Tech Stack

### Layered System Architecture

```mermaid
flowchart TB
    subgraph Client["Client & External Entry Layer"]
        Web["Web Workspace<br/>React 18 · TypeScript · Vite · 4-Core Sidebar · Persistent Utility Rail · IndexedDB Sync"]
        Desktop["Windows Desktop App<br/>Electron · Splash · Auto-Update · Managed Local Backend"]
        Ext["External Ecosystem<br/>ChatGPT MCP / OAuth · Scheduled Obsidian Sync"]
    end

    subgraph Gateway["API & Protocol Gateway (FastAPI · Uvicorn)"]
        REST["REST API & SSE Streaming Engine<br/>JWT Auth · Rate Limiting · Mid-Stream Steering"]
        MCP["Streamable HTTP MCP Server<br/>OAuth 2.0 / PAT · External Learning Memory Bridge"]
    end

    subgraph Core["Core Intelligence & Teaching Engine (app/services & app/agents)"]
        Coach["Proactive Study Coach Agent<br/>teaching-v2 Policy · Seamless Settings Prompt Auto-Activation · Form Quizzes · Guardrails"]
        Continuity["Lossless Settlement & Continuation Engine<br/>30-Min Idle Sliding-Window Settlement · Provenance & Retraction · 3-Layer Handoff"]
        RAG["Large-Source & Hybrid RAG Engine<br/>Fast PDF Lazy Chapters · Dynamic Folder Sync · pg_trgm + Vector · RRF · Rerank"]
        Loop["Learning Loop & Retest Scheduler<br/>Static Mindmap / AI Roadmap · FSRS · 48h Auto Lineage+Variant Retest · Today Primary Action"]
    end

    subgraph AI["AI Model & Tool Routing (app/ai)"]
        Router["Multi-Scenario Model Router<br/>Independent Chat / Fast Settlement / Embedding / Rerank Configs"]
        Providers["Multi-Protocol Providers<br/>OpenAI · Claude · Gemini · DeepSeek · SiliconFlow · Ollama / LM Studio"]
        WebTools["Safe External Tools<br/>Multi-Source Web Search · Cache · SSRF-Safe Web Fetch"]
    end

    subgraph Storage["Canonical Storage & Async Projection"]
        SQL[("Canonical SQL Database<br/>SQLite (Local) / PostgreSQL 16 (Prod)<br/>92 Alembic Revisions")]
        Vector[("Vector & File Store<br/>ChromaDB · Local Upload Volumes")]
        Outbox["Projection Outbox & Workers<br/>Retrieval Projection · Memory Consolidation · Idle Settlement · External Inbox"]
        Graph[("Optional Graph Backends<br/>Neo4j Path Traversal · Graphiti Temporal Slice")]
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
    Router --> Providers
    Coach --> WebTools

    Coach --> SQL
    Continuity --> SQL
    Loop --> SQL
    RAG --> SQL
    RAG --> Vector
    SQL --> Outbox
    Outbox --> Vector
    Outbox -.->|Optional Rollout| Graph
```

### Core Learning Loop & Data Flow

```mermaid
flowchart LR
    A["1. Ingest & Lazy Chapters<br/>PDF / Office / ZIP / Dynamic Folders / Web Clip"] --> B["2. Mindmap & AI Roadmap<br/>Static Book Map · AI Study Order · Hybrid RAG"]
    B --> C["3. Guided Chapter Study<br/>Seamless Feynman / Socratic / Quiz Templates<br/>Side TOC Reader + Form Cards + Side Threads"]
    C --> D["4. Lossless Settlement & Handoff<br/>30-Min Sliding Window · Retract Misjudgments<br/>3-Layer Handoff · Citation Provenance"]
    D --> E["5. 48h Lineage + Variant Retest<br/>FSRS Scheduling · Concept Lineage<br/>Novel-Scenario Variants · Honest Mastery"]
    E --> F["6. Today Single Primary Action<br/>Focus on the #1 Highest-Leverage Next Step"]
    F -.->|Closed Loop| C
```

### Tech Stack & Repository Map

- **Backend**: Python 3.12 · FastAPI · SQLAlchemy 2 (Async) · Alembic · PostgreSQL 16 (`pg_trgm`) / SQLite · ChromaDB · `py-fsrs` · `pypdf`
- **Frontend**: React 18 · TypeScript · Vite · TanStack Query · Zustand · Dexie (IndexedDB sync) · CodeMirror · KaTeX · Mermaid
- **Desktop & Ecosystem**: Electron (Windows) · Streamable HTTP MCP Server (OAuth 2.0 / PAT) · Obsidian Sync

```text
Maieutor/
├── backend/app/              # FastAPI routers, AI providers, lossless settlement, 3-layer continuation, lineage retests, RAG, MCP
├── frontend/src/             # React + TS workspace (4-item sidebar, Today cockpit, Coach, Materials, Review, Cards, Graph, Sync)
├── desktop/                  # Windows Electron shell & local backend runner
├── docs/                     # Architecture notes, deployment, backup & security guides
└── docker-compose*.yml       # Local, prebuilt GHCR & public reverse-proxy Compose overlays
```

---

## Docs, Community & License

- **Docs**: [Docs Index](docs/README.md) · [Technical Baseline](docs/technical.md) · [Deployment](docs/deployment.md) · [Security](docs/security.md) · [Contributing](CONTRIBUTING.md)
- **Community**: [LINUX DO](https://linux.do/)
- **License**: [MIT License](LICENSE)

> **Origin of the name**: **Maieutor** comes from Socratic *maieutics* (midwifery of ideas) — instead of handing you answers to memorize, it asks the right questions and verifies real transfer.
