# WhatsApp AI Chatbot

FastAPI backend for a WhatsApp Business AI chatbot using the Meta WhatsApp Cloud API.

## Current Stage: Phase 3 (Conversation Memory — PostgreSQL & Alembic)

Implemented so far:
- `GET /health` liveness endpoint (`{"status": "ok", "phase": 3}`)
- `GET /webhook/whatsapp` Meta webhook subscription verification
- `POST /webhook/whatsapp` HMAC-SHA256 (`X-Hub-Signature-256`) verification, message extraction, and async AI replies via the Meta Graph API
- `app/services/prompts.py` & `app/services/llm.py`: Google Gemini (`google-genai`) integration with concise, professional system prompt, strict boundaries, timeout handling, and graceful fallback replies
- `docker-compose.yml`, `app/db/`, `alembic/`, and `app/services/memory.py`: PostgreSQL 16 + async SQLAlchemy 2.0 (`asyncpg`) persistence for `customers`, `conversations`, and `messages`, multi-turn conversation history, `ai_enabled` gating, and `wa_message_id` deduplication
- Automated unit and webhook integration tests (`tests/test_webhooks.py`, `tests/test_llm.py`, `tests/test_memory.py`)

## Local Setup

1. Create and activate the virtual environment, then install dependencies:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -e ".[dev]"
   ```

2. Start PostgreSQL and run database migrations:
   ```bash
   docker compose up -d --wait postgres
   alembic upgrade head
   ```

3. Create `.env` from `.env.example` (never commit `.env`—it is ignored by `.gitignore`) and fill in your Meta WhatsApp credentials and `GEMINI_API_KEY`:
   ```bash
   cp .env.example .env
   ```

4. Run the FastAPI server:
   ```bash
   uvicorn app.main:app --reload --port 8000
   ```

5. Run automated tests:
   ```bash
   pytest -v
   ```
