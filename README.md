# RxScribe

Minimal prototype: a Django form takes patient and order info, calls the Claude API synchronously, and shows a pharmacist care plan (Patient summary / Problem list / Goals / Pharmacist interventions / Monitoring plan).

> **Fictional data only.** Never enter real patient information (PHI).

This build intentionally has no auth, input validation, duplicate checks or queues. It exists to observe LLM output quality and hallucinations.

Generated care plans are drafts for a pharmacist to check, not output to use as it stands.
An early run invented a drug interaction that does not exist, which is why the knowledge base
below, and the measurement that goes with it, exist at all.

## Run

1. Get an Anthropic API key at https://console.anthropic.com
2. `cp .env.example .env`, set `ANTHROPIC_API_KEY` and pick any `POSTGRES_PASSWORD`
3. `docker compose up --build`
4. Open http://localhost:8000

Past results are listed at http://localhost:8000/orders/. Data lives in the `db` container's
`pgdata` volume. `docker compose down` keeps it; `docker compose down -v` deletes it.

## Database

Postgres 17 with two extensions, both installed from packages in `Dockerfile.postgres`:

- **pgvector** stores the embeddings and compares them. It searches exactly by default,
  which at this size is fast enough and has perfect recall, so there is no ANN index.
- **pg_textsearch** provides real BM25 ranking. Postgres' built-in `ts_rank` is not BM25
  and scored clearly worse on the retrieval eval set.

`pg_textsearch` is loaded at server startup (`command:` in `docker-compose.yml`), and both
extensions are created by `docker/initdb/01-extensions.sql`, which runs only when the
database directory is first created. After changing that file: `docker compose down -v`.

After changing a Django model:

```
docker compose run --rm web python manage.py makemigrations careplan
docker compose run --rm web python manage.py migrate
```

## Knowledge base (RAG)

Care plans are grounded in a corpus of clinical guidelines and papers: 117 Markdown files in
`data/rag/documents/`, about 1.3M tokens. The corpus is not in the repository.

The steps are numbered and run one at a time. Each prints what it did.

```
# 1. read the Markdown back into paragraphs and tables, and report what is skipped
docker compose run --rm web python -m rag.step1_parse

# 2. cut it into chunks -> data/rag/derived/chunks.jsonl
docker compose run --rm web python -m rag.step2_chunk
docker compose run --rm web python -m rag.step2_chunk S02    # inspect one document

# 3. load into Postgres and build the BM25 index  (rebuilds the table)
docker compose run --rm web python -m rag.step3_index

# 4. embeddings. Always after step 3, which clears them.
docker compose run --rm web python -m rag.step6_embed

# 5. search
docker compose run --rm web python -m rag.step4_search "monitor kidney function" --drug dapagliflozin
```

**step3_index drops and rebuilds the `chunks` table, so every embedding is lost.**
step6_embed has to run after it. Dense and hybrid search refuse to run rather than
silently fall back to BM25 alone.

Settings live outside the code: sizes and fusion constants in `rag/settings.py`, the
embedding model and retrieval budget in `config.yaml`, the drug-to-class map in
`rag/lexicon.py`.

**Why it is built this way**, what each choice cost, and the measurements behind every
number: [docs/rag-design.md](docs/rag-design.md).

### Chunking

Chunks are at most ~400 tokens with no overlap, cut on paragraph and heading
boundaries. Graded recommendations become one chunk each; tables are split
between rows with the header repeated. The rules are written out at the top of
`rag/step2_chunk.py`, and the reasoning is in
[docs/rag-design.md](docs/rag-design.md).

### Retrieval

Filter first, then rank:

1. **Filter** by drug *and* drug class. The class matters: the main SGLT2
   guideline states its rules at class level and names the individual drug three
   times in the whole document, so a filter on the name alone drops it.
2. **Rank** with one of three retrievers. `hybrid` is the default:
   - `bm25` — keyword ranking (pg_textsearch). Strong on exact terms, blind to
     paraphrase.
   - `dense` — embedding similarity (pgvector). Matches paraphrase, weaker on
     exact terms and numbers.
   - `hybrid` — both, fused with reciprocal rank fusion.

The drug name is stripped from the query text before ranking, because it is
already in the filter; `--keep-drug-name` shows the difference. Only the chunk
body is indexed for BM25, not the title and section line.

### Measuring retrieval

`rag/eval/dapagliflozin_v1.yaml` holds 36 questions with passage-level labels:
30 the corpus can answer, 6 it cannot. Labels are a paragraph id plus a verbatim
quote, so they survive a change of chunk size.

```
docker compose run --rm web python -m rag.step5_eval --check      # every label still in the corpus
docker compose run --rm web python -m rag.step5_eval --compare    # every retriever, one line each
docker compose run --rm web python -m rag.step5_eval --save "label"
docker compose run --rm web python -m rag.step5_eval --history    # change between saved runs
```

The main metric is recall@10, where hybrid retrieval reaches 0.750 on the dev
questions. Every measurement, and what the numbers are not allowed to prove, is
in [docs/rag-design.md](docs/rag-design.md).

**What this does not measure.** The labels say which passage answers a question.
They were not written or reviewed by a pharmacist, so the eval set says nothing
about whether a care plan is clinically correct, and `reviewed: false` marks
every question that still needs a human read.

### From an order to a care plan

Generation retrieves first, then calls the model:

```
order -> careplan/retrieval.py  build one query per clinical question
                                run each against Postgres, fuse, cap by tokens
      -> careplan/llm/prompts/care_plan/v5  references + patient record
      -> Claude <-> careplan/llm/tools.py   up to 8 rounds of tool calls
      -> JSON with a paragraph id after each factual claim
      -> careplan/llm/schema.py   validate; on failure send the errors back
      -> careplan/llm/render.py   plain text care plan, patient values from the order
```

Check the retrieval half without submitting a form:

```
docker compose run --rm web python -m careplan.retrieval --references
```

`TOPICS` in `careplan/retrieval.py` is one query per clinical question, each with
a condition: the contrast media query is only built when the patient is on
metformin. A full order produces 19 queries, an order with every optional field
blank produces 11. `rag/bands.py` turns one patient's eGFR into the band the
literature uses, because no guideline writes "eGFR 38".

Citations are the paragraph ids the documents carry, such as `S02:p0038`, not
chunk ids, which change whenever chunking changes. `Order.evidence` stores the
queries that ran and the passages that came back.

When nothing is retrieved — the drug is not in the corpus, or the database is
unreachable — the care plan is still generated, and both the plan and the result
page say that every clinical statement in it is unverified model knowledge.

**A citation means the model claimed a passage supports a statement. Nothing yet
verifies that the passage says it.** See [docs/rag-design.md](docs/rag-design.md).

### Tool calls

The first search is the same for every order. After it, the model decides itself what else to
look up. `careplan/llm/tools.py` defines three tools, all read-only and `strict`:

| Tool | What it does |
|---|---|
| `search_guidelines` | Runs one more search of the knowledge base, for any medicine in `rag/lexicon.py` |
| `compare_order_to_records` | Compares age, weight, eGFR, potassium and allergies on the form with the patient records. The model reads and quotes the record; the code checks the quote and compares |
| `get_lab_history` | Returns earlier results of one test for this MRN, newest first, from the `LabResult` table |

There is no form for lab results yet. Load the fictional ones for MRN 90000001 and 90000002 with:

```
docker compose exec web python manage.py loaddata demo_labs
```

Results are matched on the MRN alone, so an order with another patient's MRN gets their results.
The `EVAL` orders use MRN 00000000, which has none; do not add any, because all cases share it.

All tools requested in one answer are run, and the results go back in one message. An exception
goes back as a `tool_result` with `is_error`. After `max_tool_rounds` rounds (8, in
`config.yaml`) another request for tools ends the generation as `tool_limit`, without a care plan.

The tools do not take a patient or order id, so the model cannot ask about another patient.
`search_guidelines` is only offered when the first search found something.

**The checked quote shows that the record says it, not that the model read the right value.** It
can still pick an older value, or miss one.

### Structured output and retries

`CarePlan` in `careplan/llm/schema.py` defines the structure. It is sent to the
API as `output_config.format`, so the model is constrained to it while writing,
and the answer is validated against it again, because the API does not enforce
text length.

Age, weight, eGFR, potassium and allergies are not in the schema. They are known
from the order, so the code prints them. They are as correct as the order form:
the prompt asks the model to point out values that are missing from the order or
differ from the patient records, but it may miss some.

When validation fails, the errors are sent back and the model answers again, at
most `max_retries` times (2, in `config.yaml`). `Order.generation_status` records
the result:

| Status | Meaning |
|---|---|
| `succeeded` | A valid care plan is in `care_plan` |
| `parse_failed` | No answer passed validation; `care_plan` is empty |
| `tool_limit` | The model still asked for tools after the last allowed round; `care_plan` is empty |
| `api_failed` | The API call failed, or the model refused |
| `internal_error` | A bug, or the LLM log could not be written; `care_plan` is empty |
| `pending` | Generation did not finish, for example because the server was stopped |

`Order.attempts` keeps the raw output and the errors of every answer. Tool rounds are in the LLM call log.

**Validation checks structure only.** A care plan that passes can still be
clinically wrong.

Run the tests, with the containers up:

```
docker compose exec web python manage.py test careplan
```

## Measuring the prompt

Six fictional dapagliflozin orders with a known answer key, run once per prompt version, about
$0.75 a run. Four orders hide six problems (a value that differs from the patient records, or is
missing from the order); two are controls with nothing to report.

```
docker compose exec web python manage.py eval_prompt --case conflict-egfr   # one case, not saved
docker compose exec web python manage.py eval_prompt                        # all six, saved
docker compose exec web python manage.py eval_prompt --history              # compare saved runs
```

Baseline, prompt v4 on `claude-sonnet-5-5`, 2026-12-29:

| Metric | Script | After reading the plans |
|---|---|---|
| First answer passes schema validation | 6/6 | 6/6 |
| Hidden problems reported | 6/6 | 6/6 |
| False alarms on the controls | 2/2 | 0/2 |
| Monitoring items with a real reference id, or marked as not covered | 50/51 | 50/51 |
| Points from the FDA label covered | 35/37 | 36/37 |
| Output tokens and cost per care plan | 6,744, $0.125 | same |

A small model answers the false alarm and label questions. Three of the four faults it reported
were its own mistakes. **Read the care plan before trusting a "NO" or a false alarm.** The point v4 really missed:
one plan does not say to stop the drug before surgery.

**These numbers do not show that a care plan is clinically correct.** Six orders and one run
find large differences only. The method, the rule for switching prompts and the limits are in
[docs/careplan-design-doc.md](docs/careplan-design-doc.md), section 12.1.

The orders of a run stay in the database, named `EVAL <case>`. They cannot be deleted, because
the call log is append-only.

## LLM call log

Every LLM call is recorded, for debugging and audit, in three tables:

- **`LLMGeneration`**, one row per run: the exact system and user prompt, every query and
  candidate passage (also those cut by the token budget), the config, the JSON schema, and a
  hash of the code.
- **`LLMCall`**, one row per API call: the outcome, the full response, validation errors by
  field, requested and returned model, message id, tokens, cost, start and end time, and the
  retries the SDK made by itself.
- **`LLMToolCall`**, one row per tool call: the name, the input, the exact result or error that was
  sent back, and the start and end time.

The call row is written however the call ends, including a bug in this code. If the log
cannot be written, no care plan is shown, because it could not be audited.

The tables are append-only: a Postgres trigger rejects UPDATE and DELETE, so an order with
logs cannot be deleted either. This stops accidents, not a database owner, who can disable
the trigger. Orders from before the log have no rows.

Read the log of one order:

```
curl "http://localhost:8000/api/llm-logs?order_id=123"
```

Add `&include=content` for the prompts, the responses and the retrieval details.

Calls, tokens and cost over a period, in total and by day (UTC, both dates included):

```
curl "http://localhost:8000/api/llm-costs?start_date=2026-12-01&end_date=2026-12-31"
```

The cost of a call is fixed when it is logged, from `prices` in `config.yaml`. After switching to
a new model, add its price there; calls without one are counted in `calls_without_price` and are
missing from the cost. The small judge calls of `eval_prompt` are not in the log.

**The log holds full patient records, and `/api/llm-logs` has no authentication**, like the
order pages. Use it on your own machine, with fictional data only. A real deployment needs
logins and roles, with the log readable by admins only, plus a retention policy and a way to
delete old rows.

## MCP server

`careplan/mcp_server.py` lets another AI app, such as Claude Desktop, read this system. It has two
read-only tools:

| Tool | For |
|---|---|
| `get_care_plan(mrn)` | The newest care plan of a patient, and a list of the patient's other orders |
| `get_lab_results(mrn, test, since, limit)` | The history of one lab test, newest first |

This is separate from the tool calls above. There, the model inside this app uses the app's own
functions while it writes a care plan. Here, an AI app outside uses this system.

**What the tools return becomes part of the conversation in that app. Fictional patients only.**
There is no login: whoever can start the command can read every patient.

Connect Claude Desktop:

1. `docker compose up -d --build`. The first build after adding this is slow.
2. In Claude Desktop, open Settings > Developer > Edit Config and add `rxscribe` under
   `mcpServers`. Keep what is already in the file. Use full paths: `command -v docker` prints the
   first one.

   ```json
   {
     "mcpServers": {
       "rxscribe": {
         "command": "/usr/local/bin/docker",
         "args": ["compose", "-f", "/full/path/to/rxscribe/docker-compose.yml",
                  "exec", "-T", "web", "python", "manage.py", "mcp_server"]
       }
     }
   }
   ```

3. Quit Claude Desktop completely and open it again. The containers must be running.

Try it with the demo labs loaded:

- "How has the eGFR of patient 90000001 changed?" should call `get_lab_results`.
- "Summarize the care plan of 90000001." should call `get_care_plan`.
- "Does the care plan of 90000001 fit the latest labs?" should call both.

If the server does not appear, read `~/Library/Logs/Claude/mcp-server-rxscribe.log`. To call the
tools by hand, without an AI, use the MCP Inspector:

```
npx @modelcontextprotocol/inspector docker compose exec -T web python manage.py mcp_server
```

## Configuration and prompts

`config.yaml` sets the model, `max_tokens`, `max_retries`, `max_tool_rounds`, the token prices used for the cost in the log, and the active version of each prompt. It is read on every generation, so changes apply without a restart. Secrets stay in `.env`.

Prompts live in `careplan/llm/prompts/<name>/<version>/` as `system.txt` and `user.txt`. Variables are written as `$name`; write a literal dollar sign as `$$`.

To change a prompt:

1. Copy the current version folder, e.g. `care_plan/v5` to `care_plan/v6`, and edit the copy. Do not edit a version that has already been used.
2. Set `care_plan: v6` in `config.yaml`. Set it back to `v5` to roll back. Versions before v4 no longer match the schema in the code.
3. Run `eval_prompt` and compare it with the previous version, see [Measuring the prompt](#measuring-the-prompt).

Each order stores the version it was generated with, e.g. `v1-b083a3c2`. The suffix is a hash of the prompt files, so it changes if a version is edited in place.
