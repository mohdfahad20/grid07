"""
utils/embeddings.py — Singleton HuggingFace embedding helper.

Uses sentence-transformers (all-MiniLM-L6-v2) — fully free, no API key needed.

Improvements:
  - Explicit device config (cpu / cuda auto-detect)
  - batch_size=32 for efficient bulk encoding
  - Empty-string guard to prevent zero-vector pollution
"""

import torch
from sentence_transformers import SentenceTransformer
from config import HF_EMBEDDING_MODEL

# Auto-select GPU if available, else CPU
DEVICE = "cuda" if torch.cuda.is_available() else "cpu"

_model: SentenceTransformer | None = None


def get_embedding_model() -> SentenceTransformer:
    """Return the (cached) SentenceTransformer model."""
    global _model
    if _model is None:
        print(f"[Embeddings] Loading '{HF_EMBEDDING_MODEL}' on {DEVICE} …")
        _model = SentenceTransformer(HF_EMBEDDING_MODEL, device=DEVICE)
        print("[Embeddings] Model ready.")
    return _model


def embed(text: str) -> list[float]:
    """
    Embed a single string → list[float].
    Returns a zero vector for empty strings (safe fallback).
    """
    if not text or not text.strip():
        dim = get_embedding_model().get_sentence_embedding_dimension()
        return [0.0] * dim
    model = get_embedding_model()
    return model.encode(
        text,
        normalize_embeddings=True,
        batch_size=32,
    ).tolist()


def embed_batch(texts: list[str]) -> list[list[float]]:
    """
    Embed a list of strings → list[list[float]].
    Uses batch_size=32 for efficient throughput.
    """
    model = get_embedding_model()
    return model.encode(
        texts,
        normalize_embeddings=True,
        batch_size=32,
    ).tolist()