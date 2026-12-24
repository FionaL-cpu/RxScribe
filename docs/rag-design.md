# RAG design decisions

Why retrieval was added to RxScribe, how it is built, and what each choice cost.
Operating instructions are in the README; this file is the reasoning behind them.

Each decision is written as context, decision, what else was considered, and the
trade-off accepted. Numbers come from the eval set described in decision 11 and
are collected in one table at the end.

---

## The problem this solves

RxScribe drafts a pharmacist care plan from one order. The first real generation,
for an adalimumab order, produced four problems. One was a drug interaction that
does not exist: lisinopril reducing methotrexate clearance. The others were a
statement about steroid exposure for a patient on no steroids, advice to check a
sulfonamide excipient in a drug that contains none, and a disease activity
threshold quoted as remission when it is low disease activity.

Nothing was wrong with the prompt's wording. The model was simply asked a
clinical question with no clinical source in front of it, and it answered from
memory. A pharmacist reading that draft has to verify every line, which costs
about as much as writing the plan by hand. The tool is then worthless.

So the pain point is not writing speed. It is **verification cost**. A draft
whose every claim points at a passage in a guideline can be checked in minutes;
a fluent draft with no sources cannot be checked faster than it can be rewritten.
Retrieval exists to make the output checkable, and only incidentally to make it
more accurate.

What this does not solve: the model can still misread a passage it was given.
See "Known gaps".

---

## How it fits together

Two pipelines. The first runs when the corpus or the chunking changes; the
second runs on every order. Nothing in the first happens while a user waits.

### Building the knowledge base, offline

```mermaid
flowchart LR
    DOCS["117 Markdown documents<br/>data/rag/documents"]
    P["step1_parse<br/>paragraphs, tables, section titles"]
    C["step2_chunk<br/>5,822 chunks, about 400 tokens each"]
    I["step3_index<br/>load rows, build the BM25 index"]
    E["step6_embed<br/>one vector per chunk"]
    DB[("Postgres<br/>chunks table<br/>BM25 index, GIN on drug arrays,<br/>vector column")]

    DOCS --> P --> C --> I --> DB
    I -. "drops the table, so this must run again" .-> E
    E --> DB
```

### Generating one care plan, online

```mermaid
flowchart TD
    FORM["Order form<br/>drug, dose, diagnosis, age, weight,<br/>eGFR, potassium, allergies, current medicines"]
    BANDS["rag/bands.py<br/>eGFR 38 becomes<br/>'eGFR 30-44, stage 3b, moderate renal impairment'"]
    Q["careplan/retrieval.py<br/>one query per clinical question<br/>19 for a full order, 11 when the optional fields are blank"]
    FILTER["filter by drug AND drug class<br/>5,822 chunks down to 430"]
    KW["BM25<br/>pg_textsearch"]
    DN["dense<br/>query embedded once, pgvector"]
    RRF["fuse by rank within each query<br/>score = 1 / 60 + rank"]
    MERGE["merge across queries<br/>dedupe, add scores, cap at 20k tokens<br/>about 60-70 passages"]
    RR["cross-encoder rerank<br/>NOT BUILT"]
    REF["references block<br/>each passage introduced by its paragraph id"]
    PROMPT["prompt care_plan/v2<br/>references + patient record + grounding rules"]
    LLM["Claude, one call"]
    PLAN["care plan<br/>paragraph id after every factual claim"]
    STORE[("Order.care_plan<br/>Order.evidence: the queries that ran<br/>and the passages that came back")]
    NONE["nothing retrieved<br/>drug not in the corpus, database unreachable,<br/>or embeddings missing"]
    WARN["prompt and result page both state:<br/>unverified model knowledge, check in full"]

    FORM --> BANDS --> Q --> FILTER
    FILTER --> KW --> RRF
    FILTER --> DN --> RRF
    RRF --> MERGE --> RR --> REF --> PROMPT --> LLM --> PLAN --> STORE
    MERGE -. "empty" .-> NONE --> WARN --> PROMPT

    classDef planned stroke-dasharray: 6 4
    class RR planned
```

The reranking box is dashed because it is **not built**. It is the next piece of
retrieval work, for the reason given in decision 12: three facts that exist in
the corpus never reach the prompt because they rank between 6 and 10, and
reranking fixes that without making the path non-deterministic.

Two properties of this drawing are the design:

- **The model is called once, at the end.** It never decides what to retrieve.
  Everything to its left is deterministic, so the same order produces the same
  evidence. Decision 12 explains why.
- **The empty branch rejoins the main path rather than aborting it.** A care plan
  is still produced when retrieval returns nothing, and it says so about itself
  in its first line. Decision 10 explains why that is better than refusing.

---

## 1. Retrieve, rather than put the whole corpus in the prompt

**Context.** The course corpus is 117 Markdown documents, about 5.47M characters
and 1.3M tokens.

**Decision.** Retrieve a small set of passages per order and put only those in the
prompt.

**Alternatives.** Putting everything in the prompt is possible in principle with a
long context window, and is simpler. It was rejected for four reasons: cost per
generation; attention dilution, where the relevant paragraph competes with a
thousand irrelevant ones; no provenance, because the model cannot be asked which
part it used; and prompt versioning becomes meaningless when the prompt contains
the whole library.

**Trade-off.** Retrieval introduces a failure mode the long prompt does not have:
the right passage can be missing from the top k, and then the model answers
without it. That is what the eval set exists to measure.

**A threshold worth remembering.** The deciding number is not corpus size, it is
how much text is injected per request. Under roughly 50k tokens, put it all in
the prompt and use prompt caching. Between 50k and 200k, filter by metadata
first. Above 200k, retrieval is required. After filtering this corpus by drug
class, 430 chunks remain, about 94k tokens, and guidelines alone are 158 chunks,
about 32k tokens. A single-drug product could therefore have skipped vector
search entirely and simply injected the filtered set.

---

## 2. Postgres with pgvector and pg_textsearch

**Context.** The prototype used SQLite. Retrieval needs both keyword and vector
search over the same rows.

**Decision.** One Postgres 17 container with two extensions: `pgvector` for the
embeddings and `pg_textsearch` for BM25. Both are installed from packages in
`Dockerfile.postgres`; `pg_textsearch` is loaded with
`shared_preload_libraries` in `docker-compose.yml`.

**Alternatives.**

- *SQLite with FTS5*, which was built first and worked: one file, no server, real
  BM25. Rejected because the vector half would then need `sqlite-vec`, which is
  pre-1.0, and because keyword and vector results would live in two places.
- *Postgres with only its built-in full-text search.* Rejected after measuring:
  `ts_rank` scored recall@10 0.350 and `ts_rank_cd` 0.200, against 0.550 for
  FTS5's BM25 on the same questions. `ts_rank` is not BM25; it has no document
  length normalisation and no saturating term frequency.
- *ParadeDB's `pg_search`*, which is the better-known BM25 extension. Rejected
  because it is AGPL-3.0 and this repository is public.
- *A dedicated vector database* such as Pinecone or Chroma. Rejected as
  unnecessary at this size, and because it would split the keyword index from
  the vector index again.

**Trade-off.** A server replaces a file. `pg_textsearch` requires Postgres 17,
`shared_preload_libraries`, and a restart, so the database can no longer be
rebuilt by deleting a file. The extensions are only in the custom image, so
`docker compose down -v` is needed after changing `docker/initdb/`.

**Evidence.** Real `pg_textsearch` BM25 measured recall@10 0.650 against FTS5's
0.550 on identical questions and labels. Moving to Postgres improved retrieval
itself, not only storage.

---

## 3. Chunks of about 400 tokens, with no overlap

**Context.** The documents already carry structure: headings, paragraph ids such
as `[S01:p0001]`, and tables as pipe rows.

**Decision.** Target 1,600 characters, about 400 tokens. Cut only at paragraph
and heading boundaries. No overlap. One sentence is repeated only when a single
paragraph is longer than a whole chunk, which happened for 277 of 7,517
paragraphs.

**Why 400 and not 800.** The MedCPT article encoder, the medical embedding model
this design wants to move to, truncates at 512 tokens. A chunk above that limit
is silently cut, so part of it would never be embedded.

**Why no overlap.** Overlap exists to repair cuts made mid-sentence by a fixed
character window. Here the cuts fall on boundaries the document itself provides,
so overlap would only duplicate text, inflate the index, and spend prompt space
on repeats.

**Trade-off.** Boundary-aware chunking is more code than a fixed window, and the
rules are corpus-specific: graded recommendations become one chunk each so a
citation can point at one of them, and tables are split between rows with their
header repeated. A different corpus needs different rules.

**Evidence.** 5,822 chunks: 4,732 text, 1,031 table, 59 recommendation. Median
252 tokens, 95th percentile 430, maximum 1,691, with 16 chunks above 512. A
word-level check confirms no document loses text to chunking.

---

## 4. BM25 indexes the body only, not the title and section

**Context.** Each chunk carries a context line with its document title and
section. The dense vector is built from that line plus the body.

**Decision.** The BM25 index covers the body alone.

**What was tried.** Concatenating the context line into the indexed field, on the
reasoning that a query mentioning "monitoring" should match a section called
"Monitoring after initiation". It was implemented, measured, and reverted:
recall@10 fell from 0.750 to 0.650.

**Why it fails.** Every chunk of a document carries the same context line, so a
term in it matches hundreds of chunks equally and discriminates between none of
them. The extra text also lengthens every document, and BM25 penalises length,
which hurts short table rows most. The original justification was also wrong on
its own terms: FTS5's `bm25()` weights *separate columns*, which is not the same
as concatenating them into one.

**Trade-off.** Headings are genuinely informative and keyword search now ignores
them. If that proves costly, the fix is two BM25 indexes fused by rank, not one
concatenated field.

---

## 5. Filter by drug and drug class, and remove the drug name from the query

**Context.** The main SGLT-2 guideline in this corpus (S01) names dapagliflozin
three times in the entire document, because it states its recommendations at
class level.

**Decision.** Pre-filter on `drug = ANY(drugs) OR drug_class = ANY(drug_classes)`,
and strip the drug name from the query text, since the filter already applies it.

**Why the filter is a correctness matter, not an optimisation.** Without it, a
query about renal dose adjustment returns dose tables for other drugs, and the
model cannot tell from the passage alone that the table is about something else.

**Why the name is removed from the text.** Leaving it in makes BM25 prefer the
documents that repeat the name most often, which are the trials, over the
guideline that states the rule once at class level.

**Trade-off.** Class-level filtering widens the candidate set, so a passage about
a sibling drug can surface and be cited as if it were about this one. The
`--keep-drug-name` flag preserves the old behaviour for comparison.

**Evidence.** Removing the name is the single largest gain measured anywhere in
this pipeline: keyword recall@10 0.500 to 0.650, hybrid 0.400 to 0.750.

---

## 6. Hybrid retrieval fused with reciprocal rank fusion

**Context.** Keyword search matches exact terms such as drug names, `eGFR` and
`ketoacidosis`, and is blind to paraphrase. Dense search matches "resumed after
an illness" to "promptly restarted", and is weaker on exact terms and numbers.

**Decision.** Run both, take the first 50 from each, and fuse by rank:
`score = sum(1 / (60 + rank))`. One SQL statement with two CTEs.

**Why RRF rather than weighted scores.** BM25 scores and cosine distances are not
comparable, and normalising them requires a per-query calibration that changes
with the corpus. RRF uses only positions, so nothing needs calibrating. The
constant 60 is the value from the original paper and was not tuned here.

**Trade-off, stated plainly.** On this eval set fusion does **not** improve
coverage: hybrid and dense tie at recall@10 (0.750) and dense is ahead at
recall@20 (0.900 against 0.850). What fusion buys is ranking: MRR 0.521 against
0.428, and recall@5 0.650 against 0.600. That matters because only the top few
passages per query reach the prompt, but "hybrid improves recall" would be a
false claim here.

**Also measured.** Fusion depth 50 was compared against 10, 20 and 30, and 50 was
best. Keyword rows with a zero BM25 score are dropped before fusion, so that a
passage matching nothing cannot earn credit for appearing in the keyword list.

---

## 7. One query per clinical question, not one query per order

**Context.** RxScribe has no user question. It has a structured order. Something
has to turn one into the other.

**Decision.** `TOPICS` in `careplan/retrieval.py` holds one query per clinical
question a pharmacist would ask, each with a condition that decides whether this
order needs it. A full order produces 19 queries; an order with every optional
field blank produces 11. Each query retrieves 5 chunks, which are then
deduplicated and fused across queries.

**What was tried first.** Concatenating the diagnosis, the numbers and the
medicines into one query, as a single sentence. Measured on one order against
the labelled facts: **14%**, at 25 chunks and 6,443 tokens.

**What was tried second.** One query per care plan section, five in total:
**also 14%**, at 25 chunks and 5,475 tokens. A section is a way to organise
output, not a unit of retrieval. "Pharmacist interventions" holds contrast media,
sick-day rules, genital infection, foot care and RAS blockade, which share no
vocabulary and sit in different parts of the literature.

**What per-topic queries scored.** 15 topics at 3 chunks each: **57%**, 38 chunks,
7,799 tokens. The same 15 at 5 chunks each: **76%**, 63 chunks, 13,506 tokens.
For comparison, using the eval questions themselves as queries reaches 81% at
79 chunks and 16,834 tokens; that arm is a leaky upper bound, since the labels
were written from those questions, and the hand-written topics match it to within
five points while using fewer chunks.

**Why the topics are hand-written rather than generated by a model.** They are
stable, auditable, free, and they cannot hallucinate a topic that does not apply.
An LLM query-expansion step would add a second thing to debug before the first
one works. It remains an option for a corpus that covers many drug classes.

**Trade-off.** 19 queries mean 19 embeddings and 19 round trips per generation,
and about 13.5k input tokens, roughly four cents per care plan. The topic list is
also specific to this drug class; another class needs its own entries. And a
longer reference block is not automatically better: 63 passages give the model
more chances to attach a claim to the wrong one.

---

## 8. Patient numbers are translated into the words the literature uses

**Context.** A guideline never writes "eGFR 38". It writes "eGFR 30-44",
"stage 3b", or "moderate renal impairment".

**Decision.** `rag/bands.py` maps a measurement to the corpus vocabulary before
it enters a query: eGFR to its KDIGO band, potassium to hyperkalemia or the
upper limit of normal, age to "older adults". Plain data, no model, nothing that
can drift.

**Why this is the piece most worth writing by hand.** Neither retriever can bridge
38 to "30-44" on its own. BM25 looks for the token "38"; the embedding of a bare
number carries almost no clinical meaning. Without this mapping the dose query
matches nothing, and the gap is invisible, because the search still returns five
plausible-looking passages.

**Trade-off.** The bands are thresholds copied from the corpus, so they are a
clinical assumption living in code. They are retrieval hints only and nothing
here decides a dose, but they would need review if the corpus changed. Weight is
deliberately not banded: it changes a dose by calculation, not by matching a
phrase.

---

## 9. Citations are paragraph ids, not chunk ids

**Context.** Every retrieved passage has both a chunk id and the paragraph ids of
the document text it came from.

**Decision.** The prompt is given paragraph ids such as `S02:p0038`, and the model
is told to cite those.

**Why.** Chunk ids are an artefact of the current chunking parameters. Changing
the target size renumbers them, which would silently invalidate the citations of
every care plan already generated. Paragraph ids belong to the document.

**Trade-off.** A paragraph id is coarser than a chunk, and table rows have no
paragraph id of their own, so a synthetic one is used (`S02:p0025:t1:r31`).

---

## 10. Retrieval failure is visible, never silent

**Context.** Three ways retrieval can come back empty: the drug is not in the
corpus, the database is unreachable, or the embeddings were wiped because
`step3_index` rebuilt the table.

**Decision.** Each failure is caught, recorded in `Order.evidence.status`, and
surfaced twice: the prompt receives "No references were retrieved", with an
instruction to open the care plan by saying that every statement is unverified
model knowledge; and the result page shows the same warning above the plan.
Dense and hybrid search refuse to run at all when the embeddings are missing,
rather than returning nothing.

**Why.** Silent degradation is the most dangerous failure here. A care plan
generated with no references looks exactly like one generated with thirty, and a
reviewer who believes the output is grounded reads it less carefully than one
who knows it is not. This happened once during development: a rebuilt table left
no embeddings, hybrid search quietly became keyword-only, and the scores looked
plausible.

**Trade-off.** The application now generates a care plan it has explicitly
labelled as unverified, rather than refusing. Refusing was considered and
rejected: a refusal reads as a broken tool, and the pharmacist loses the draft
as well as the references.

---

## 11. The eval set, and what it is allowed to prove

**Context.** Every choice above needed a number, and chunk size, fusion depth and
query construction cannot be reasoned about from first principles.

**Decision.** `rag/eval/dapagliflozin_v1.yaml` holds 36 questions derived from
the four care plan sections: 30 the corpus can answer and 6 it cannot. Labels are
a paragraph id plus a verbatim quote. A question lists the separate facts its
answer needs, and each fact lists the passages that count. 24 questions are dev
and 12 are test.

**Why labels are a paragraph plus a quote, not a chunk id.** Chunk ids change
whenever chunking changes, which would mean relabelling after every experiment.
A paragraph plus a quote is checkable against the raw corpus, and
`step5_eval --check` verifies all 84 labels still resolve.

**Why each fact lists alternatives.** Guidelines state the same rule twice, once
in a summary table and once in prose. Either should count as found.

**Why recall is the main metric.** A missing contraindication cannot be recovered
later in the pipeline, while an extra passage can be left uncited. recall@10 is
the headline; MRR is reported because the top few passages are what reach the
prompt.

**What this eval set does not prove.** The labels were written alongside the
pipeline and have not been reviewed by a pharmacist; every question still carries
`reviewed: false`. The 30 answerable questions were written in the knowledge that
the corpus could answer them, so real questions would score lower. The test split
was inspected once, so it is no longer a clean hold-out. Every number here is
retrieval quality, not clinical correctness.

---

## 12. The retrieval path is deterministic, not agentic

**Context.** This pipeline always retrieves, always with the queries `TOPICS`
produces for the order, in one pass, and it never inspects its own results. An
agentic design would instead give the model a search tool and let it decide at
run time whether to search, what to search for, and whether to search again.

**Decision.** The main path stays deterministic. The gap that agentic retrieval
would genuinely close here is closed with rules instead.

**The three problems agentic RAG is usually brought in to solve, and whether they
exist here.**

1. *Retrieving for an input that needs no retrieval* — a greeting, small talk, a
   question about the interface. **Does not exist here.** The input is a
   structured order with a required drug field, not a message. Whether to
   retrieve follows from the input's type, not its content, so there is nothing
   for a router to decide. This problem returns the day a chat interface is added.
2. *One input asking several questions at once.* **Already solved, and solved
   better.** The topic list is query decomposition performed at design time
   rather than run time: measured at 14% of labelled facts for a single
   concatenated query against 76% for the topic list. A model asked to decompose
   the same order does the same job with an extra round trip, a different result
   on each run, and no knowledge that contrast media matters when the patient is
   on metformin. The set of questions a pharmacist asks about one drug class is
   enumerable, and when a set is enumerable, enumerating it beats inferring it.
3. *Poor results on the first attempt, with no second try.* **Real, and the one
   actual gap.** Three labelled facts are never retrieved by any configuration
   measured — the monitoring interval for the eGFR 30-45 band, hold times around
   iodinated contrast, and when to restart after an acute illness — although the
   passages exist in the corpus and rank between 6 and 10. The pipeline cannot
   notice this, because it does not know what it was supposed to find.

**Techniques considered, by name.**

- *Routing or retrieval gating*: the model decides whether to search. Rejected,
  and not only on cost. The failure mode is that the model decides not to search
  and then answers from memory, which is the exact behaviour this project exists
  to remove. A switch that lets the model opt out of its sources points the wrong
  way.
- *LLM query decomposition / multi-query*: superseded by the topic list above.
- *Self-RAG and Corrective RAG (CRAG)*: retrieve, have the model grade each
  passage for relevance, and on a low grade rewrite the query and retry. This is
  the published answer to problem 3. Not built, but its useful half is (below).
- *A ReAct-style tool loop*: the model calls search repeatedly until satisfied.
  Reserved for the multi-hop case described below.
- *A cross-encoder reranker*: not agentic at all. Retrieve 30 candidates per
  query instead of 5 and reorder them with a small scoring model. It targets the
  same symptom as problem 3 — the right passage sitting at rank 6 to 10 — while
  staying deterministic, cheap and measurable. This is the better next step, and
  it should be tried before any agentic loop.

**Why the main path stays deterministic.** A care plan is signed by a pharmacist.
When something is missing, the question that follows is "why did the system not
look this up", and the two designs answer it differently:

- Deterministic: "the patient is not on metformin, so the contrast media query
  was not generated." Reproducible, inspectable, and fixable in one line.
- Agentic: "the model chose not to." Not reproducible, not reviewable, and no
  guarantee the next run behaves the same.

Determinism also protects what is already built. `Order.evidence` is only worth
storing if the same order produces the same evidence, and the eval set's numbers
are only comparable between runs if the queries do not change between runs.
Run-to-run variance in which sources a clinical document cites is not a minor
cost; in this setting it is itself a defect worth reporting.

**What is built instead, for problem 3.** A coverage check after retrieval: each
topic query must return at least one passage above a score threshold, and a topic
that comes back empty or weak is retried once with a second phrasing from a short
written list. That is corrective retrieval implemented as a rule — the behaviour
of CRAG without a grader whose own accuracy would then have to be measured too.
Not yet built; it is the next piece of retrieval work after the reranker.

**What would change this decision.** The test is whether *what to retrieve next
depends on what was just retrieved*. That is multi-hop, and a template cannot
express it, because at design time there is nothing to put in the template. A
real example in this domain: "list every contraindication for this drug, then
check each one against this patient's conditions and current medicines, with a
source for each hit." The second step's queries are determined by the first
step's results. The current task is not multi-hop: everything worth retrieving is
visible in the order itself. The other conditions that would reopen this are a
chat interface, a corpus spanning many drug classes, and a topic list that grows
past the point where it can be maintained by hand.

**What the eval would have to add.** Today's metrics assume a fixed query set. An
agentic path invalidates that assumption and needs four more measurements:
routing accuracy, counting failures to retrieve separately from unnecessary
retrievals, because the first is far more harmful; LLM calls and tokens per care
plan, since cost moves from a few cents to a multiple of that; loop termination,
so that query rewriting cannot run without end; and variance, by generating from
the same order several times and comparing the evidence sets, a figure that is
currently zero by construction.

---

## Measurements

Retrieval, 20 dev questions, Postgres, all-MiniLM-L6-v2:

| retriever | recall@5 | recall@10 | recall@20 | MRR |
|---|---|---|---|---|
| keyword, question as written | 0.400 | 0.500 | 0.650 | 0.344 |
| keyword (BM25), drug name removed | 0.550 | 0.650 | 0.650 | 0.403 |
| dense | 0.600 | 0.750 | 0.900 | 0.428 |
| hybrid, RRF | 0.650 | 0.750 | 0.850 | 0.521 |

Keyword backends, same questions and labels:

| backend | recall@10 |
|---|---|
| Postgres `ts_rank_cd` | 0.200 |
| Postgres `ts_rank` | 0.350 |
| SQLite FTS5 `bm25()` | 0.550 |
| `pg_textsearch` BM25 | 0.650 |

Query construction, one order, facts found among the 21 labelled dev facts:

| approach | queries | chunks | tokens | facts |
|---|---|---|---|---|
| one concatenated query | 1 | 25 | 6,443 | 14% |
| one query per care plan section | 5 | 25 | 5,475 | 14% |
| one query per topic, 3 each | 15 | 38 | 7,799 | 57% |
| one query per topic, 5 each | 15 | 63 | 13,506 | 76% |
| eval questions as queries (leaky) | 20 | 79 | 16,834 | 81% |

Corpus and index: 117 documents, 5,822 chunks, 430 chunks after the SGLT2 class
filter. Exact nearest-neighbour search, no ANN index, because at this row count
it is both fast and perfectly accurate; an HNSW index becomes worthwhile around
a hundred thousand rows.

---

## Known gaps

**Citations are not verified.** The prompt requires an id after every factual
claim, which only constrains what the model *claims*. It can attach a real id to
a statement that passage does not support, and a reviewer trusts a cited line
more than an uncited one. Checking that the cited passage supports the sentence
is the next piece of work, and it needs its own metric.

**Corpus gaps for this drug.** Three labelled facts are not retrieved by any
query arm, including the leaky upper bound: the monitoring interval for the
eGFR 30-45 band, hold times around iodinated contrast, and when to restart after
an acute illness. The passages exist but rank below 10. Long-term monitoring
intervals, pre-surgical hold days and the FDA label are thin or absent in this
corpus.

**One drug class.** The corpus has no coverage of adalimumab, lisinopril as a
subject, or rheumatoid arthritis, so an order for those retrieves nothing and is
generated as unverified model knowledge.

**A general embedding model.** all-MiniLM-L6-v2 is small and general-purpose.
MedCPT is trained on PubMed search logs and should do better on clinical wording;
`config.yaml` holds the alternative, commented out. Changing `dimensions` means
rebuilding the index.

**Labels are unreviewed.** Until a pharmacist reads them, the numbers above
describe a pipeline measured against its own author's judgment.
