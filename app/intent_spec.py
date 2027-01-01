"""Lightweight deterministic pre-gate + contextual Mini-Spec (Intent-to-Spec) layer (Fase 8.2)."""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.request
from typing import Any

_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))

_EXPLICIT_LOCK_RE = re.compile(
    r"\b(ingen\s+cli|ingen\s+ekstra\s+filer|uden\s+cli|kun\s+én\s+funktion|kun\s+en\s+funktion|"
    r"kun\s+denne|gør\s+præcis|gor\s+praecis|no\s+cli|no\s+extra\s+files|only\s+one\s+function|"
    r"do\s+not\s+add|minimal\s+only|exact\s+spec)\b",
    re.I,
)
_EXPLICIT_FILE_RE = re.compile(r"\b[a-zA-Z0-9_-]+\.(py|cpp|c|h|js|ts|json|csv|yaml|yml|md|sql|sh)\b")
_FOLLOWUP_RE = re.compile(
    r"^(kør|run|forklar|explain|vis|show|ret|fix|tjek|check|prøv|igen|ok|ja|nej|fortsæt|continue|diff|status|stop)\b",
    re.I,
)
_FACTUAL_RE = re.compile(
    r"^(hvad\s+er|hvad\s+betyder|hvordan\s+virker|hvorfor|hvem|hvornår|what\s+is|how\s+does|why\s+is|who\s+is|define)\b",
    re.I,
)
_WORK_VERB_RE = re.compile(
    r"\b(lav|byg|skriv|opret|udarbejd|analys[eé]r|undersøg|gener[eé]r|rens|eksport[eé]r|konvert[eé]r|"
    r"refactor|optimer|plot|tegn|make|build|create|write|analy[sz]e|generate|clean|export|convert|"
    r"tokenizer|rapport|report|dashboard|pipeline|script|værktøj|app|modul|system|klasse)\b",
    re.I,
)

_ALREADY_SPECIFIED_RE = re.compile(
    r"(fejltype|tidsstempel|berørt\s+modul|uden\s+at\s+dumpe|fjern\s+dubletter|beregn\s+omsætning|"
    r"kør\s+`?python3\s+-m\s+(unittest|pytest)|find\s+og\s+fiks\s+begge)",
    re.I,
)

SPEC_SYSTEM_PROMPT = (
    "Du er en kompakt teknisk opgave-fortolker (Intent-to-Spec) til en lokal kodeassistent. "
    "Svar UDELUKKENDE med ét gyldigt JSON-objekt (ingen markdown, ingen forklaring udenom). "
    "Over-engineér ALDRIG eksplicitte brugerbegrænsninger. "
    "Skema:\n"
    '{"action":"execute","inferred_goal":"1 sætning","architecture_defaults":["2-4 konkrete branche-standarder"],'
    '"edge_cases_and_checks":["2-4 konkrete testkrav"],"explicit_constraints":["forbud/grænser fra brugeren"],'
    '"assumptions":["maks 2 korte antagelser"],"clarify_questions":[]}\n'
    'Brug kun "action":"clarify" (med 1-2 korte spørgsmål) ved reelt uforenelige valg eller destruktiv risiko.'
)


def should_infer_spec(
    prompt: str,
    *,
    mode: str = "sandbox",
    enabled: bool = True,
    has_uploads: bool = False,
) -> tuple[bool, str, str]:
    """Deterministic zero-overhead pre-gate. Returns (run_spec, effective_prompt, reason)."""
    raw = (prompt or "").strip()
    if raw.startswith("/literal "):
        return False, raw[len("/literal ") :].strip(), "literal_override"
    if raw == "/literal":
        return False, "", "literal_override"
    if raw.startswith("/spec "):
        return True, raw[len("/spec ") :].strip(), "spec_override"
    if not enabled or mode != "sandbox":
        return False, raw, "disabled_or_non_sandbox"
    if raw.startswith("/"):
        return False, raw, "slash_command"
    if len(raw) >= 260:
        return False, raw, "already_detailed"
    if _EXPLICIT_LOCK_RE.search(raw):
        return False, raw, "explicit_minimal_constraints"
    if _EXPLICIT_FILE_RE.search(raw) and re.search(r"\b(kun|only|ingen|no)\b", raw, re.I):
        return False, raw, "explicit_minimal_constraints"
    if _ALREADY_SPECIFIED_RE.search(raw):
        return False, raw, "already_specified_fields"
    if _FACTUAL_RE.search(raw) and not has_uploads and not _WORK_VERB_RE.search(raw):
        return False, raw, "factual_question"
    words = raw.split()
    if len(words) <= 5 and _FOLLOWUP_RE.search(raw) and not _WORK_VERB_RE.search(raw):
        return False, raw, "short_followup"
    if _WORK_VERB_RE.search(raw) or (has_uploads and len(raw) < 200):
        return True, raw, "underspecified_work_task"
    return False, raw, "default_passthrough"


def _extract_json_object(text: str) -> dict[str, Any] | None:
    s = (text or "").strip()
    # Strip optional thinking tags or markdown fences
    s = re.sub(r"\[Start thinking\].*?\[End thinking\]", "", s, flags=re.S).strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", s, flags=re.S)
    if fence:
        s = fence.group(1)
    start = s.find("{")
    end = s.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        obj = json.loads(s[start : end + 1])
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        return None


def _norm_str_list(val: Any, cap: int = 4, item_cap: int = 160) -> list[str]:
    if not isinstance(val, list):
        return []
    out: list[str] = []
    for item in val:
        txt = " ".join(str(item).split())[:item_cap]
        if txt:
            out.append(txt)
        if len(out) >= cap:
            break
    return out


def parse_spec_json(raw_text: str) -> dict[str, Any] | None:
    obj = _extract_json_object(raw_text)
    if obj is None:
        return None
    action = str(obj.get("action") or "execute").strip().lower()
    if action not in ("execute", "clarify"):
        action = "execute"
    goal = " ".join(str(obj.get("inferred_goal") or "").split())[:280]
    if not goal and action == "execute":
        return None
    return {
        "action": action,
        "inferred_goal": goal,
        "architecture_defaults": _norm_str_list(obj.get("architecture_defaults"), cap=4),
        "edge_cases_and_checks": _norm_str_list(obj.get("edge_cases_and_checks"), cap=4),
        "explicit_constraints": _norm_str_list(obj.get("explicit_constraints"), cap=4),
        "assumptions": _norm_str_list(obj.get("assumptions"), cap=2),
        "clarify_questions": _norm_str_list(obj.get("clarify_questions"), cap=2),
    }


def infer_mini_spec(
    llama_port: int,
    prompt: str,
    *,
    uploads: list[dict[str, Any]] | None = None,
    skill_index: str = "",
    pinned_memory: str = "",
    skill_defaults: str = "",
    timeout_s: float = 40.0,
    cancel: threading.Event | None = None,
) -> dict[str, Any] | None:
    """Short low-temp JSON spec call on the same llama-server; safely returns None on failure."""
    if cancel is not None and cancel.is_set():
        return None
    ctx_parts = [f"Brugerprompt:\n{prompt}"]
    if uploads:
        ulist = "\n".join(f"- {u.get('path')} ({u.get('size', 0)} B)" for u in uploads[:15])
        ctx_parts.append(f"Uploadede filer i /workspace:\n{ulist}")
    if skill_index:
        ctx_parts.append(f"Tilgængelige skills:\n{skill_index[:800]}")
    if skill_defaults:
        ctx_parts.append(f"Relevante kvalitets-defaults:\n{skill_defaults[:700]}")
    if pinned_memory:
        ctx_parts.append(f"Brugerens faste præferencer:\n{pinned_memory[:600]}")

    payload = {
        "model": "muse-glimmer-1.5-30b",
        "messages": [
            {"role": "system", "content": SPEC_SYSTEM_PROMPT},
            {"role": "user", "content": "\n\n".join(ctx_parts)},
        ],
        "temperature": 0.1,
        "max_tokens": 360,
        "reasoning_budget_tokens": 0,
        "response_format": {"type": "json_object"},
        "stream": False,
        "chat_template_kwargs": {"reasoning_effort": "low"},
    }
    t0 = time.monotonic()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{llama_port}/v1/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with _NO_PROXY.open(req, timeout=timeout_s) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        msg = ((data.get("choices") or [{}])[0].get("message") or {})
        raw = msg.get("content") or ""
        parsed = parse_spec_json(raw)
        if parsed is None:
            return None
        tm = data.get("timings") or {}
        usage = data.get("usage") or {}
        parsed["latency_ms"] = round((time.monotonic() - t0) * 1000.0, 1)
        parsed["spec_tokens"] = int(usage.get("total_tokens") or ((tm.get("prompt_n") or 0) + (tm.get("predicted_n") or 0)))
        return parsed
    except Exception:
        return None


def format_task_spec_block(spec: dict[str, Any]) -> str:
    """Renders compact single-turn <task_spec> block (never persisted into raw history)."""
    lines = ["<task_spec>"]
    if spec.get("inferred_goal"):
        lines.append(f"Goal: {spec['inferred_goal']}")
    if spec.get("architecture_defaults"):
        lines.append("Recommended defaults: " + "; ".join(spec["architecture_defaults"]))
    if spec.get("edge_cases_and_checks"):
        lines.append("Verify before finishing: " + "; ".join(spec["edge_cases_and_checks"]))
    if spec.get("explicit_constraints"):
        lines.append("STRICT explicit constraints (NEVER violate): " + "; ".join(spec["explicit_constraints"]))
    if spec.get("assumptions"):
        lines.append("Assumptions: " + "; ".join(spec["assumptions"]))
    lines.append("</task_spec>")
    return "\n".join(lines)
