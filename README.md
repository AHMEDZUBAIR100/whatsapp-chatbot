# WhatsApp Business AI Chatbot — The Eyes Clinic (Phases 1–7 Complete)

Production-ready WhatsApp Business AI Assistant built with **FastAPI**, **Meta WhatsApp Cloud API**, **Google Gemini**, **PostgreSQL 16**, **Qdrant (RAG)**, **LangGraph**, and a **React + Vite + Tailwind CSS Staff Dashboard**, packaged with **Docker Compose + Caddy (Automatic HTTPS/TLS)**.

---

## Implemented Architecture (Phases 1–7)

- **Phase 1 — Meta WhatsApp Cloud API (`app/api/webhooks.py`, `app/services/whatsapp.py`):**
  - `GET /webhook/whatsapp` verification & `POST /webhook/whatsapp` HMAC-SHA256 (`X-Hub-Signature-256`) validation.
  - Immediate `200 OK` acknowledgement with async background processing + `tenacity` exponential backoff retries for transient Meta API `429`/`5xx`/network errors.
- **Phase 2 — AI Persona & Medical-Safety Boundaries (`app/services/llm.py`, `app/services/prompts.py`):**
  - Google Gemini (`gemini-2.5-flash`) with OpenAI fallback, concise WhatsApp formatting, and strict clinic non-diagnosis / non-prescribing guardrails.
- **Phase 3 — Conversation Memory (`app/db/models.py`, `app/services/memory.py`, `alembic/`):**
  - PostgreSQL 16 + async SQLAlchemy 2.0 + Alembic migrations (`customers`, `conversations`, `messages`), `wa_message_id` deduplication, and `ai_enabled` gating.
- **Phase 4 — Knowledge Base RAG (`app/rag/`, `knowledge_base/`):**
  - Local Qdrant vector store + Gemini `gemini-embedding-001` (`768` dims) supporting `.pdf`, `.docx`, `.txt`, and `.md` ingestion (`python -m app.rag.cli`).
- **Phase 5 — LangGraph Agent with Tools (`app/agent/`):**
  - Stateful `StateGraph` (`retrieve_rag -> agent_node <-> ToolNode`) with 10 customer-scoped tools: `get_customer_info`, `list_my_orders`, `get_order_status`, `create_order`, `cancel_order`, `check_available_slots`, `list_my_appointments`, `book_appointment`, `cancel_appointment`, and `escalate_to_human`.
- **Phase 6 — Staff Business Dashboard (`app/api/dashboard.py`, `app/services/realtime.py`, `dashboard/`):**
  - JWT-authenticated REST + WebSocket (`/ws/dashboard`) backend and React + Vite + Tailwind CSS SPA featuring Live Inbox & AI Toggle, Staff WhatsApp Reply takeover, Orders & Appointments tables, and drag-and-drop Knowledge Base uploader.
- **Phase 7 — Production Deployment & Hardening (`Dockerfile`, `docker-compose.prod.yml`, `deploy/Caddyfile`, `scripts/backup.sh`):**
  - Multi-stage Dockerfiles, Caddy automatic Let's Encrypt TLS, `/health` + `/ready` probes (`app/api/health.py`), `structlog` JSON logging with correlation IDs (`app/core/logging.py`), `slowapi` rate limiting (`app/core/rate_limit.py`), optional Sentry integration, and automated daily backup script.

---

## Local Development Setup

1. **Create virtual environment & install dependencies:**
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -e ".[dev]"
   ```
2. **Start local PostgreSQL & Qdrant and run migrations:**
   ```bash
   docker compose up -d postgres qdrant
   alembic upgrade head
   ```
3. **Configure environment & ingest sample knowledge base:**
   ```bash
   cp .env.example .env
   # Fill in WHATSAPP_*, GEMINI_API_KEY, and DASHBOARD_* in .env
   python -m app.rag.cli ingest knowledge_base/the_eyes_clinic_guide.md
   ```
4. **Run FastAPI backend & React Dashboard:**
   ```bash
   uvicorn app.main:app --reload --port 8000
   # In another terminal:
   cd dashboard && npm install && npm run dev -- --port 5173
   ```
5. **Run automated test suite:**
   ```bash
   pytest -v
   ```

---

## Production VPS Deployment (Docker Compose + Caddy TLS)

1. **Provision a Linux VPS** (Ubuntu 24.04 LTS, 2 vCPU / 4 GB RAM), install Docker + Docker Compose plugin, and point a DNS `A` record (`bot.yourdomain.com`) to the server IP. Open ports `80` and `443` in `ufw`.
2. **Clone the repository and create `.env`** (from `.env.example`) with production secrets:
   - Set `DOMAIN=bot.yourdomain.com`
   - Set strong `POSTGRES_PASSWORD`, `DASHBOARD_JWT_SECRET`, `DASHBOARD_ADMIN_EMAIL`, `DASHBOARD_ADMIN_PASSWORD`
   - Set permanent Meta System User `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_APP_SECRET`, `WHATSAPP_VERIFY_TOKEN`, and `GEMINI_API_KEY`
   - Lock permissions: `chmod 600 .env`
3. **Build and launch all services, then run migrations:**
   ```bash
   docker compose -f docker-compose.prod.yml up -d --build
   docker compose -f docker-compose.prod.yml exec fastapi_app alembic upgrade head
   ```
4. **Verify live probes:**
   - `https://bot.yourdomain.com/health` → `200 {"status":"ok","phase":7,"version":"1.0.0"}`
   - `https://bot.yourdomain.com/ready` → `200 {"status":"ready","checks":{"postgres":"ok","qdrant":"ok"}}`
   - `https://bot.yourdomain.com` → Staff Dashboard login UI
5. **Connect Meta Webhook:**
   - In **Meta App Dashboard > WhatsApp > Configuration**, set Callback URL to `https://bot.yourdomain.com/webhook/whatsapp` and your `WHATSAPP_VERIFY_TOKEN`, click **Verify and save**, and subscribe to `messages`.
6. **Schedule daily backups:**
   ```bash
   chmod +x scripts/backup.sh
   # Add to crontab -e (runs 2:00 AM UTC daily):
   # 0 2 * * * /path/to/whatsapp_chatbot/scripts/backup.sh >> /var/log/whatsapp_bot_backup.log 2>&1
   ```
