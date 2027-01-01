"""Compact log triage helper for codebase-refactor skill."""
from __future__ import annotations

import re
from typing import Any


def scan_log_anomalies(text: str, max_hits: int = 20) -> list[dict[str, Any]]:
    rx = re.compile(r"\b(ERROR|CRITICAL|FATAL|EXCEPTION|TRACEBACK|OVERRUN|PANIC)\b", re.I)
    hits: list[dict[str, Any]] = []
    for idx, line in enumerate(text.splitlines(), 1):
        if rx.search(line):
            hits.append({"line": idx, "text": line[:260]})
            if len(hits) >= max_hits:
                break
    return hits
