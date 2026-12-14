# WhatsApp Business AI Chatbot & Staff Operations Platform

An end-to-end, production-ready WhatsApp Business AI assistant and Staff Operations Dashboard built for **The Eyes Clinic** (configurable for any clinic or business via `BUSINESS_NAME` in `.env`).

It connects **Meta's WhatsApp Cloud API** to a **FastAPI** backend powered by **Google Gemini (`gemini-2.5-flash`)**, **Qdrant** vector search (RAG), **LangGraph** stateful tool execution, **PostgreSQL 16** persistent memory, a **React + Tailwind CSS Staff Dashboard** with real-time **WebSocket** updates, and **Docker Compose + Caddy** for automatic HTTPS/TLS deployment.

---

## What Actually Happens (End-to-End Lifecycle)

```text
Patient on WhatsApp
   │
   ▼  HTTPS POST /webhook/whatsapp (+ X-Hub-Signature-256)
FastAPI Webhook Receiver (app/api/webhooks.py)
   ├─► Rate-limit check (slowapi) & HMAC-SHA256 signature verification
   ├─► Immediately return HTTP 200 OK; process message asynchronously
   │
   ▼
Background Message Pipeline (app/services/whatsapp.py)
   ├─► Bind structlog correlation IDs (wa_message_id, wa_id, conversation_id)
   ├─► Deduplicate by wa_message_id (ignore Meta webhook retries)
   ├─► Upsert Customer & active Conversation in PostgreSQL
   ├─► Save incoming message & broadcast "message_received" over WebSocket
   └─► Check conversation.ai_enabled == True?
          ├─ NO  ──► Stop here (human staff handles chat via Dashboard)
          └─ YES ──► Non-text? -> Send polite text-only fallback reply
                     Text?     -> Run LangGraph Agent (app/agent/graph.py)
                                    │
                                    ├─► Node 1 (retrieve_rag):
                                    │     Embed query (gemini-embedding-001, 768 dims)
                                    │     & query Qdrant top-k chunks >= score threshold
                                    ├─► Node 2 (agent_node):
                                    │     Gemini 2.5 Flash + clinic persona + RAG context
                                    │     + Asia/Karachi time + recent Postgres history
                                    ├─► Node 3 (ToolNode):
                                    │     Execute customer-scoped tools in PostgreSQL
                                    │     (Profile, Orders, Slots, Appointments, Handoff)
                                    └─► Handoff triggered?
                                          -> Set ai_enabled=False, status="needs_human"
                                          -> Broadcast "handoff_alert" to Staff Dashboard
                                    │
                                    ▼
                     Send reply via Meta Graph API (with tenacity retries)
                     Persist outgoing message -> Broadcast "message_sent"
```

### Step-by-Step Walkthrough

1. **Webhook Security & Fast Acknowledgement:** Every Meta webhook hits `POST /webhook/whatsapp`, is rate-limited by `slowapi`, and has its raw body verified against `X-Hub-Signature-256` using `WHATSAPP_APP_SECRET`. FastAPI returns `200 OK` immediately and processes the message in a background task so Meta never times out or retries unnecessarily. Status-only delivery/read webhooks are safely ignored.
2. **Idempotency & Persistent Memory:** Before running any AI calls, `MemoryService` checks `messages.wa_message_id` in PostgreSQL to drop duplicate deliveries. It creates or updates the `Customer` by `wa_id` (storing their WhatsApp profile name), fetches or opens an active `Conversation`, stores the message, and pushes a live `message_received` event to any open Staff Dashboard browser tab.
3. **Human Takeover Gate (`ai_enabled`):** If a staff member has paused the AI or previously replied from the Dashboard (`conversation.ai_enabled == False`), automated AI replies stop automatically so staff can chat uninterrupted—while incoming patient messages continue saving to PostgreSQL and appearing live in the Dashboard.
4. **Grounded Clinic Knowledge (RAG):** The LangGraph `retrieve_rag` node embeds the patient's question using `gemini-embedding-001` (`768` dimensions, `RETRIEVAL_QUERY`) and searches Qdrant's `business_knowledge` collection for matching chunks above `RAG_SCORE_THRESHOLD` (`0.62`). Retrieved excerpts are injected into `[BUSINESS KNOWLEDGE]` so pricing, timings, doctor schedules, and clinic policies come strictly from your indexed documents rather than model guesswork.
5. **Medical Guardrails & Tool Execution (LangGraph):** `agent_node` invokes `gemini-2.5-flash` with strict eye-clinic safety instructions (concise WhatsApp formatting, **never diagnosing conditions or prescribing eye drops/medications**, and refusing out-of-scope requests). When the patient asks about their profile, appointments, orders, or human help, LangGraph loops through `ToolNode` using verified `customer_id`/`conversation_id` injected via `RunnableConfig` (so prompt injection cannot access another patient's data).
6. **Reliable WhatsApp Delivery:** The final reply is sent via `WhatsAppClient.send_text_message()` with `tenacity` exponential-backoff retries on transient `429`, `5xx`, timeout, or network errors, then saved to PostgreSQL and broadcast to the Dashboard.

---

## Key Capabilities

### Patient-Facing WhatsApp Bot
- **Clinic Q&A (Multilingual):** Answers questions about services, specialists, procedures, consultation/surgery pricing, clinic hours, and policies directly from uploaded clinic documents (`.pdf`, `.docx`, `.txt`, `.md`).
- **Appointment Scheduling:**
  - `check_available_slots`: Generates open 30-minute slots in `Asia/Karachi` (Mon–Sat `09:00–19:30`, excludes the Friday `13:00–14:30` prayer break, blocks Sundays for routine OPD, skips past slots, and excludes already-booked times).
  - `book_appointment` / `list_my_appointments` / `cancel_appointment`: Prevents double-booking across all patients and scopes lookups/cancellations strictly to the authenticated patient.
- **Orders & Combined History:**
  - `create_order` / `get_order_status` / `cancel_order`: Creates and manages optical/clinic orders with unique `EC-YYYYMMDD-XXXX` order numbers (requiring explicit patient confirmation before creating or cancelling).
  - `list_my_orders`: Returns both optical/product orders **and** the patient's clinic appointments so queries like *"show my order history"* always surface booked appointments too.
- **Human Handoff (`escalate_to_human`):** Immediately sets `ai_enabled = False` and `status = "needs_human"`, records `handoff_reason`, alerts staff in the Dashboard, and keeps AI paused until staff re-enables it.
- **Non-Text Handling:** Gracefully replies that only text messages are currently supported when receiving images, audio, or stickers.

### Staff Operations Dashboard (`dashboard/`)
- **Protected Access:** HS256 JWT authentication (`POST /api/auth/login`), fail-closed `503` if dashboard auth secrets are not configured, and rate-limited login attempts (`10/minute`).
- **Live Inbox & Takeover (`InboxView.jsx`):** Real-time WebSocket stream with auto-reconnect, filters (`All`, `Needs Human`, `Active`), search, escalation banners, accessible **AI Auto-Reply** toggle switch, color-coded Patient / AI / Clinic Staff message bubbles, and manual WhatsApp reply box (sending a staff reply automatically pauses AI for that thread).
- **Orders & Bookings (`OperationsView.jsx`):** Filterable tables for Clinic Appointments (`Asia/Karachi` times) and Optical/Clinic Orders with inline status updates.
- **Knowledge Base Manager (`KnowledgeBaseView.jsx`):** Drag-and-drop uploader (`.pdf`, `.docx`, `.txt`, `.md`, up to 15 MB) that immediately extracts, chunks, embeds, and indexes into Qdrant + PostgreSQL, plus `<dialog>`-confirmed deletion from both stores.

### Security & Production Hardening
- **Fail-Closed Secrets & Auth:** Constant-time credential and HMAC checks (`hmac.compare_digest`), no hardcoded fallback dashboard passwords or JWT secrets, and strict CORS origins.
- **Observability:** `structlog` JSON logging (`LOG_JSON=true` in production) with `wa_message_id`, `conversation_id`, and `wa_id` correlation context, plus optional Sentry error/trace reporting (`SENTRY_DSN`).
- **Health & Readiness Probes:** `GET /health` (liveness) and `GET /ready` (verifies live PostgreSQL `SELECT 1` and Qdrant `/readyz`, returning `200` or `503`).
- **Single-Command Production Stack:** Multi-stage Dockerfiles, Caddy automatic Let's Encrypt HTTPS/TLS reverse proxy (`deploy/Caddyfile`), internal-only Postgres & Qdrant networks, and `scripts/backup.sh` for daily compressed `pg_dump` + Qdrant snapshots.

---

## Tech Stack & Repository Layout

| Layer | Technology |
| --- | --- |
| **Backend API** | Python 3.11+, FastAPI, Uvicorn, Pydantic v2, httpx |
| **AI & Agent** | Google Gemini (`gemini-2.5-flash` & `gemini-embedding-001`), LangGraph, LangChain |
| **Databases** | PostgreSQL 16 (SQLAlchemy 2.0 `asyncpg` + Alembic), Qdrant (Cosine similarity) |
| **Frontend UI** | React 18, Vite 6, Tailwind CSS 3.4, Lucide icons, WebSockets |
| **Hardening & Ops** | `slowapi`, `tenacity`, `structlog`, `sentry-sdk`, `PyJWT`, Docker, Caddy 2 |

```text
whatsapp_chatbot/
├── app/
│   ├── main.py                      # FastAPI entrypoint, lifespan, CORS, rate limiter, Sentry
│   ├── core/
│   │   ├── config.py                # Pydantic BaseSettings (.env loader)
│   │   ├── logging.py               # structlog JSON/console setup & correlation IDs
│   │   ├── rate_limit.py            # slowapi rate limiter rules
│   │   └── security.py              # Meta HMAC-SHA256 & Dashboard JWT auth
│   ├── api/
│   │   ├── health.py                # GET /health and GET /ready probes
│   │   ├── webhooks.py              # GET & POST /webhook/whatsapp
│   │   └── dashboard.py             # Dashboard REST APIs & WS /ws/dashboard
│   ├── db/
│   │   ├── session.py               # Async SQLAlchemy engine & sessionmaker
│   │   └── models.py                # Customer, Conversation, Message, Document, Order, Appointment
│   ├── services/
│   │   ├── whatsapp.py              # Meta Cloud API client (tenacity retries) & message pipeline
│   │   ├── llm.py                   # Async Gemini / OpenAI completion wrapper
│   │   ├── prompts.py               # Eye clinic persona, safety guardrails & RAG/tool prompts
│   │   ├── memory.py                # Deduplication, upserts & chronological history
│   │   └── realtime.py              # In-memory WebSocket DashboardEventHub
│   ├── rag/
│   │   ├── embeddings.py            # Batched Gemini / OpenAI embeddings
│   │   ├── qdrant_client.py         # Qdrant collection management, upsert, query_points, delete
│   │   ├── ingestion.py             # PDF/DOCX/TXT/MD extraction & boundary-aware chunking
│   │   ├── retriever.py             # High-level RAGService
│   │   └── cli.py                   # CLI: python -m app.rag.cli (ingest/list/delete/query)
│   └── agent/
│       ├── state.py                 # LangGraph AgentState TypedDict
│       ├── tools.py                 # 10 customer-scoped tools + human handoff
│       └── graph.py                 # Compiled StateGraph & AgentService
├── alembic/versions/                # Database migrations (0001..0003)
├── dashboard/                       # React + Vite + Tailwind CSS Staff Dashboard + Nginx Dockerfile
├── deploy/Caddyfile                 # Automatic HTTPS/TLS reverse proxy config
├── knowledge_base/                  # Sample clinic guide (the_eyes_clinic_guide.md)
├── scripts/backup.sh                # Automated PostgreSQL dump + Qdrant snapshot script
├── tests/                           # 53 automated pytest unit & integration tests
├── Dockerfile                       # Multi-stage FastAPI production image
├── docker-compose.yml               # Local dev Postgres & Qdrant
├── docker-compose.prod.yml          # Full production stack (Postgres, Qdrant, API, UI, Caddy)
└── pyproject.toml
```

---

## Key Endpoints & CLI Reference

| Endpoint / Command | Purpose |
| --- | --- |
| `GET /health` | Liveness check (`{"status": "ok", "phase": 7, "version": "1.0.0"}`) |
| `GET /ready` | Readiness check verifying live PostgreSQL & Qdrant (`200` or `503`) |
| `GET /webhook/whatsapp` | Meta webhook subscription verification |
| `POST /webhook/whatsapp` | Signed incoming Meta WhatsApp webhook receiver |
| `POST /api/auth/login` / `GET /api/auth/me` | Staff JWT login & current session check |
| `GET /api/conversations` | List conversations (`status=all\|needs_human\|active\|closed`) |
| `GET /api/conversations/{id}/messages` | Fetch full message history for a thread |
| `PATCH /api/conversations/{id}/ai-toggle` | Pause or resume automated AI replies |
| `POST /api/conversations/{id}/reply` | Send manual staff WhatsApp reply & pause AI |
| `GET /api/orders` & `PATCH /api/orders/{id}` | List and update optical/clinic order statuses |
| `GET /api/appointments` & `PATCH /api/appointments/{id}` | List and update clinic appointment statuses |
| `GET /api/documents`, `POST /api/documents/upload`, `DELETE /api/documents/{id}` | Manage RAG knowledge documents in Qdrant + Postgres |
| `WS /ws/dashboard?token=<jwt>` | Real-time inbox, staff reply, and handoff alert stream |
| `python -m app.rag.cli ingest <file>` | Ingest `.pdf`, `.docx`, `.txt`, or `.md` from CLI (`list`, `query`, `delete` also supported) |

---

## Local Development Setup

1. **Create a virtual environment & install dependencies:**
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -e ".[dev]"
   ```
2. **Start local PostgreSQL & Qdrant and run Alembic migrations:**
   ```bash
   docker compose up -d postgres qdrant
   alembic upgrade head
   ```
3. **Create `.env` from `.env.example`** (never commit `.env`—it is ignored by `.gitignore`) and configure:
   - Meta WhatsApp (`WHATSAPP_VERIFY_TOKEN`, `WHATSAPP_APP_SECRET`, `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`)
   - AI (`GEMINI_API_KEY`, `BUSINESS_NAME`)
   - Dashboard auth (`DASHBOARD_JWT_SECRET`, `DASHBOARD_ADMIN_EMAIL`, `DASHBOARD_ADMIN_PASSWORD`)
4. **Index the sample clinic knowledge base:**
   ```bash
   python -m app.rag.cli ingest knowledge_base/the_eyes_clinic_guide.md
   ```
5. **Run the FastAPI server and Staff Dashboard:**
   ```bash
   uvicorn app.main:app --reload --port 8000
   # In a second terminal:
   cd dashboard && npm install && npm run dev -- --port 5173
   ```
   *(To receive live Meta webhooks locally during development, expose port `8000` over HTTPS with `ngrok http 8000` or `cloudflared tunnel --url http://127.0.0.1:8000` and set the Callback URL in Meta App Dashboard.)*
6. **Run the automated test suite (53 tests):**
   ```bash
   pytest -v
   ```

---

## Production VPS Deployment (Docker Compose + Caddy TLS)

1. **Provision a Linux VPS** (Ubuntu 24.04 LTS, 2 vCPU / 4 GB RAM recommended), install Docker + Docker Compose, open firewall ports `80` and `443`, and point a DNS `A` record (e.g., `bot.yourdomain.com`) to the server IP.
2. **Clone the repository and configure `.env`** with production credentials:
   - `DOMAIN=bot.yourdomain.com`
   - Strong `POSTGRES_PASSWORD`, 64-char random `DASHBOARD_JWT_SECRET`, `DASHBOARD_ADMIN_EMAIL`, and `DASHBOARD_ADMIN_PASSWORD`
   - Permanent Meta System User `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_APP_SECRET`, `WHATSAPP_VERIFY_TOKEN`
   - Client `GEMINI_API_KEY` (and optional `SENTRY_DSN`)
   - Lock permissions: `chmod 600 .env`
3. **Build and start all containers, then run migrations:**
   ```bash
   docker compose -f docker-compose.prod.yml up -d --build
   docker compose -f docker-compose.prod.yml exec fastapi_app alembic upgrade head
   ```
4. **Verify live HTTPS probes:**
   - `https://bot.yourdomain.com/health` → `200 {"status":"ok","phase":7,"version":"1.0.0"}`
   - `https://bot.yourdomain.com/ready` → `200 {"status":"ready","checks":{"postgres":"ok","qdrant":"ok"}}`
   - `https://bot.yourdomain.com` → Staff Dashboard login UI
5. **Connect Meta Webhook & Upload Clinic Docs:**
   - In **Meta App Dashboard > WhatsApp > Configuration**, set Callback URL to `https://bot.yourdomain.com/webhook/whatsapp` and your `WHATSAPP_VERIFY_TOKEN`, click **Verify and save**, and subscribe to `messages`.
   - Sign in to the Staff Dashboard → **Knowledge Base** and upload your clinic's final documents.
6. **Schedule automated daily backups (`pg_dump` + Qdrant snapshots):**
   ```bash
   chmod +x scripts/backup.sh
   # Add to crontab -e (runs 2:00 AM UTC daily, keeps 14 days):
   # 0 2 * * * /path/to/whatsapp_chatbot/scripts/backup.sh >> /var/log/whatsapp_bot_backup.log 2>&1
   ```
