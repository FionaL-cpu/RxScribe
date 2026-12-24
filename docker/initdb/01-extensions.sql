-- Runs once, when the database directory is first created.
-- To re-run it, delete the volume: docker compose down -v
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_textsearch;
