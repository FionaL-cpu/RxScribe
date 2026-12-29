"""All the numbers, paths and connection details of the knowledge base, in one place."""

import os
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
DOCUMENTS_DIR = ROOT / "data" / "rag" / "documents"  # input, never modified
DERIVED_DIR = ROOT / "data" / "rag" / "derived"  # output, safe to delete and rebuild
CHUNKS_FILE = DERIVED_DIR / "chunks.jsonl"

# Sizes are in characters. English text is roughly 4 characters per token.
CHARS_PER_TOKEN = 4
# The LLM's tokenizer makes more tokens of the same text. Measured on one order with
# claude-sonnet-5-5: 85,412 characters were billed as 35,238 tokens. That count includes
# the JSON schema, so this overestimates slightly. LLMCall.input_tokens has the real count.
LLM_CHARS_PER_TOKEN = 2.4
TARGET_CHARS = 1600  # ~400 tokens: stop adding paragraphs once a chunk is this big
OVERLAP_SENTENCES = 1  # used only when one long paragraph has to be cut

# Set by docker compose. Outside the container, point it at localhost.
DATABASE_URL = os.environ.get("DATABASE_URL", "")

BM25_INDEX = "chunks_bm25_idx"  # pg_textsearch index, named so queries can refer to it
RRF_K = 60  # the constant in reciprocal rank fusion: score = sum(1 / (k + rank))
SEARCH_DEPTH = 50  # how many results each retriever contributes before fusion


def _config():
    return yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))


def embedding_config():
    """The embedding model, read from config.yaml so it can be changed without code."""
    return _config()["embedding"]


def retrieval_config():
    """How much evidence one care plan may gather. Also from config.yaml."""
    return _config()["retrieval"]
