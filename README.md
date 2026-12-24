# RxScribe

Minimal prototype: a Django form takes patient and order info, calls the Claude API synchronously, and shows a pharmacist care plan (Problem list / Goals / Pharmacist interventions / Monitoring plan).

> **Fictional data only.** Never enter real patient information (PHI).

This build intentionally has no auth, validation, duplicate checks, queues or tests. It exists to observe LLM output quality and hallucinations.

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
embedding model in `config.yaml`, the drug-to-class map in `rag/lexicon.py`. The chunking
rules are written out at the top of `rag/step2_chunk.py`.

### Chunking

Chunks are at most ~400 tokens and have no overlap. Documents already carry headings and
paragraph IDs such as `[S01:p0050]`, so chunks are cut at paragraph and heading boundaries,
never mid-sentence; overlap exists to repair mid-sentence cuts, so it is not needed here and
would only waste room in the results. One sentence is repeated in the single case where a
paragraph is longer than a whole chunk (277 of 7,517 paragraphs). Graded recommendations
become one chunk each so a citation can point at one of them. Tables are split between rows
with the header repeated.

### Retrieval

Filter first, then rank:

1. **Filter** by drug *and* drug class. The class matters: the main SGLT2 guideline (S01)
   names dapagliflozin three times in the whole document, because it states its rules at
   class level. A filter on the drug name alone drops it.
2. **Rank** with one of three retrievers. `hybrid` is the default:
   - `bm25` — keyword ranking (pg_textsearch). Strong on exact terms: drug names, `eGFR`,
     `ketoacidosis`. Blind to paraphrase.
   - `dense` — embedding similarity (pgvector). Matches "resumed after an illness" to
     "promptly restarted"; weaker on exact terms and numbers.
   - `hybrid` — both, fused with reciprocal rank fusion, `score = sum(1 / (60 + rank))`.
     RRF uses only positions, so the two scores never have to be made comparable. It is one
     SQL statement with two CTEs.

The drug name is removed from the query text before ranking, because it is already in the
filter. Leaving it in makes BM25 favour the papers that repeat the name most often (trials)
over the guideline that states the rule once at class level. `--keep-drug-name` shows the
difference.

Only the chunk body is indexed for BM25, not the title and section line. Putting them in the
same field was tried and cost 0.10 recall@10: the same words then appear in every chunk of a
document, which lengthens it (BM25 penalises length) and matches query words in places that
do not tell chunks apart. Dense search does embed the context line with the text.

### Measuring retrieval

`rag/eval/dapagliflozin_v1.yaml` holds 36 questions derived from the four care plan sections:
30 that the corpus can answer and 6 that it cannot. Labels are a paragraph ID plus a verbatim
quote, not a chunk ID, so they survive a change of chunk size. A question lists the separate
facts its answer needs, and each fact lists the passages that count, because guidelines state
the same rule twice, once in a summary table and once in prose.

```
docker compose run --rm web python -m rag.step5_eval --check      # every label still in the corpus
docker compose run --rm web python -m rag.step5_eval --compare    # every retriever, one line each
docker compose run --rm web python -m rag.step5_eval --save "label"
docker compose run --rm web python -m rag.step5_eval --history    # change between saved runs
```

The main metric is recall@10: of the facts an answer needs, how many are in the first ten
results. Recall is the one that matters here, because a missing contraindication cannot be
recovered later, while an extra passage can be left uncited. Saved runs accumulate in
`rag/eval/results.jsonl`.

The questions are split into dev and test; only dev is used while tuning.

Measured on the 20 dev questions, Postgres, all-MiniLM-L6-v2 embeddings:

| retriever | recall@5 | recall@10 | recall@20 | MRR |
|---|---|---|---|---|
| keyword, raw query | 0.400 | 0.500 | 0.650 | 0.344 |
| keyword (BM25) | 0.550 | 0.650 | 0.650 | 0.403 |
| dense | 0.600 | 0.750 | 0.900 | 0.428 |
| **hybrid (default)** | **0.650** | **0.750** | **0.850** | **0.521** |

The first row is a keyword search over the question as written. The second row is the
same search after the drug name is dropped from the query text, which is the single
largest gain in the table; the rest comes from adding embeddings and fusing the two.

Hybrid and dense tie at recall@10 and dense is ahead at recall@20, so the case for
fusion here is ranking rather than coverage: hybrid puts the right passage higher
(MRR 0.521 against 0.428), which is what matters when only the top few chunks are put
in the prompt.


**What this does not measure.** The labels say which passage answers a question. They were
not written or reviewed by a pharmacist, so the eval set says nothing about whether a care
plan is clinically correct, and `reviewed: false` marks every question that still needs a
human read. The 30 answerable questions were also written in the knowledge that the corpus
could answer them, so real questions would score lower. The 6 unanswerable ones are not
scored; they exist to test whether generation admits that there is no evidence.

## Configuration and prompts

`config.yaml` sets the model, `max_tokens` and the active version of each prompt. It is read on every generation, so changes apply without a restart. Secrets stay in `.env`.

Prompts live in `careplan/llm/prompts/<name>/<version>/` as `system.txt` and `user.txt`. Variables are written as `$name`; write a literal dollar sign as `$$`.

To change a prompt:

1. Copy the current version folder, e.g. `care_plan/v1` to `care_plan/v2`, and edit the copy. Do not edit a version that has already been used.
2. Set `care_plan: v2` in `config.yaml`. Set it back to `v1` to roll back.

Each order stores the version it was generated with, e.g. `v1-b083a3c2`. The suffix is a hash of the prompt files, so it changes if a version is edited in place.
