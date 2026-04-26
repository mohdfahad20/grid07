"""
phase2/content_engine.py — Autonomous Content Engine via LangGraph (Production-Grade)

LangGraph State Machine (4 nodes now):
  ┌─────────────────┐
  │  Node 1         │  LLM reads persona → decides today's topic → search query
  │  decide_search  │
  └────────┬────────┘
           │
  ┌────────▼────────┐
  │  Node 2         │  Deduplication check — if topic was recent, append "latest"
  │  deduplicate    │  (prevents bots from posting the same topic twice)
  └────────┬────────┘
           │
  ┌────────▼────────┐
  │  Node 3         │  mock_searxng_search → headlines
  │  web_search     │
  └────────┬────────┘
           │
  ┌────────▼────────┐
  │  Node 4         │  LLM drafts 280-char post → strict JSON via Pydantic
  │  draft_post     │  max_tokens=150 to prevent runaway output
  └─────────────────┘  Safe fallback if structured output fails.

Improvements:
  ✅ Deduplication node — avoids repeat topics across bot runs
  ✅ LLM failure handling — try/except + fallback_post()
  ✅ max_tokens=150 — prevents long outputs
  ✅ Structured JSON logging
"""

import sys
import os
import json
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from typing import TypedDict, Any
from langchain_groq import ChatGroq
from langchain_core.messages import SystemMessage, HumanMessage
from langchain_core.tools import tool
from langgraph.graph import StateGraph, END
from pydantic import BaseModel, Field

from config import GROQ_API_KEY, GROQ_MODEL, BOT_PERSONAS
from utils.logger import log_event


# ── LLM Client ───────────────────────────────────────────────────────────────
llm = ChatGroq(
    api_key=GROQ_API_KEY,
    model=GROQ_MODEL,
    temperature=0.7,
    max_tokens=150,       # prevents runaway long outputs
)


# ── Deduplication store ───────────────────────────────────────────────────────
# In-memory set of recently used search queries per bot.
# In production this would be Redis or a DB table.
RECENT_TOPICS: dict[str, set[str]] = {bid: set() for bid in BOT_PERSONAS}


# ── Mock Search Tool ─────────────────────────────────────────────────────────
MOCK_NEWS_DB = {
    "ai":         "OpenAI launches GPT-5 with real-time reasoning; Microsoft integrates into all Office apps.",
    "crypto":     "Bitcoin hits new all-time high of $112K amid spot ETF approvals from SEC.",
    "elon":       "Elon Musk's xAI raises $6B; Grok-3 claims to beat GPT-4 on coding benchmarks.",
    "market":     "S&P 500 surges 2.3% after Fed signals rate pause; tech leads gains.",
    "rates":      "Federal Reserve holds interest rates steady at 5.25%; inflation cools to 2.8%.",
    "trading":    "Hedge funds deploy LLM-powered algo trading bots; Renaissance Tech reports 40% YTD gains.",
    "privacy":    "EU fines Meta €1.2B for illegal data transfers; users demand open-source alternatives.",
    "tech":       "Big Tech layoffs continue — Google cuts 12,000 jobs as AI automates engineering tasks.",
    "regulation": "Congress debates AI regulation bill; Silicon Valley lobbies for self-governance.",
    "space":      "SpaceX Starship completes first successful Mars trajectory test mission.",
    "climate":    "UN report: Tech industry carbon footprint doubles in 5 years due to AI data centers.",
    "social":     "TikTok usage linked to attention disorders in new Stanford study; ban debate resurfaces.",
    "interest":   "Federal Reserve holds interest rates steady at 5.25%; inflation cools to 2.8%.",
    "stock":      "S&P 500 surges 2.3% after Fed signals rate pause; tech leads gains.",
}


@tool
def mock_searxng_search(query: str) -> str:
    """
    Mock web search. Returns hardcoded headlines matched by keyword.
    Simulates a SearXNG response.
    """
    query_lower       = query.lower()
    matched_headlines = [
        headline
        for keyword, headline in MOCK_NEWS_DB.items()
        if keyword in query_lower
    ]
    if not matched_headlines:
        matched_headlines.append(
            "Tech stocks rally as AI investment surges globally across all sectors."
        )
    result = " | ".join(matched_headlines)
    print(f"[Phase 2 | web_search] Query: '{query}'\n  → Results: {result}")
    return result


# ── LangGraph State ───────────────────────────────────────────────────────────
class ContentEngineState(TypedDict):
    bot_id:         str
    persona:        str
    search_query:   str
    search_results: str
    final_post:     dict[str, Any]


# ── Pydantic schema for structured JSON output ────────────────────────────────
class PostOutput(BaseModel):
    bot_id:       str = Field(description="The bot's unique identifier")
    topic:        str = Field(description="The topic (5-10 words)")
    post_content: str = Field(description="The post, max 280 chars, highly opinionated")


# ── Fallback post (if LLM structured output fails) ───────────────────────────
def fallback_post(state: ContentEngineState) -> dict:
    """
    Returns a safe fallback JSON post when the LLM call fails.
    Prevents the whole pipeline from crashing on a transient API error.
    """
    print(f"[Phase 2] ⚠️  Using fallback post for {state['bot_id']}")
    return {
        "bot_id":       state["bot_id"],
        "topic":        "Fallback — LLM unavailable",
        "post_content": f"[{state['bot_id']}] Could not generate post. Retry later.",
    }


# ── Node 1: Decide Search ─────────────────────────────────────────────────────
def decide_search(state: ContentEngineState) -> ContentEngineState:
    """LLM picks today's topic → outputs a 3-6 word search query."""
    print(f"\n[Phase 2 | Node 1 - decide_search] Bot: {state['bot_id']}")
    messages = [
        SystemMessage(content=(
            f"You are {state['persona']}\n\n"
            "Task: Decide what topic to post about today based on your personality. "
            "Respond with ONLY a short search query (3-6 words). No explanation."
        )),
        HumanMessage(content="What do you want to search for today?"),
    ]
    try:
        response = llm.invoke(messages)
        query    = response.content.strip().strip('"')
    except Exception as e:
        print(f"[Phase 2] decide_search error: {e} — using fallback query")
        query = "latest technology news today"

    print(f"  → Search query: '{query}'")
    return {**state, "search_query": query}


# ── Node 2: Deduplicate ───────────────────────────────────────────────────────
def deduplicate(state: ContentEngineState) -> ContentEngineState:
    """
    Check if this bot already posted about this topic recently.
    If yes, append ' latest' to force a fresh angle.
    Then register the query as used.
    """
    bot_id = state["bot_id"]
    query  = state["search_query"]

    if query.lower() in {t.lower() for t in RECENT_TOPICS.get(bot_id, set())}:
        query = query + " latest"
        print(f"[Phase 2 | Node 2 - deduplicate] Duplicate detected → '{query}'")
    else:
        print(f"[Phase 2 | Node 2 - deduplicate] Query is fresh → '{query}'")

    RECENT_TOPICS.setdefault(bot_id, set()).add(query.lower())
    return {**state, "search_query": query}


# ── Node 3: Web Search ────────────────────────────────────────────────────────
def web_search(state: ContentEngineState) -> ContentEngineState:
    """Runs mock_searxng_search with the (deduplicated) query."""
    results = mock_searxng_search.invoke({"query": state["search_query"]})
    return {**state, "search_results": results}


# ── Node 4: Draft Post ────────────────────────────────────────────────────────
def draft_post(state: ContentEngineState) -> ContentEngineState:
    """
    LLM drafts a 280-char opinionated post.
    Uses structured output (Pydantic). Falls back gracefully on failure.
    """
    print(f"\n[Phase 2 | Node 4 - draft_post] Generating …")
    structured_llm = llm.with_structured_output(PostOutput)

    messages = [
        SystemMessage(content=(
            f"You are a social media bot with this persona:\n{state['persona']}\n\n"
            f"Bot ID: {state['bot_id']}\n\n"
            "Rules:\n"
            "- Opinionated, punchy, in-character.\n"
            "- MUST be under 280 characters.\n"
            "- No hashtags. Provocative but not hateful.\n"
            "- Fill bot_id, topic, post_content."
        )),
        HumanMessage(content=(
            f"Context:\n{state['search_results']}\n\nWrite your post."
        )),
    ]

    try:
        output: PostOutput = structured_llm.invoke(messages)
        post_dict = output.model_dump()
        # Enforce 280-char hard cap regardless of what the LLM returns
        if len(post_dict["post_content"]) > 280:
            post_dict["post_content"] = post_dict["post_content"][:277] + "..."
    except Exception as e:
        print(f"[Phase 2] draft_post error: {e}")
        post_dict = fallback_post(state)

    print(f"  → bot_id:       {post_dict['bot_id']}")
    print(f"  → topic:        {post_dict['topic']}")
    print(f"  → post_content: {post_dict['post_content']}")
    print(f"  → char count:   {len(post_dict['post_content'])}")

    log_event("phase2", "generate_post",
              bot_id=state["bot_id"],
              search_query=state["search_query"],
              output=post_dict)
    return {**state, "final_post": post_dict}


# ── Build LangGraph (4 nodes) ─────────────────────────────────────────────────
def build_content_graph() -> Any:
    graph = StateGraph(ContentEngineState)

    graph.add_node("decide_search", decide_search)
    graph.add_node("deduplicate",   deduplicate)
    graph.add_node("web_search",    web_search)
    graph.add_node("draft_post",    draft_post)

    graph.set_entry_point("decide_search")
    graph.add_edge("decide_search", "deduplicate")
    graph.add_edge("deduplicate",   "web_search")
    graph.add_edge("web_search",    "draft_post")
    graph.add_edge("draft_post",    END)

    return graph.compile()


def run_content_engine(bot_id: str) -> dict:
    """Run the full 4-node LangGraph pipeline. Returns final JSON post."""
    if bot_id not in BOT_PERSONAS:
        raise ValueError(f"Unknown bot_id: {bot_id}")

    app = build_content_graph()
    initial_state: ContentEngineState = {
        "bot_id":         bot_id,
        "persona":        BOT_PERSONAS[bot_id]["description"],
        "search_query":   "",
        "search_results": "",
        "final_post":     {},
    }
    final_state = app.invoke(initial_state)
    return final_state["final_post"]


# ── Quick demo ────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    for bot_id in ["bot_a", "bot_b", "bot_c"]:
        print(f"\n{'='*60}\nRunning: {BOT_PERSONAS[bot_id]['name']}\n{'='*60}")
        result = run_content_engine(bot_id)
        print(f"\n[Phase 2] Final JSON:\n{json.dumps(result, indent=2)}")