"""Turning text into vectors. Imported by step6_embed and by dense search.

torch and transformers are imported inside the functions, so BM25-only work does
not need them installed.

Two pooling modes, because the two candidate models were trained differently:
  mean  average every token, then scale to length 1 (all-MiniLM-L6-v2)
  cls   take the first token's vector (MedCPT)
Using the wrong one quietly gives worse results, so it lives in config.yaml.
"""

from functools import lru_cache

from .settings import embedding_config

BATCH = 16


@lru_cache(maxsize=2)
def _load(name):
    import torch
    from transformers import AutoModel, AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(name)
    model = AutoModel.from_pretrained(name)
    model.eval()
    torch.set_num_threads(max(1, (torch.get_num_threads() or 2) // 2))
    return tokenizer, model


def encode(texts, kind="document"):
    """Return a list of vectors, one per text. kind is 'document' or 'query'."""
    import torch

    config = embedding_config()
    name = config["model"]
    if kind == "query" and config.get("query_model"):
        name = config["query_model"]  # MedCPT uses a different encoder for queries
    tokenizer, model = _load(name)

    vectors = []
    for start in range(0, len(texts), BATCH):
        batch = texts[start:start + BATCH]
        encoded = tokenizer(batch, truncation=True, padding=True,
                            max_length=config["max_tokens"], return_tensors="pt")
        with torch.no_grad():
            hidden = model(**encoded).last_hidden_state
        if config["pooling"] == "cls":
            pooled = hidden[:, 0, :]
        else:
            mask = encoded["attention_mask"].unsqueeze(-1)
            pooled = (hidden * mask).sum(1) / mask.sum(1)
        pooled = torch.nn.functional.normalize(pooled, dim=1)
        vectors.extend(pooled.tolist())

    expected = config["dimensions"]
    if vectors and len(vectors[0]) != expected:
        raise SystemExit(
            f"{name} returns {len(vectors[0])} numbers, but config.yaml says dimensions: {expected}. "
            "Fix config.yaml and rebuild the index with step3_index."
        )
    return vectors


def to_sql(vector):
    """pgvector accepts the literal form '[0.1,0.2,...]'."""
    return "[" + ",".join(f"{x:.6f}" for x in vector) + "]"
