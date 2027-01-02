"""Fail-safe disk snapshot cache for the static system+tools KV prefix."""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import time
import urllib.request
from typing import Any

_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_MAX_FILES = 3


def model_signature(runtime: dict[str, Any], profile: str, ctx: int) -> str:
    parts = [profile, str(ctx), time.strftime("%Y-%m-%d")]
    for key in ("target_model", "draft_model", "server_bin"):
        p = str(runtime.get(key) or "")
        parts.append(p)
        try:
            st = os.stat(p)
            parts.append(f"{st.st_size}:{st.st_mtime_ns}")
        except OSError:
            parts.append("missing")
    return "|".join(parts)


def prefix_filename(
    mode: str,
    sys_msg: dict[str, Any],
    schemas: list[dict[str, Any]],
    reasoning_effort: str,
    runtime: dict[str, Any],
    profile: str,
    ctx: int,
) -> str:
    blob = json.dumps(
        {
            "mode": mode,
            "sys": sys_msg,
            "tools": schemas,
            "effort": reasoning_effort,
            "sig": model_signature(runtime, profile, ctx),
        },
        sort_keys=True,
        ensure_ascii=False,
    ).encode("utf-8")
    return f"pfx_{hashlib.sha256(blob).hexdigest()[:16]}.kv"


def _post_json(port: int, path: str, body: dict[str, Any], timeout_s: float) -> dict[str, Any]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with _NO_PROXY.open(req, timeout=timeout_s) as resp:
        return json.load(resp)


def _prune(kv_dir: pathlib.Path, keep: str) -> None:
    files = sorted(
        (p for p in kv_dir.glob("pfx_*.kv") if p.is_file() and not p.is_symlink()),
        key=lambda p: (p.name == keep, p.stat().st_mtime_ns),
        reverse=True,
    )
    for p in files[_MAX_FILES:]:
        if p.name == keep:
            continue
        try:
            p.unlink()
        except OSError:
            pass


def ensure_restored(
    port: int,
    kv_dir: pathlib.Path,
    filename: str,
    sys_msg: dict[str, Any],
    schemas: list[dict[str, Any]],
    reasoning_effort: str,
) -> str:
    """Restore a cached static prefix into slot 0, or warm and save it once.

    Returns 'restored', 'saved', or 'skipped'. Never raises on cache failures.
    """
    if not kv_dir.is_dir():
        return "skipped"
    target = kv_dir / filename
    if target.is_file() and not target.is_symlink():
        try:
            res = _post_json(port, "/slots/0?action=restore", {"filename": filename}, timeout_s=8.0)
            if int(res.get("n_restored") or 0) > 0:
                os.utime(target, None)
                return "restored"
        except Exception:
            # Busy slots and transient timeouts do not invalidate a good snapshot.
            return "skipped"
    try:
        _post_json(
            port,
            "/v1/chat/completions",
            {
                "model": "muse-glimmer-1.5-30b",
                "messages": [sys_msg],
                "tools": schemas,
                "tool_choice": "auto",
                "max_tokens": 1,
                "temperature": 0,
                "reasoning_budget_tokens": 0,
                "chat_template_kwargs": {"reasoning_effort": reasoning_effort},
            },
            timeout_s=90.0,
        )
        res = _post_json(port, "/slots/0?action=save", {"filename": filename}, timeout_s=8.0)
        if int(res.get("n_saved") or 0) > 0:
            _prune(kv_dir, filename)
            return "saved"
    except Exception:
        pass
    return "skipped"
