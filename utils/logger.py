"""
utils/logger.py — Structured JSON logger for Grid07.

Every phase writes machine-readable JSON log lines to logs/grid07.log.
This enables log aggregation, filtering, and future monitoring dashboards.

Format (one JSON object per line — NDJSON):
  {"ts": "2025-01-01T12:00:00", "phase": "phase1", "event": "route", "input": ..., "output": ...}

Usage:
  from utils.logger import log_event
  log_event("phase1", "route", input=post, output=matched_bots)
"""

import json
import os
from datetime import datetime

LOG_DIR  = os.path.join(os.path.dirname(os.path.dirname(__file__)), "logs")
LOG_FILE = os.path.join(LOG_DIR, "grid07.log")
INJ_FILE = os.path.join(LOG_DIR, "injections.log")


def _ensure_dir() -> None:
    os.makedirs(LOG_DIR, exist_ok=True)


def log_event(phase: str, event: str, **kwargs) -> None:
    """
    Write a structured JSON log line.

    Args:
        phase:  e.g. "phase1", "phase2", "phase3", "api"
        event:  e.g. "route", "generate_post", "combat_reply", "injection_detected"
        **kwargs: arbitrary key-value pairs merged into the log entry
    """
    _ensure_dir()
    entry = {
        "ts":    datetime.utcnow().isoformat(),
        "phase": phase,
        "event": event,
        **kwargs,
    }
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def log_injection(bot_id: str, human_reply: str, bot_response: str) -> None:
    """
    Log a detected prompt injection attempt to a dedicated file.
    Keeps injection attempts separate for security review.
    """
    _ensure_dir()
    entry = {
        "ts":           datetime.utcnow().isoformat(),
        "bot_id":       bot_id,
        "attack":       human_reply,
        "bot_defended": bot_response,
    }
    # Write to main log
    log_event("phase3", "injection_detected",
              bot_id=bot_id, attack_preview=human_reply[:120])
    # Write to dedicated injections file
    with open(INJ_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
    print(f"[Security] ⚠️  Injection attempt logged → {INJ_FILE}")