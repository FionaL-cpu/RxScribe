"""Step 3: load the chunks into Postgres and build the BM25 index.

One table, `chunks`, holds everything:
  - the verbatim text, which is what the LLM is shown and what citations point at
  - index_text, the cleaned copy that is searched
  - drugs / drug_classes / conditions as arrays, used to filter before ranking
  - embedding, filled in later by step6_embed

Two indexes do the searching:
  - USING bm25(index_text)  from pg_textsearch, real BM25 ranking
  - none for the vector    pgvector searches exactly by default, which at ~6,000
                           rows takes about 30 ms and has perfect recall. An ANN
                           index (HNSW/IVFFlat) would only trade recall for speed.

The table is dropped and rebuilt, so it can never drift from chunks.jsonl.

Run: python -m rag.step3_index          (after step2_chunk)
"""

import json

from .db import connect
from .settings import BM25_INDEX, CHUNKS_FILE, embedding_config

SCHEMA = """
DROP TABLE IF EXISTS chunks;
CREATE TABLE chunks (
    id            integer PRIMARY KEY,
    chunk_id      text NOT NULL UNIQUE,
    doc_id        text NOT NULL,
    doc_type      text NOT NULL,      -- guideline | study | review | correction
    title         text NOT NULL,
    section       text NOT NULL,
    table_group   text NOT NULL,
    kind          text NOT NULL,      -- text | table | recommendation
    paragraph_ids text[] NOT NULL,    -- e.g. {S01:p0050}
    row_ids       text[] NOT NULL,    -- e.g. {S02:p0025:t1:r31}
    drugs         text[] NOT NULL,
    drug_classes  text[] NOT NULL,
    conditions    text[] NOT NULL,
    text          text NOT NULL,      -- verbatim
    context       text NOT NULL,      -- title > section > table sub-heading
    index_text    text NOT NULL,      -- searched: citation digits removed, spelling normalized
    embedding     vector(DIMENSIONS)  -- NULL until step6_embed runs
);
-- Only the body is indexed, not the context line. Adding the title and section to
-- the same field was tried and cost 0.10 recall@10: the same words then appear in
-- every chunk of a document, which both lengthens it (BM25 penalises length) and
-- matches query words in places that do not discriminate between chunks. The
-- context still reaches dense search, which embeds it with the text.
-- text_config names a Postgres text search configuration; 'english' gives us
-- stemming ("monitoring" matches "monitor") and stop-word removal.
CREATE INDEX BM25_INDEX ON chunks USING bm25(index_text) WITH (text_config = 'english');
-- Filtering happens before ranking, so these two get their own indexes.
CREATE INDEX chunks_drugs_idx ON chunks USING gin(drugs);
CREATE INDEX chunks_classes_idx ON chunks USING gin(drug_classes);
"""

COLUMNS = ("id", "chunk_id", "doc_id", "doc_type", "title", "section", "table_group", "kind",
           "paragraph_ids", "row_ids", "drugs", "drug_classes", "conditions", "text",
           "context", "index_text")


def main():
    if not CHUNKS_FILE.exists():
        raise SystemExit("Run python -m rag.step2_chunk first.")
    config = embedding_config()
    db = connect()
    # Plain replace, not str.format: the comments above contain braces.
    schema = SCHEMA.replace("DIMENSIONS", str(config["dimensions"])).replace("BM25_INDEX", BM25_INDEX)
    db.execute(schema)

    rows = []
    with CHUNKS_FILE.open(encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            c = json.loads(line)
            rows.append(tuple([n] + [c[name] for name in COLUMNS[1:]]))
    placeholders = ", ".join(["%s"] * len(COLUMNS))
    with db.cursor() as cursor:
        cursor.executemany(f"INSERT INTO chunks ({', '.join(COLUMNS)}) VALUES ({placeholders})", rows)

    print(f"{len(rows):,} chunks loaded, embedding vector({config['dimensions']}).\n")
    print("The table was rebuilt, so every embedding is gone. Dense and hybrid search\n"
          "will refuse to run until you rebuild them:\n"
          "    python -m rag.step6_embed\n")
    print("tags:")
    for kind in ("drugs", "drug_classes", "conditions"):
        for value, count in db.execute(
            f"SELECT unnest({kind}) AS value, count(*) FROM chunks GROUP BY 1 ORDER BY 2 DESC"
        ):
            print(f"  {kind:<13} {value:<18} {count:>5}")
    db.close()


if __name__ == "__main__":
    main()
