# WhatsApp AI Chatbot

FastAPI backend for a WhatsApp Business AI chatbot using the Meta WhatsApp Cloud API.

## Current Stage: Phase 1 (WhatsApp API Integration)

Implemented so far:
- `GET /health` liveness endpoint
- `GET /webhook/whatsapp` Meta webhook subscription verification
- `POST /webhook/whatsapp` HMAC-SHA256 (`X-Hub-Signature-256`) verification, message extraction, and async background auto-replies via the Meta Graph API
- Automated unit and webhook integration tests (`tests/test_webhooks.py`)

## Local Setup

1. Create and activate the virtual environment, then install dependencies:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -e ".[dev]"
   ```

2. Create `.env` from `.env.example` and fill in your Meta WhatsApp credentials:
   ```bash
   cp .env.example .env
   ```

3. Run the FastAPI server:
   ```bash
   uvicorn app.main:app --reload --port 8000
   ```

4. Run automated tests:
   ```bash
   pytest -v
   ```
