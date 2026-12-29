# Multimodal Agentic WhatsApp AI Automation Platform

An end-to-end, multi-tenant AI automation platform for **WhatsApp messaging, voice calling, multimodal document/image analysis, CRM lead syncing, and automated Google Calendar + Google Meet scheduling**.

Built in simple, modular Python and React/TypeScript so businesses can run an intelligent AI assistant across real **WhatsApp Cloud API**, **WhatsApp & Twilio Voice Calls**, and a **live Admin Web Dashboard** with strict per-workspace isolation and custom guardrails.

---

## Demo Videos

Click either preview below (or the video link) to watch the full presentation MP4:

<table>
  <tr>
    <th width="62%">1. Admin Web Dashboard Presentation</th>
    <th width="38%">2. Live WhatsApp Multimodal &amp; Voice Call Presentation</th>
  </tr>
  <tr>
    <td align="center">
      <a href="docs/assets/demos/dashboard_presentation.mp4">
        <img src="docs/assets/demos/dashboard_preview.gif" alt="Admin Web Dashboard Presentation Preview" width="100%" />
      </a>
    </td>
    <td align="center">
      <a href="docs/assets/demos/whatsapp_presentation.mp4">
        <img src="docs/assets/demos/whatsapp_preview.gif" alt="Live WhatsApp Multimodal and Voice Call Presentation Preview" width="230" />
      </a>
    </td>
  </tr>
  <tr>
    <td>
      End-to-end walkthrough of the Admin Web Dashboard, multi-tenant workspace settings, live Inbox, Leads CRM, Knowledge Base, Analytics, and Playground.<br/>
      &#9654;&#65039; <a href="docs/assets/demos/dashboard_presentation.mp4"><strong>Watch Full Video (<code>dashboard_presentation.mp4</code>)</strong></a>
    </td>
    <td>
      Live WhatsApp Cloud API demo showing image recognition, voice notes (STT), automated Google Calendar + Google Meet scheduling, CRM lead capture, and real-time voice calling.<br/>
      &#9654;&#65039; <a href="docs/assets/demos/whatsapp_presentation.mp4"><strong>Watch Full Video (<code>whatsapp_presentation.mp4</code>)</strong></a>
    </td>
  </tr>
</table>

---

## Key Capabilities

- **Intelligent Multi-Agent Routing (LangGraph)**
  - A central **Supervisor Agent** understands customer intent and language, enforces workspace guardrails, and routes conversations to specialist agents:
    - **Knowledge Agent**: Answers questions from uploaded company documents using RAG (`pgvector` semantic search).
    - **Scheduling Agent**: Checks calendar availability, books appointments, and automatically generates **Google Meet** links.
    - **CRM & Lead Agent**: Captures and automatically updates customer details (name, email, phone, company, requirements, lead score) in your database and external CRM.
    - **Sales & Support Agents**: Handle product inquiries, pricing guidance, and customer support.
    - **Media Agent**: Analyzes images, scanned documents, PDFs, and audio voice notes.
    - **Human Escalation Agent**: Detects when a human agent is needed and pauses AI replies seamlessly (`Human Takeover` mode).

- **Multimodal AI Processing**
  - **Voice Notes (STT / TTS)**: Transcribes incoming audio with `faster-whisper` and generates natural speech replies via `Piper TTS` (local/offline) or OpenAI TTS.
  - **Images & Receipts (Vision)**: Understands images using OpenAI Vision (`gpt-4o-mini` / vision provider abstraction), local `moondream2`, or `Qwen`.
  - **Documents & PDFs (OCR + Parsing)**: Extracts text from PDFs, Word files, CSVs, and images using `PyMuPDF`, `pdfplumber`, and `PaddleOCR`.

- **Real-Time AI Voice Calling**
  - Supports **Meta WhatsApp Business Calling API (WebRTC via `aiortc`)** and **Twilio Voice Media Streams**.
  - Includes noise/silence isolation, fast conversational turn-taking, and a built-in **Browser Voice Call Simulator** in the Playground that dynamically uses your live workspace agent name, company name, and restrictions.

- **Multi-Tenant Admin Dashboard & Live Guardrails**
  - Multi-workspace authentication (JWT register/login/refresh) with strict data isolation across conversations, leads, analytics, knowledge files, and settings.
  - Live **Business Profile & AI Guardrails** sync across real WhatsApp messages, the Test Playground, and Voice Calling—updating your company name, bot persona, greeting policy, or restricted topics takes effect immediately.
  - **Live Inbox**: View chats, switch between AI auto-reply and human manual takeover, send multiline messages (`Shift+Enter`), and delete/clear conversations.

- **CRM, Calendar & Governance**
  - **CRM Providers**: Frappe CRM, HubSpot, Adobe Marketo, or built-in Mock CRM synced asynchronously via Redis/ARQ + MCP tools.
  - **Calendar Providers**: Real Google Calendar OAuth2 (with automatic Google Meet link creation) or Mock Calendar.
  - **Governance & Security**: Configurable token/word budgets per request/session/day (`LLMGateway`), webhook HMAC verification, API rate limiting (`slowapi`), and Prometheus metrics (`/metrics`).

---

## System Architecture

```mermaid
flowchart LR
    WA["WhatsApp Cloud API / Twilio Voice"] -->|"Webhooks & WebRTC"| API["FastAPI Backend (:8000)"]
    WEB["React Web Dashboard (:5173)"] -->|"REST API + JWT"| API
    API -->|"Enqueue Async Jobs"| REDIS["Redis + ARQ Worker"]
    API -->|"Read / Write"| PG["PostgreSQL + pgvector (:5433)"]
    REDIS -->|"Execute Workflow"| LG["LangGraph Multi-Agent Orchestrator"]
    LG -->|"Text / Vision / Audio"| AI["OpenAI / Ollama / Whisper / Piper / OCR"]
    LG -->|"MCP & Integrations"| EXT["Google Calendar + Meet / Frappe / HubSpot"]
    LG -->|"Vector Search"| PG
    LG -->|"Send Reply"| WA
```

### How a Message or Call Flows
1. **Receive**: Incoming WhatsApp text, image, audio, or document webhooks hit `POST /api/v1/webhooks/whatsapp` (FastAPI) and are validated and queued in Redis (ARQ).
2. **Understand (Multimodal)**: The ARQ worker downloads any media and converts audio to text (`faster-whisper`), images to descriptions (Vision API/local model), or documents to structured text (OCR/PDF parser).
3. **Orchestrate (LangGraph)**: The Supervisor Agent loads workspace settings, live Business Profile, AI guardrails, conversation history, and RAG context, then routes to the right specialist agent.
4. **Act (Tools & MCP)**: Specialist agents call CRM tools (`upsert_lead_record`, `update_crm_lead`), Knowledge Base search (`query_knowledge_base`), or Google Calendar (`get_availability`, `book_appointment`).
5. **Respond & Sync**: The final answer is sent back via WhatsApp Cloud API (or WebRTC voice audio), logged to PostgreSQL, and reflected immediately in the Dashboard Inbox, Leads, and Analytics pages.

---

## Tech Stack

| Layer | Technologies |
|---|---|
| **Backend API** | Python 3.12+, FastAPI, Pydantic v2, Uvicorn, SlowAPI, Structlog |
| **Agent Orchestration** | LangGraph, LangChain Core, `fastmcp` (MCP Servers & Client) |
| **Background Queue** | Redis 7, ARQ (Async Redis Queue) |
| **Database & Vectors** | PostgreSQL 15+, `pgvector`, SQLAlchemy 2.x (Async + `asyncpg`), Alembic |
| **LLMs** | OpenAI (`gpt-4o-mini`), Ollama (local), HuggingFace Inference API |
| **Speech & Voice Calls** | `faster-whisper` (STT), Piper TTS, `aiortc` (WebRTC), Twilio Media Streams, `scipy` |
| **Vision & OCR** | OpenAI Vision, Moondream2, Qwen Vision, PaddleOCR, PyMuPDF, `pdfplumber` |
| **Embeddings & RAG** | `sentence-transformers` (`all-MiniLM-L6-v2`), `pgvector` cosine similarity |
| **Frontend Dashboard** | React 18, TypeScript, Vite, Tailwind CSS, Radix UI, Zustand, TanStack Query, Recharts |
| **Integrations** | Meta WhatsApp Cloud API, Google Calendar & Meet API, Frappe CRM, HubSpot, Marketo |
| **DevOps & Quality** | Docker, Docker Compose, `uv`, Pytest, Ruff, Pyrefly |

---

## Project Structure

```text
.
├── apps/
│   ├── api/                 # FastAPI app, middleware, and versioned REST/Webhook routers
│   ├── worker/              # ARQ background worker for async WhatsApp & CRM tasks
│   ├── web/                 # Primary React + TypeScript Admin Dashboard (Vite on :5173)
│   └── frontend/            # Secondary minimal React template
├── src/whatsapp_agent/
│   ├── agents/              # LangGraph Supervisor, Knowledge, Scheduling, Sales, Support, CRM, Lead, Media
│   ├── calling/             # WhatsApp WebRTC voice call manager & real-time audio pipeline
│   ├── config/              # Pydantic settings & provider enums
│   ├── core/                # Exceptions, governance/token limits, license & error handlers
│   ├── database/            # Async SQLAlchemy engine, ORM models, and repositories
│   ├── documents/           # PDF/DOCX parsing and OCR utilities
│   ├── integrations/        # WhatsApp, Google Calendar, Frappe/HubSpot/Marketo CRM, CMS providers
│   ├── mcp_servers/         # Calendar & CRM MCP server implementations
│   ├── observability/       # Structured JSON logging and request tracing
│   ├── rag/                 # Document loader, chunking, embeddings, and pgvector retriever
│   ├── security/            # JWT auth, password hashing, and workspace dependencies
│   ├── services/            # Auth and Knowledge Base application services
│   ├── tools/               # Tool registry and agent-callable definitions
│   ├── vision/              # OpenAI Vision, Moondream2, and Qwen providers
│   ├── voice/               # faster-whisper STT and Piper TTS providers
│   ├── whatsapp/            # Meta Cloud API & Mock WhatsApp webhook/messaging providers
│   └── workflows/           # End-to-end message processing workflow
├── docker/                  # Dockerfile.api, Dockerfile.worker, Dockerfile.web
├── docs/                    # Architecture docs, ADRs, API spec, guides, reports, and assets
├── migrations/              # Alembic database migrations (`alembic.ini` & `versions/`)
├── scripts/
│   ├── dev/                 # Windows launcher scripts (`start_gui.bat`, `dev_start.ps1`)
│   ├── setup/               # DB init SQL, Cython build, Meta calling setup, utility helpers
│   ├── crm/                 # DB & CRM inspection / lead push helpers
│   ├── docs/                # Word/PDF documentation generators
│   └── verification/        # Manual E2E, voice, webhook, and provider test scripts
├── tests/                   # Automated pytest suite (unit, agents, API, CRM, RAG, E2E)
├── tools/ngrok/             # Local ngrok executable for exposing webhooks during development
├── docker-compose.yml       # PostgreSQL (pgvector), Redis, pgAdmin, API, Worker, Web services
├── pyproject.toml           # Python dependencies, Ruff, Pytest, Mypy, and Pyrefly configuration
└── uv.lock                  # Reproducible Python lockfile
```

---

## Prerequisites

- **Python**: `3.12+` (managed cleanly with [`uv`](https://docs.astral.sh/uv/) or `venv`)
- **Node.js**: `20+` and `npm` (for `apps/web`)
- **Docker & Docker Compose**: For PostgreSQL (`pgvector`), Redis, and optional containerized run
- **API Keys**: OpenAI API key (`OPENAI_API_KEY`), plus optional Meta WhatsApp, Google Calendar OAuth, or Frappe/HubSpot CRM credentials

---

## How to Run

### 1. Configure Environment Variables

Copy `.env.example` to `.env` and fill in your credentials (`OPENAI_API_KEY`, `SECRET_KEY`, database credentials, and any optional WhatsApp/CRM/Calendar settings):

```powershell
# Windows PowerShell
Copy-Item .env.example .env
```

```bash
# Linux / macOS
cp .env.example .env
```

> **Note:** When using Docker Compose PostgreSQL locally, PostgreSQL is exposed on port **`5433`** (`postgresql+asyncpg://whatsapp_agent:password@localhost:5433/whatsapp_agent`) and Redis on **`6379`**.

---

### Option A: Quick Local Development (Recommended)

#### Step 1 — Start PostgreSQL (`pgvector`) & Redis
```bash
docker compose up -d postgres redis
```

#### Step 2 — Install Python Dependencies & Run Migrations
```bash
# Using uv (recommended)
uv sync

# Run database migrations
uv run alembic -c migrations/alembic.ini upgrade head
```

*(Or using the existing `.venv` on Windows PowerShell:)*
```powershell
.\.venv\Scripts\python.exe -m alembic -c migrations/alembic.ini upgrade head
```

#### Step 3 — Start Backend API, ARQ Worker, and Web Dashboard

Open **3 terminals** (or run `scripts\dev\start_gui.bat` on Windows after starting the worker):

1. **Backend API (`http://localhost:8000`)**
   ```powershell
   .\.venv\Scripts\python.exe -m uvicorn apps.api.main:app --host 0.0.0.0 --port 8000 --reload
   ```

2. **ARQ Background Worker** *(processes incoming WhatsApp messages, RAG ingestion, and CRM syncing)*
   ```powershell
   .\.venv\Scripts\python.exe -m apps.worker.main
   ```

3. **Frontend Dashboard (`http://localhost:5173`)**
   ```powershell
   cd apps/web
   npm install
   npm run dev
   ```

> **Windows Shortcut:** Once dependencies and databases are running, you can launch both the API server and Web GUI with:
> ```powershell
> .\scripts\dev\start_gui.bat
> ```
> *(Remember to also keep the ARQ worker running for live WhatsApp webhook replies.)*

---

### Option B: Run Everything with Docker Compose

```bash
docker compose up --build
```

This starts PostgreSQL (`5433`), Redis (`6379`), pgAdmin (`5050`), FastAPI (`8000`), ARQ Worker, and the Vite Web Dashboard (`5173`).

---

## Service URLs

Once running locally:

| Service | URL |
|---|---|
| **Admin Dashboard (Web GUI)** | `http://localhost:5173` |
| **API Interactive Docs (Swagger)** | `http://localhost:8000/docs` |
| **API Health Check** | `http://localhost:8000/health` |
| **Prometheus Metrics** | `http://localhost:8000/metrics` |
| **pgAdmin (Docker Compose)** | `http://localhost:5050` |

---

## Optional Integrations Setup

- **Live WhatsApp Cloud API & Voice Calling**
  1. Set `WHATSAPP_PROVIDER=official`, `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_WEBHOOK_VERIFY_TOKEN`, and `WHATSAPP_APP_SECRET` in `.env`.
  2. Expose port `8000` publicly (e.g., `.\tools\ngrok\ngrok-v3-stable-windows-amd64\ngrok.exe http 8000`) and point Meta Webhook URL to `https://<your-domain>/api/v1/webhooks/whatsapp`.
  3. Enable Meta WhatsApp Business Calling with `.\.venv\Scripts\python.exe scripts\setup\enable_meta_calling.py`.
- **Google Calendar & Automatic Meet Links**
  1. Set `CALENDAR_PROVIDER=google`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, and `GOOGLE_REDIRECT_URI=http://localhost:8000/api/v1/calendar/google/callback` in `.env`.
  2. Authenticate via the Settings page or `/api/v1/calendar/google/login` to generate `google_calendar_token.json`.
- **Frappe CRM / HubSpot**
  - Set `CRM_PROVIDER=frappe` (with `FRAPPE_URL`, `FRAPPE_API_KEY`, `FRAPPE_API_SECRET`) or `CRM_PROVIDER=hubspot` in `.env`.

---

## Testing & Code Quality

Run the automated test suite, static type checking, linter, and frontend build:

```powershell
# Automated tests (unit, API, agents, CRM, RAG, E2E)
.\.venv\Scripts\python.exe -m pytest -v --tb=short

# Ruff linter
.\.venv\Scripts\ruff.exe check apps src tests --select E7,E9,F,B --ignore B008,B904,F403

# Bytecode compile check
.\.venv\Scripts\python.exe -m compileall -q apps src tests scripts

# Frontend TypeScript check & production build
cd apps\web
npx tsc --noEmit
npm run build
```

---

## Documentation Index

- **Architecture & Decisions**: [`docs/architecture/ARCHITECTURE.md`](docs/architecture/ARCHITECTURE.md), [`docs/architecture/system-overview.md`](docs/architecture/system-overview.md), [`docs/adr/`](docs/adr/)
- **API Specification**: [`docs/api/api-spec.md`](docs/api/api-spec.md)
- **User Guide & Legal**: [`docs/guides/WhatsApp_AI_Platform_Guide.md`](docs/guides/WhatsApp_AI_Platform_Guide.md), [`docs/guides/EULA_MSA.md`](docs/guides/EULA_MSA.md)
- **Security & Threat Model**: [`docs/security/SECURITY.md`](docs/security/SECURITY.md), [`docs/security/threat-model.md`](docs/security/threat-model.md)
- **Testing Strategy & Reports**: [`docs/testing/testing-strategy.md`](docs/testing/testing-strategy.md), [`docs/reports/PROJECT_REPORT.md`](docs/reports/PROJECT_REPORT.md)

---

## License

MIT License
