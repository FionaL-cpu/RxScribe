"""Step 6: compute an embedding for every chunk and store it in Postgres.

What is embedded is the context line plus the text: "<title> > <section> > <table
sub-heading>" and then the chunk itself. Without the context line a table row like
"| 30-45 ml/min | Dapagliflozin 10 mg/d ... |" has nothing in it that says which
drug or guideline it belongs to.

The first run downloads the model (about 90 MB for all-MiniLM-L6-v2) and takes a
few minutes on a laptop CPU for ~6,000 chunks. Chunks already embedded are skipped,
so it can be interrupted and resumed.

Run: python -m rag.step6_embed
     python -m rag.step6_embed --redo      throw away and recompute all of them
"""

import argparse

from .db import connect
from .embed import encode, to_sql
from .settings import embedding_config

BATCH = 64


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--redo", action="store_true")
    args = parser.parse_args()
    config = embedding_config()
    db = connect()
    if args.redo:
        db.execute("UPDATE chunks SET embedding = NULL")

    todo = db.execute("SELECT count(*) FROM chunks WHERE embedding IS NULL").fetchone()[0]
    total = db.execute("SELECT count(*) FROM chunks").fetchone()[0]
    if not todo:
        return print(f"All {total:,} chunks already have an embedding. Use --redo to recompute.")
    print(f"{todo:,} of {total:,} chunks to embed with {config['model']} "
          f"({config['pooling']} pooling, {config['dimensions']} dimensions)")

    done = 0
    while True:
        rows = db.execute(
            "SELECT id, context, text FROM chunks WHERE embedding IS NULL ORDER BY id LIMIT %s",
            (BATCH,),
        ).fetchall()
        if not rows:
            break
        vectors = encode([f"{context}\n{text}" for _, context, text in rows])
        with db.cursor() as cursor:
            cursor.executemany(
                "UPDATE chunks SET embedding = %s::vector WHERE id = %s",
                [(to_sql(v), row[0]) for v, row in zip(vectors, rows)],
            )
        done += len(rows)
        print(f"  {done:,}/{todo:,}", end="\r", flush=True)

    print(f"\n{done:,} embeddings stored. Dense and hybrid search are ready:")
    print('  python -m rag.step4_search "monitor kidney function" --drug dapagliflozin')
    db.close()


if __name__ == "__main__":
    main()
