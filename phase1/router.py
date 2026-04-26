"""
phase1/router.py — Vector-Based Persona Matching (Production-Grade)

Bug fixes in this version:
  🐛 TOP_K = 2 was silently dropping bots ranked 3rd before threshold check.
     Fixed: TOP_K = len(BOT_PERSONAS) — always retrieve all bots, then filter.
  🐛 No auto-index guard — querying empty ChromaDB returned nothing with no error.
     Fixed: _ensure_index() auto-builds if collection is empty.

Architecture:
  _pos_collection  — one vector per bot (their positive persona)
  _neg_collection  — one vector PER opposition topic per bot
                     IDs: "bot_a_neg_0", "bot_a_neg_1", ...
                     metadata["bot_id"] maps back to the parent bot
"""

import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import chromadb
from chromadb.config import Settings

from config import BOT_PERSONAS, DEFAULT_THRESHOLD, NEGATIVE_THRESHOLD
from utils.embeddings import embed, embed_batch
from utils.logger import log_event

# ── TOP_K: always retrieve ALL bots ──────────────────────────────────────────
# With only 3 bots, setting TOP_K=2 silently dropped the 3rd candidate BEFORE
# the threshold check. With a small fixed bot set, full retrieval is correct —
# threshold filtering happens AFTER we have all scores, not before.
TOP_K = len(BOT_PERSONAS)

# ── ChromaDB in-memory client ─────────────────────────────────────────────────
_client = chromadb.Client(Settings(anonymized_telemetry=False))

_pos_collection = _client.get_or_create_collection(
    name="bot_personas_positive",
    metadata={"hnsw:space": "cosine"},
)
_neg_collection = _client.get_or_create_collection(
    name="bot_personas_negative",
    metadata={"hnsw:space": "cosine"},
)


def _ensure_index() -> None:
    """
    Auto-build the persona index if the positive collection is empty.
    Protects against querying an uninitialized ChromaDB — e.g. when the
    FastAPI server restarts or route_post_to_bots() is called before
    build_persona_index() explicitly.
    """
    if _pos_collection.count() == 0:
        print("[Phase 1] ⚠  Collection empty — auto-building index…")
        build_persona_index()


def build_persona_index() -> None:
    """
    Embed all bot personas and upsert into ChromaDB.

    Positive collection: one vector per bot (their full persona description).
    Negative collection: one vector PER opposition topic per bot.
      - IDs like "bot_a_neg_0", "bot_a_neg_1"
      - metadata["bot_id"] = "bot_a" for reverse lookup
    """
    pos_ids, pos_docs, pos_metas = [], [], []
    neg_ids, neg_docs, neg_metas = [], [], []

    for bot_id, persona in BOT_PERSONAS.items():
        pos_ids.append(bot_id)
        pos_docs.append(persona["description"])
        pos_metas.append({"bot_id": bot_id, "name": persona["name"]})

        for i, topic in enumerate(persona.get("opposition_topics", [])):
            neg_ids.append(f"{bot_id}_neg_{i}")
            neg_docs.append(topic)
            neg_metas.append({"bot_id": bot_id, "name": persona["name"]})

    pos_embeddings = embed_batch(pos_docs)
    neg_embeddings = embed_batch(neg_docs) if neg_docs else []

    _pos_collection.upsert(ids=pos_ids, embeddings=pos_embeddings,
                           documents=pos_docs, metadatas=pos_metas)
    if neg_docs:
        _neg_collection.upsert(ids=neg_ids, embeddings=neg_embeddings,
                               documents=neg_docs, metadatas=neg_metas)

    print(f"[Phase 1] Index built → {len(pos_ids)} positive + {len(neg_ids)} negative vectors.")


# ── Pure data function ────────────────────────────────────────────────────────
def route_post_to_bots(
    post_content:  str,
    threshold:     float = DEFAULT_THRESHOLD,
    neg_threshold: float = NEGATIVE_THRESHOLD,
) -> list[dict]:
    """
    Embed post → retrieve ALL bots → threshold filter → return matches.

    Returns pure data — no printing. Call print_routing_debug() separately.

    Returns:
        List of dicts:
          bot_id, name, similarity, match_type ("agrees"|"opposes"),
          confidence (pos_sim - neg_sim), description
    """
    # Guard: empty post
    if not post_content or not post_content.strip():
        log_event("phase1", "route", input="", output=[], warning="empty post")
        return []

    # Guard: auto-build if index missing
    _ensure_index()

    post_vector = embed(post_content)
    n_bots      = _pos_collection.count()

    # ChromaDB requires n_results <= collection size.
    # We always want ALL bots returned so threshold filtering sees every candidate.
    # Clamp to n_bots as a safety guard (shouldn't differ from TOP_K in practice).
    top_k = max(1, min(TOP_K, n_bots))

    # ── Positive query — retrieve ALL bots ───────────────────────────────────
    pos_results = _pos_collection.query(
        query_embeddings=[post_vector],
        n_results=top_k,
        include=["distances", "metadatas", "documents"],
    )

    # ── Negative query — retrieve all negative vectors, group by bot ─────────
    n_neg = _neg_collection.count()
    if n_neg > 0:
        neg_results = _neg_collection.query(
            query_embeddings=[post_vector],
            n_results=n_neg,      # retrieve ALL negative vectors
            include=["distances", "metadatas", "documents"],
        )
    else:
        neg_results = {"ids": [[]], "distances": [[]], "metadatas": [[]], "documents": [[]]}

    # Build neg_map: bot_id → best similarity across all its negative vectors
    neg_map: dict[str, float] = {}
    for dist, meta in zip(neg_results["distances"][0], neg_results["metadatas"][0]):
        bid = meta["bot_id"]
        sim = round(1.0 - dist, 4)
        if bid not in neg_map or sim > neg_map[bid]:
            neg_map[bid] = sim

    # Build pos_map: bot_id → (similarity, name, doc)
    pos_map: dict[str, tuple[float, str, str]] = {}
    for bot_id, dist, meta, doc in zip(
        pos_results["ids"][0], pos_results["distances"][0],
        pos_results["metadatas"][0], pos_results["documents"][0],
    ):
        pos_map[bot_id] = (round(1.0 - dist, 4), meta["name"], doc)

    # ── Score every bot and apply thresholds ──────────────────────────────────
    matched_bots: list[dict] = []
    seen_ids:     set[str]   = set()

    for bot_id in BOT_PERSONAS:
        pos_sim    = pos_map.get(bot_id, (0.0, "", ""))[0]
        neg_sim    = neg_map.get(bot_id, 0.0)
        name       = pos_map.get(bot_id, (0, BOT_PERSONAS[bot_id]["name"], ""))[1]
        confidence = round(pos_sim - neg_sim, 4)

        if pos_sim >= threshold and bot_id not in seen_ids:
            matched_bots.append({
                "bot_id":      bot_id,
                "name":        name or BOT_PERSONAS[bot_id]["name"],
                "similarity":  pos_sim,
                "match_type":  "agrees",
                "confidence":  confidence,
                "description": BOT_PERSONAS[bot_id]["description"],
            })
            seen_ids.add(bot_id)
        elif neg_sim >= neg_threshold and bot_id not in seen_ids:
            matched_bots.append({
                "bot_id":      bot_id,
                "name":        BOT_PERSONAS[bot_id]["name"],
                "similarity":  neg_sim,
                "match_type":  "opposes",
                "confidence":  confidence,
                "description": BOT_PERSONAS[bot_id]["description"],
            })
            seen_ids.add(bot_id)

    log_event("phase1", "route",
              input=post_content,
              output=[{"bot_id": b["bot_id"], "match_type": b["match_type"],
                       "confidence": b["confidence"]} for b in matched_bots])
    return matched_bots


# ── Display (separated from business logic) ───────────────────────────────────
def print_routing_debug(post_content: str, matched_bots: list[dict]) -> None:
    """Pretty-print routing results. Separate from route_post_to_bots()."""
    print(f"\n[Phase 1] Routing: \"{post_content[:75]}\"")
    print(f"{'Bot':<20} {'Pos Sim':>9} {'Confidence':>11} {'Match':>12}")
    print("-" * 58)
    seen = {b["bot_id"] for b in matched_bots}
    for b in matched_bots:
        tag = "agrees ✅" if b["match_type"] == "agrees" else "opposes 🔥"
        print(f"{b['name']:<20} {b['similarity']:>9.4f} {b['confidence']:>11.4f} {tag:>12}")
    for bot_id, persona in BOT_PERSONAS.items():
        if bot_id not in seen:
            print(f"{persona['name']:<20} {'—':>9} {'—':>11} {'no match ❌':>12}")
    print(f"\n  → {len(matched_bots)} bot(s) matched.")


# ── Quick demo ────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    build_persona_index()

    test_posts = [
        "OpenAI just released a new model that might replace junior developers.",
        "The Fed just raised interest rates again — markets are in freefall.",
        "Big tech companies are harvesting your data and selling it to governments.",
        "AI regulation bill passes Senate — strict limits on LLM deployments.",
        "",
    ]

    for post in test_posts:
        matched = route_post_to_bots(post)
        print_routing_debug(post or "(empty)", matched)
        print()