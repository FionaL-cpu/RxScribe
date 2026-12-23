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

## Configuration and prompts

`config.yaml` sets the model, `max_tokens` and the active version of each prompt. It is read on every generation, so changes apply without a restart. Secrets stay in `.env`.

Prompts live in `careplan/llm/prompts/<name>/<version>/` as `system.txt` and `user.txt`. Variables are written as `$name`; write a literal dollar sign as `$$`.

To change a prompt:

1. Copy the current version folder, e.g. `care_plan/v1` to `care_plan/v2`, and edit the copy. Do not edit a version that has already been used.
2. Set `care_plan: v2` in `config.yaml`. Set it back to `v1` to roll back.

Each order stores the version it was generated with, e.g. `v1-b083a3c2`. The suffix is a hash of the prompt files, so it changes if a version is edited in place.
