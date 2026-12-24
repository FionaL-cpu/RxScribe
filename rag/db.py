"""One place that opens a Postgres connection and checks the extensions are there."""

import psycopg

from .settings import DATABASE_URL

REQUIRED = {
    "vector": "pgvector, for the embedding column and distance operators",
    "pg_textsearch": "BM25 ranking; Postgres' own ts_rank is not BM25",
}


def connect(check=True):
    if not DATABASE_URL:
        raise SystemExit(
            "DATABASE_URL is not set. Inside docker compose it is set for you; "
            "outside, run e.g.\n"
            "  DATABASE_URL=postgresql://rxscribe:PASSWORD@localhost:5432/rxscribe python -m rag.step4_search ..."
        )
    db = psycopg.connect(DATABASE_URL, autocommit=True)
    if check:
        installed = {r[0] for r in db.execute("SELECT extname FROM pg_extension")}
        missing = [f"  {name}: {why}" for name, why in REQUIRED.items() if name not in installed]
        if missing:
            raise SystemExit(
                "These Postgres extensions are missing:\n"
                + "\n".join(missing)
                + "\n\nThey are created by docker/initdb/01-extensions.sql, which only runs when the\n"
                "database is first created. To re-run it: docker compose down -v && docker compose up"
            )
    return db
