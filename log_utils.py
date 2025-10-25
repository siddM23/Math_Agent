"""Shared logging configuration utilities."""

from __future__ import annotations

import logging
from typing import Iterable

LOG_FILE = "math_agent.log"
TRANSCRIPT_FILE = "llm_transcripts.jsonl"
_FMT = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")


def _base_filename(handler: logging.Handler) -> str:
    return getattr(handler, "baseFilename", "") or ""


def configure_logging() -> None:
    """Ensure root + transcript loggers have exactly one handler each."""
    root = logging.getLogger()
    existing_files = [_base_filename(h) for h in root.handlers if _base_filename(h)]
    if LOG_FILE not in existing_files:
        file_handler = logging.FileHandler(LOG_FILE)
        file_handler.setFormatter(_FMT)
        root.addHandler(file_handler)

    has_stream = any(isinstance(h, logging.StreamHandler) for h in root.handlers)
    if not has_stream:
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(_FMT)
        root.addHandler(stream_handler)

    if root.level > logging.INFO or root.level == logging.NOTSET:
        root.setLevel(logging.INFO)

    transcript_logger = logging.getLogger("transcript")
    transcript_logger.setLevel(logging.INFO)
    transcript_files: Iterable[str] = [
        _base_filename(h) for h in transcript_logger.handlers if _base_filename(h)
    ]
    if TRANSCRIPT_FILE not in transcript_files:
        handler = logging.FileHandler(TRANSCRIPT_FILE, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(message)s"))
        transcript_logger.addHandler(handler)
