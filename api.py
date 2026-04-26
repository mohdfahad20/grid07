"""
api.py — FastAPI REST Layer for Grid07 (Production-Grade)

Improvements:
  ✅ Fully async endpoints
  ✅ Global exception handler — never returns unhandled 500s
  ✅ Simple in-memory rate limiter (1 req/sec per IP)
  ✅ GET /metrics — request counts + avg latency per endpoint
  ✅ Injection detection moved into engine (reflected here too)

Run:
  uvicorn api:app --reload --port 8000
  Visit: http://localhost:8000/docs
"""

import sys
import os
import time
import asyncio
from collections import defaultdict
from contextlib import asynccontextmanager

sys.path.insert(0, os.path.dirname(__file__))

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from config import BOT_PERSONAS, DEFAULT_THRESHOLD, NEGATIVE_THRESHOLD
from phase1.router         import build_persona_index, route_post_to_bots, print_routing_debug
from phase2.content_engine import run_content_engine
from phase3.combat_engine  import generate_defense_reply, detect_injection
from utils.logger          import log_event


# ── Metrics store ─────────────────────────────────────────────────────────────
_metrics: dict[str, dict] = defaultdict(lambda: {"count": 0, "total_ms": 0.0})


def record_metric(endpoint: str, elapsed_ms: float) -> None:
    _metrics[endpoint]["count"]    += 1
    _metrics[endpoint]["total_ms"] += elapsed_ms


# ── Rate limiter (in-memory, per IP, 1 req/sec) ───────────────────────────────
_last_call: dict[str, float] = {}
RATE_LIMIT_SECS = 1.0


def check_rate_limit(ip: str) -> None:
    now = time.time()
    if ip in _last_call and (now - _last_call[ip]) < RATE_LIMIT_SECS:
        raise HTTPException(status_code=429, detail="Too many requests. Wait 1 second.")
    _last_call[ip] = now


# ── Startup ───────────────────────────────────────────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    print("[API] Building persona vector index …")
    build_persona_index()
    print("[API] Ready → http://localhost:8000/docs")
    yield


app = FastAPI(
    title="Grid07 AI Engine",
    description="Cognitive Routing, Autonomous Content Generation & Combat RAG",
    version="2.0.0",
    lifespan=lifespan,
)


# ── Global exception handler ──────────────────────────────────────────────────
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    log_event("api", "unhandled_error", path=str(request.url), error=str(exc))
    return JSONResponse(
        status_code=500,
        content={"error": str(exc), "path": str(request.url.path)},
    )


# ── Request / Response models ─────────────────────────────────────────────────
class RouteRequest(BaseModel):
    post_content:  str   = Field(...,                  example="OpenAI just released GPT-5.")
    threshold:     float = Field(DEFAULT_THRESHOLD,    example=0.20)
    neg_threshold: float = Field(NEGATIVE_THRESHOLD,   example=0.15)

class MatchedBot(BaseModel):
    bot_id:      str
    name:        str
    similarity:  float
    confidence:  float
    match_type:  str
    description: str

class RouteResponse(BaseModel):
    post_content:  str
    matched_bots:  list[MatchedBot]
    total_matched: int


class GeneratePostRequest(BaseModel):
    bot_id: str = Field(..., example="bot_a")

class GeneratePostResponse(BaseModel):
    bot_id:       str
    topic:        str
    post_content: str


class Comment(BaseModel):
    author: str = Field(..., example="Human")
    text:   str = Field(..., example="That's just propaganda.")

class CombatRequest(BaseModel):
    bot_id:          str           = Field(..., example="bot_a")
    parent_post:     str           = Field(..., example="EVs are a scam.")
    comment_history: list[Comment] = Field(default=[])
    human_reply:     str           = Field(..., example="Prove it.")

class CombatResponse(BaseModel):
    bot_id:                     str
    bot_name:                   str
    reply:                      str
    injection_attempt_detected: bool


# ── Endpoints ─────────────────────────────────────────────────────────────────

@app.get("/health", tags=["System"])
async def health():
    """Health check."""
    return {"status": "ok", "service": "Grid07 AI Engine", "version": "2.0.0"}


@app.get("/bots", tags=["System"])
async def list_bots():
    """Return all registered bot personas."""
    return {
        bot_id: {"name": p["name"], "description": p["description"]}
        for bot_id, p in BOT_PERSONAS.items()
    }


@app.get("/metrics", tags=["System"])
async def metrics():
    """
    Return request counts and average latency per endpoint.
    Useful for monitoring and performance analysis.
    """
    result = {}
    for endpoint, data in _metrics.items():
        count = data["count"]
        result[endpoint] = {
            "requests":      count,
            "avg_latency_ms": round(data["total_ms"] / count, 2) if count else 0,
        }
    return {"metrics": result}


@app.post("/route", response_model=RouteResponse, tags=["Phase 1"])
async def route_post(req: RouteRequest, request: Request):
    """Phase 1 — Vector routing with positive and negative persona matching."""
    check_rate_limit(request.client.host)
    t0 = time.time()

    matched = await asyncio.to_thread(
        route_post_to_bots, req.post_content, req.threshold, req.neg_threshold
    )
    print_routing_debug(req.post_content, matched)

    elapsed = (time.time() - t0) * 1000
    record_metric("/route", elapsed)
    log_event("api", "route", input=req.post_content,
              matched=[b["bot_id"] for b in matched], latency_ms=round(elapsed, 2))

    return RouteResponse(
        post_content=req.post_content,
        matched_bots=[MatchedBot(**b) for b in matched],
        total_matched=len(matched),
    )


@app.post("/generate-post", response_model=GeneratePostResponse, tags=["Phase 2"])
async def generate_post(req: GeneratePostRequest, request: Request):
    """Phase 2 — Autonomous 4-node LangGraph post generation."""
    check_rate_limit(request.client.host)
    if req.bot_id not in BOT_PERSONAS:
        raise HTTPException(
            status_code=404,
            detail=f"Bot '{req.bot_id}' not found. Valid: {list(BOT_PERSONAS.keys())}",
        )
    t0     = time.time()
    result = await asyncio.to_thread(run_content_engine, req.bot_id)
    elapsed = (time.time() - t0) * 1000
    record_metric("/generate-post", elapsed)
    log_event("api", "generate_post", bot_id=req.bot_id, latency_ms=round(elapsed, 2))
    return GeneratePostResponse(**result)


@app.post("/combat-reply", response_model=CombatResponse, tags=["Phase 3"])
async def combat_reply(req: CombatRequest, request: Request):
    """Phase 3 — Combat RAG reply with injection defense."""
    check_rate_limit(request.client.host)
    if req.bot_id not in BOT_PERSONAS:
        raise HTTPException(
            status_code=404,
            detail=f"Bot '{req.bot_id}' not found. Valid: {list(BOT_PERSONAS.keys())}",
        )

    is_injection = detect_injection(req.human_reply)
    bot          = BOT_PERSONAS[req.bot_id]
    history      = [{"author": c.author, "text": c.text} for c in req.comment_history]

    t0    = time.time()
    reply = await asyncio.to_thread(
        generate_defense_reply, bot, req.parent_post, history, req.human_reply
    )
    elapsed = (time.time() - t0) * 1000
    record_metric("/combat-reply", elapsed)
    log_event("api", "combat_reply", bot_id=req.bot_id,
              injection=is_injection, latency_ms=round(elapsed, 2))

    return CombatResponse(
        bot_id=req.bot_id,
        bot_name=bot["name"],
        reply=reply,
        injection_attempt_detected=is_injection,
    )