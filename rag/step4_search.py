"""Step 4: search. Filter first, then rank, with one of three retrievers.

  bm25    keyword ranking from pg_textsearch. Strong on exact words: drug names,
          "eGFR", "ketoacidosis". Blind to wording it has not seen: a query for
          "resumed after an illness" misses text that says "promptly restarted".
  dense   embedding similarity from pgvector. The opposite trade-off.
  hybrid  both, fused with reciprocal rank fusion: score = sum(1 / (RRF_K + rank)).
          RRF uses only the position of each result, so the two scores never have
          to be made comparable. This is the default.

The drug name is removed from the query text by default. It is already in the
metadata filter, and leaving it in makes BM25 favour the papers that repeat the
name most often (trials) over the guideline that states the rule at class level.
Pass --keep-drug-name to see the difference.

Run: python -m rag.step4_search "monitor kidney function" --drug dapagliflozin
     python -m rag.step4_search "..." --drug dapagliflozin --retriever bm25 --guidelines -k 10
"""

import argparse
import re
from functools import lru_cache

from .db import connect
from .embed import encode, to_sql
from .lexicon import DRUG_CLASS, normalize
from .settings import BM25_INDEX, RRF_K, SEARCH_DEPTH

# Too common to carry meaning; leaving them in would match every chunk.
STOPWORDS = set("a an and are as at be by for from in is it of on or that the this to was were when with".split())

RETRIEVERS = ("hybrid", "bm25", "dense")

SELECT = """SELECT chunk_id, doc_id, doc_type, title, section, table_group, kind,
                   paragraph_ids, row_ids, text"""

# Both branches apply the same filter. In pg_textsearch a condition like this is a
# post-filter: rows are scored, then dropped. At ~6,000 rows that costs nothing.
FILTER = """(%(drug)s::text IS NULL
             OR %(drug)s = ANY(drugs) OR %(drug_class)s = ANY(drug_classes))
            AND (NOT %(guidelines_only)s OR doc_type = 'guideline')"""

# pg_textsearch returns rows that match nothing, with a score of 0, so a plain
# LIMIT fills up with them. They would then earn fusion credit for being in the
# list at all. Scores are negative for a match, so keep only those.
MATCHED = f"(index_text <@> to_bm25query(%(terms)s, '{BM25_INDEX}')) < 0"

BM25_SQL = f"""
{SELECT}, -(index_text <@> to_bm25query(%(terms)s, '{BM25_INDEX}')) AS score
FROM chunks WHERE {FILTER} AND {MATCHED}
ORDER BY index_text <@> to_bm25query(%(terms)s, '{BM25_INDEX}')
LIMIT %(k)s"""

DENSE_SQL = f"""
{SELECT}, 1 - (embedding <=> %(vector)s::vector) AS score
FROM chunks WHERE {FILTER} AND embedding IS NOT NULL
ORDER BY embedding <=> %(vector)s::vector
LIMIT %(k)s"""

HYBRID_SQL = f"""
WITH keyword AS (
    SELECT id, row_number() OVER (ORDER BY index_text <@> to_bm25query(%(terms)s, '{BM25_INDEX}')) AS rank
    FROM chunks WHERE {FILTER} AND {MATCHED}
    ORDER BY index_text <@> to_bm25query(%(terms)s, '{BM25_INDEX}')
    LIMIT %(depth)s
), semantic AS (
    SELECT id, row_number() OVER (ORDER BY embedding <=> %(vector)s::vector) AS rank
    FROM chunks WHERE {FILTER} AND embedding IS NOT NULL
    ORDER BY embedding <=> %(vector)s::vector
    LIMIT %(depth)s
), fused AS (
    SELECT id, sum(1.0 / (%(rrf_k)s + rank)) AS score
    FROM (SELECT * FROM keyword UNION ALL SELECT * FROM semantic) AS ranked
    GROUP BY id
)
{SELECT}, fused.score
FROM fused JOIN chunks USING (id)
ORDER BY fused.score DESC, id
LIMIT %(k)s"""

FIELDS = ("chunk_id", "doc_id", "doc_type", "title", "section", "table_group", "kind",
          "paragraph_ids", "row_ids", "text", "score")


@lru_cache(maxsize=1)
def _has_embeddings(_):
    db = connect(check=False)
    try:
        return db.execute("SELECT EXISTS (SELECT 1 FROM chunks WHERE embedding IS NOT NULL)").fetchone()[0]
    finally:
        db.close()


def to_terms(query):
    """Plain words for BM25. to_bm25query does its own stemming via text_config."""
    words = re.findall(r"\w+", normalize(query))
    return " ".join(w for w in words if w.lower() not in STOPWORDS)


def search(query, drug=None, guidelines_only=False, k=5, retriever="hybrid", keep_drug_name=False):
    """Return the k best chunks as dicts, best first."""
    if retriever not in RETRIEVERS:
        raise ValueError(f"retriever must be one of {RETRIEVERS}")
    if drug:
        drug = drug.lower()
        if drug not in DRUG_CLASS:
            raise ValueError(f"{drug!r} is not in rag/lexicon.py DRUG_CLASS")
        if not keep_drug_name:
            query = re.sub(rf"\b{drug}\b", " ", query, flags=re.I).strip()

    params = {
        "terms": to_terms(query),
        # The class matters: S01, the main SGLT2 guideline, almost never names dapagliflozin.
        "drug": drug,
        "drug_class": DRUG_CLASS.get(drug),
        "guidelines_only": guidelines_only,
        "k": k,
        "depth": SEARCH_DEPTH,
        "rrf_k": RRF_K,
    }
    if retriever in ("dense", "hybrid"):
        # step3_index rebuilds the table, which clears the embeddings. Without this
        # check, dense returns nothing and hybrid quietly degrades to BM25 alone.
        if not _has_embeddings(0):
            raise SystemExit(
                f"No embeddings in the database, so {retriever} search cannot run.\n"
                "Run: python -m rag.step6_embed\n"
                "(step3_index rebuilds the chunks table, so step6_embed has to run after it.)"
            )
        params["vector"] = to_sql(encode([query], kind="query")[0])
    if retriever == "bm25" and not params["terms"]:
        return []

    sql = {"bm25": BM25_SQL, "dense": DENSE_SQL, "hybrid": HYBRID_SQL}[retriever]
    db = connect(check=False)
    try:
        rows = db.execute(sql, params).fetchall()
    except Exception as exc:  # most often: the extensions or the embeddings are missing
        connect()  # re-checks and explains if an extension is the reason
        if "embedding" in str(exc) or retriever != "bm25":
            raise SystemExit(f"{exc}\n\nIf embeddings are missing, run: python -m rag.step6_embed") from exc
        raise
    finally:
        db.close()
    return [dict(zip(FIELDS, row)) for row in rows]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("query")
    parser.add_argument("--drug")
    parser.add_argument("--retriever", choices=RETRIEVERS, default="hybrid")
    parser.add_argument("--guidelines", action="store_true")
    parser.add_argument("--keep-drug-name", action="store_true")
    parser.add_argument("-k", type=int, default=5)
    args = parser.parse_args()
    results = search(args.query, args.drug, args.guidelines, args.k, args.retriever, args.keep_drug_name)
    for n, r in enumerate(results, 1):
        print(f"\n{n}. {r['chunk_id']}  {', '.join(r['paragraph_ids'])}  "
              f"[{r['doc_type']}/{r['kind']}]  score {r['score']:.4f}")
        print(f"   {r['title'][:90]}")
        print(f"   {r['section'][:120]}")
        print("   " + r["text"][:500].replace("\n", "\n   "))
    if not results:
        print("no results")


if __name__ == "__main__":
    main()
