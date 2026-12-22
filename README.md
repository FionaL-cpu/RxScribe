# RxScribe

Minimal prototype: a Django form takes patient and order info, calls the Claude API synchronously, and shows a pharmacist care plan (Problem list / Goals / Pharmacist interventions / Monitoring plan).

> **Fictional data only.** Never enter real patient information (PHI).

This build intentionally has no auth, validation, duplicate checks, queues or tests. It exists to observe LLM output quality and hallucinations.

## Run

1. Get an Anthropic API key at https://console.anthropic.com
2. `cp .env.example .env` and set `ANTHROPIC_API_KEY`
3. `docker compose up --build`
4. Open http://localhost:8000

Past results are listed at http://localhost:8000/orders/. Data lives in `data/db.sqlite3` (git-ignored).
