"""Exact /tokenize counting, Python pre-distillation, streaming cancellable compaction, and anti-loop guards."""
from __future__ import annotations

import http.client
import json
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable

_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

SUMMARY_SYSTEM_PROMPT = (
    "Du er en skarp, teknisk opsummeringsmotor til en lokal kode- og arbejdsassistent. "
    "Skriv et tæt, faktuelt resumé på dansk uden fyldord. "
    "KASÉR døde blindgyder, gentagne ls/søgeforsøg, fejlræsonnementer og rå log-fyld. "
    "BEHOLD kun: mål/brugerkrav, verificerede konklusioner, tekniske beslutninger, "
    "relevante filstier & resultater, reelle blokeringer (fx manglende værktøj) og næste konkrete skridt. "
    "Opfind aldrig noget. Skriv IKKE [Start thinking]-blokke."
)

SUMMARY_SECTIONS_SPEC = (
    "Brug præcis disse fem korte Markdown-sektioner (hold hele resuméet under ~500 tokens og afslut alle 5 sektioner helt):\n"
    "## Mål & brugerkrav\n"
    "## Verificerede konklusioner & beslutninger\n"
    "## Relevante filer, stier & nøgleændringer\n"
    "## Reelle fejl & blokeringer\n"
    "## Næste konkrete skridt"
)

_THINK_TAG_RE = re.compile(r"\[Start thinking\].*?\[End thinking\]", re.S)
_SALIENT_LINE_RE = re.compile(
    r"(error|fail|exception|traceback|missing|not found|cannot|can't|denied|timed_out|"
    r"saved|mean|label|result|assert|pass|ok\b|warning|missing|installed|version|output)",
    re.I,
)


def fallback_estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, (len(text) + 2) // 3)


def server_is_sleeping_or_down(llama_port: int, timeout_s: float = 0.6) -> bool:
    """Checks GET /props (bypass_sleep=true). Never wakes a sleeping server."""
    try:
        with _NO_PROXY_OPENER.open(f"http://127.0.0.1:{llama_port}/props", timeout=timeout_s) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8"))
                return bool(data.get("is_sleeping") is True)
            return False
    except urllib.error.HTTPError as e:
        # 404/405 (e.g. minimal mock server without /props) -> assume awake.
        return e.code >= 500
    except Exception:
        return True


def count_text_tokens(
    text: str, llama_port: int, timeout_s: float = 2.5, *, allow_wake: bool = False
) -> tuple[int, bool]:
    if not text:
        return 0, True
    if not allow_wake and server_is_sleeping_or_down(llama_port, timeout_s=min(0.6, timeout_s)):
        return fallback_estimate_tokens(text), False
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{llama_port}/tokenize",
            data=json.dumps({"content": text, "add_special": False}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with _NO_PROXY_OPENER.open(req, timeout=timeout_s) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            toks = data.get("tokens")
            if isinstance(toks, list):
                return len(toks), True
    except Exception:
        pass
    return fallback_estimate_tokens(text), False


def _message_text_for_count(msg: dict[str, Any]) -> str:
    # Historical reasoning_content is NEVER sent back to llama-server, so exclude it completely.
    parts = [msg.get("content") or ""]
    if msg.get("tool_calls"):
        parts.append(json.dumps(msg["tool_calls"], ensure_ascii=False))
    if msg.get("tool_name"):
        parts.append(str(msg["tool_name"]))
    return "\n".join(p for p in parts if p)


def get_message_tokens(db: Any, llama_port: int, msg: dict[str, Any], *, use_server: bool = True) -> tuple[int, bool]:
    cached = msg.get("token_count")
    if isinstance(cached, int) and cached >= 0:
        return cached, True
    txt = _message_text_for_count(msg)
    if use_server:
        cnt, exact = count_text_tokens(txt, llama_port)
        if exact and msg.get("id"):
            try:
                db.set_message_token_count(int(msg["id"]), cnt + 8)
            except Exception:
                pass
        return cnt + 8, exact
    return fallback_estimate_tokens(txt) + 8, False


def format_compaction_message(summary_text: str) -> str:
    return (
        "[Tidligere samtale-resumé — brug disse konklusioner som historik fra før komprimeringspunktet]\n\n"
        + summary_text.strip()
    )


def estimate_context_usage(
    db: Any,
    llama_port: int,
    chat: dict[str, Any],
    system_prompt: str,
    *,
    tools_overhead_tokens: int = 0,
    use_server: bool = True,
) -> dict[str, Any]:
    msgs = chat.get("messages") or []
    comps = chat.get("compactions") or []
    latest_comp = comps[-1] if comps else db.get_latest_compaction(chat["id"])
    cut_id = int(latest_comp["compacted_up_to_message_id"]) if latest_comp else 0
    active_msgs = [m for m in msgs if int(m.get("id") or 0) > cut_id]

    all_exact = True
    sys_tok, ex = count_text_tokens(system_prompt, llama_port) if use_server else (fallback_estimate_tokens(system_prompt), False)
    all_exact = all_exact and ex
    comp_tok = 0
    if latest_comp:
        ctext = format_compaction_message(latest_comp["summary_text"])
        comp_tok, ex = count_text_tokens(ctext, llama_port) if use_server else (fallback_estimate_tokens(ctext), False)
        comp_tok += 8
        all_exact = all_exact and ex

    msg_toks = 0
    for m in active_msgs:
        t, ex = get_message_tokens(db, llama_port, m, use_server=use_server)
        msg_toks += t
        all_exact = all_exact and ex

    total = sys_tok + comp_tok + msg_toks + tools_overhead_tokens
    return {
        "total_tokens": total,
        "system_tokens": sys_tok,
        "compaction_tokens": comp_tok,
        "messages_tokens": msg_toks,
        "tools_tokens": tools_overhead_tokens,
        "active_message_count": len(active_msgs),
        "total_message_count": chat.get("total_message_count", len(msgs)),
        "compacted_up_to_message_id": cut_id,
        "exact": all_exact,
        "latest_compaction": latest_comp,
    }


def _group_atomic_units(msgs: list[dict[str, Any]], by_turn: bool = True) -> list[list[dict[str, Any]]]:
    if not msgs:
        return []
    units: list[list[dict[str, Any]]] = []
    if by_turn:
        cur: list[dict[str, Any]] = []
        for m in msgs:
            if m.get("role") == "user" and cur:
                units.append(cur)
                cur = [m]
            else:
                cur.append(m)
        if cur:
            units.append(cur)
        return units

    i, n = 0, len(msgs)
    while i < n:
        m = msgs[i]
        if m.get("role") == "assistant" and m.get("tool_calls"):
            step = [m]
            i += 1
            while i < n and msgs[i].get("role") == "tool":
                step.append(msgs[i])
                i += 1
            units.append(step)
        else:
            units.append([m])
            i += 1
    return units


def find_safe_compaction_cut(
    msgs: list[dict[str, Any]],
    keep_recent_turns: int = 2,
    *,
    max_tail_tokens: int | None = None,
    msg_token_fn: Callable[[dict[str, Any]], int] | None = None,
    force_aggressive: bool = False,
) -> tuple[int, list[dict[str, Any]], list[dict[str, Any]]]:
    """Token-budgeted atomic cut. NEVER splits an assistant(tool_calls) / tool(result) pair."""
    if not msgs:
        return 0, [], []

    tok_of = msg_token_fn or (lambda m: fallback_estimate_tokens(_message_text_for_count(m)) + 8)
    unit_toks = lambda u: sum(tok_of(m) for m in u)

    turns = _group_atomic_units(msgs, by_turn=True)
    keep_n = max(1, int(keep_recent_turns))

    if max_tail_tokens is not None and max_tail_tokens > 0:
        kept_units: list[list[dict[str, Any]]] = []
        used = 0
        for u in reversed(turns):
            ut = unit_toks(u)
            if len(kept_units) >= keep_n:
                break
            if kept_units and (used + ut > max_tail_tokens):
                break
            if not kept_units and ut > max_tail_tokens:
                break
            kept_units.insert(0, u)
            used += ut

        if kept_units and len(kept_units) < len(turns):
            compact_units = turns[: len(turns) - len(kept_units)]
        else:
            steps = _group_atomic_units(msgs, by_turn=False)
            kept_steps: list[list[dict[str, Any]]] = []
            used_s = 0
            for u in reversed(steps):
                ut = unit_toks(u)
                if kept_steps and (used_s + ut > max_tail_tokens):
                    break
                if not kept_steps and ut > max_tail_tokens:
                    kept_steps = []
                    break
                kept_steps.insert(0, u)
                used_s += ut
            if len(kept_steps) < len(steps):
                compact_units = steps[: len(steps) - len(kept_steps)]
                kept_units = kept_steps
            else:
                return 0, [], msgs
    else:
        if len(turns) > keep_n:
            compact_units, kept_units = turns[:-keep_n], turns[-keep_n:]
        elif force_aggressive and len(turns) >= 2:
            compact_units, kept_units = turns[:-1], turns[-1:]
        else:
            steps = _group_atomic_units(msgs, by_turn=False)
            keep_steps = 1 if force_aggressive else min(2, max(1, len(steps) - 1))
            if len(steps) <= keep_steps:
                return 0, [], msgs
            compact_units, kept_units = steps[:-keep_steps], steps[-keep_steps:]

    to_compact = [m for u in compact_units for m in u]
    kept = [m for u in kept_units for m in u]
    if not to_compact:
        return 0, [], msgs
    while kept and kept[0].get("role") == "tool":
        to_compact.append(kept.pop(0))
    return int(to_compact[-1]["id"]), to_compact, kept


def _compact_text(text: str, max_chars: int) -> str:
    s = (text or "").strip()
    if len(s) <= max_chars:
        return s
    head = int(max_chars * 0.55)
    tail = max(80, max_chars - head)
    return f"{s[:head]}\n... [forkortet {len(s) - head - tail} tegn] ...\n{s[-tail:]}"


def _distill_salient_output(text: str, max_chars: int = 550) -> str:
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if not lines:
        return ""
    joined = "\n".join(lines)
    if len(joined) <= max_chars:
        return joined
    selected: list[str] = []
    seen: set[str] = set()
    for ln in lines[:3] + [ln for ln in lines[3:-5] if _SALIENT_LINE_RE.search(ln)][:8] + lines[-5:]:
        if ln not in seen:
            seen.add(ln)
            selected.append(ln[:180])
    return _compact_text("\n".join(selected), max_chars)


def _distill_tool_call(tc: dict[str, Any]) -> str:
    fn = tc.get("function") or {}
    name = str(fn.get("name") or "tool")
    raw_args = fn.get("arguments") or ""
    args: dict[str, Any] = {}
    if isinstance(raw_args, str):
        try:
            parsed = json.loads(raw_args)
            if isinstance(parsed, dict):
                args = parsed
        except Exception:
            return f"{name}({raw_args[:120]})"
    elif isinstance(raw_args, dict):
        args = raw_args
    if name == "write_file":
        c = str(args.get("content") or "")
        return f"write_file(path={args.get('path')!r}, {len(c)} B, {c.count(chr(10)) + 1} linjer)"
    if name == "apply_patch":
        return f"apply_patch(path={args.get('path')!r})"
    if name == "run_command":
        cmd = " ".join(str(args.get("command") or "").split())
        return f"run_command({cmd[:140]!r})"
    if name in ("read_file", "list_dir", "export_file"):
        return f"{name}(path={args.get('path')!r})"
    if name == "create_zip":
        return f"create_zip(scope={args.get('scope')!r}, zip_name={args.get('zip_name')!r})"
    return f"{name}({json.dumps(args, ensure_ascii=False)[:120]})"


def _distill_tool_result(tool_name: str, raw_content: str) -> str:
    s = (raw_content or "").strip()
    if not s:
        return "(tomt resultat)"
    try:
        obj = json.loads(s)
    except Exception:
        return _distill_salient_output(s, max_chars=550)
    if not isinstance(obj, dict):
        return _compact_text(s, 450)
    if obj.get("error"):
        return f"FEJL: {_compact_text(str(obj['error']), 350)}"
    if tool_name in ("write_file", "apply_patch", "export_file", "create_zip"):
        keys = {k: obj[k] for k in ("path", "action", "status", "bytes", "lines", "member_count") if k in obj}
        return json.dumps(keys or obj, ensure_ascii=False)[:300]
    if tool_name == "list_dir":
        entries = obj.get("entries") or []
        names = [str(e.get("name")) for e in entries[:15]]
        extra = f" (+{len(entries) - 15})" if len(entries) > 15 else ""
        return f"dir={obj.get('path')!r}: {', '.join(names)}{extra}"
    if tool_name == "run_command":
        parts = [f"rc={obj.get('returncode')}"]
        if obj.get("timed_out"):
            parts.append("TIMED_OUT")
        out_d = _distill_salient_output(str(obj.get("stdout") or ""), max_chars=420)
        err_d = _distill_salient_output(str(obj.get("stderr") or ""), max_chars=260)
        if out_d:
            parts.append("stdout: " + out_d)
        if err_d:
            parts.append("stderr: " + err_d)
        return " | ".join(parts)
    if "content" in obj:
        return f"path={obj.get('path')!r} size={obj.get('size')}: " + _distill_salient_output(str(obj.get("content") or ""), max_chars=380)
    return _compact_text(json.dumps(obj, ensure_ascii=False), 480)


def distill_messages_for_summary(msgs: list[dict[str, Any]]) -> str:
    """Fast CPU pre-distiller: shrinks 14K-tok raw tool/log histories into ~1.5-2.5K dense tokens in <2 ms."""
    lines: list[str] = []
    for m in msgs:
        role = m.get("role", "unknown")
        if role == "user":
            txt = _compact_text(m.get("content") or "", 1400)
            lines.append(f"[BRUGER]\n{txt}")
        elif role == "assistant":
            parts: list[str] = []
            ct = (m.get("content") or "").strip()
            if ct:
                parts.append(_compact_text(ct, 700))
            if m.get("tool_calls"):
                sigs = [_distill_tool_call(tc) for tc in m["tool_calls"]]
                parts.append("Kaldte: " + "; ".join(sigs))
            if parts:
                lines.append("[ASSISTENT]\n" + "\n".join(parts))
        elif role == "tool":
            tname = str(m.get("tool_name") or "tool")
            lines.append(f"[TOOL:{tname}] " + _distill_tool_result(tname, m.get("content") or ""))
    return "\n\n".join(lines)


def _strip_thinking(text: str) -> str:
    cleaned = _THINK_TAG_RE.sub("", text or "")
    cleaned = cleaned.replace("[Start thinking]", "").replace("[End thinking]", "")
    return cleaned.strip()


def _call_llama_summary(
    llama_port: int,
    prompt_text: str,
    *,
    max_tokens: int = 800,
    timeout_s: float = 300.0,
    cancel: threading.Event | None = None,
    status_cb: Callable[[str], None] | None = None,
    conn_cb: Callable[[http.client.HTTPConnection | None], None] | None = None,
) -> str:
    """Streaming, cancellable compaction call with realistic timeout (never falsely aborts at 120 s)."""
    payload = {
        "model": "muse-glimmer-1.5-30b",
        "messages": [
            {"role": "system", "content": SUMMARY_SYSTEM_PROMPT},
            {"role": "user", "content": prompt_text},
        ],
        "temperature": 0.0,
        "max_tokens": max_tokens,
        "stream": True,
        "chat_template_kwargs": {"reasoning_effort": "low"},
    }
    conn = http.client.HTTPConnection("127.0.0.1", llama_port, timeout=timeout_s)
    if conn_cb:
        conn_cb(conn)
    think_buf: list[str] = []
    content_buf: list[str] = []
    last_cb = 0.0
    try:
        if cancel and cancel.is_set():
            raise RuntimeError("Compaction cancelled")
        conn.request(
            "POST",
            "/v1/chat/completions",
            body=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        resp = conn.getresponse()
        if resp.status != 200:
            raw = resp.read().decode("utf-8", errors="replace")[:500]
            raise RuntimeError(f"Compaction llama-server HTTP {resp.status}: {raw}")
        while True:
            if cancel and cancel.is_set():
                raise RuntimeError("Compaction cancelled")
            raw_line = resp.readline()
            if not raw_line:
                break
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line.startswith("data:"):
                continue
            data_s = line[5:].strip()
            if data_s == "[DONE]":
                break
            try:
                chunk = json.loads(data_s)
            except json.JSONDecodeError:
                continue
            choices = chunk.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            rc = delta.get("reasoning_content")
            ct = delta.get("content")
            if rc:
                think_buf.append(rc)
            if ct:
                content_buf.append(ct)
            now = time.monotonic()
            if status_cb and (now - last_cb) >= 0.6:
                last_cb = now
                n_chars = sum(len(x) for x in content_buf)
                if n_chars > 0:
                    status_cb(f"Skriver resumé… (~{(n_chars + 2) // 3} tok)")
                elif think_buf:
                    status_cb("Sorterer kontekst og konklusioner…")
        content = _strip_thinking("".join(content_buf))
        if not content:
            raise RuntimeError("Empty summary returned by model")
        return content
    finally:
        if conn_cb:
            conn_cb(None)
        try:
            conn.close()
        except Exception:
            pass


def _split_text_chunks(text: str, max_chunk_chars: int) -> list[str]:
    if len(text) <= max_chunk_chars:
        return [text]
    chunks: list[str] = []
    pos = 0
    while pos < len(text):
        end = min(len(text), pos + max_chunk_chars)
        if end < len(text):
            split_at = text.rfind("\n\n", pos + max_chunk_chars // 2, end)
            if split_at != -1:
                end = split_at
        chunks.append(text[pos:end].strip())
        pos = end
    return [c for c in chunks if c]


def run_compaction(
    db: Any,
    llama_port: int,
    chat_id: str,
    *,
    physical_ctx: int,
    active_max_ctx: int | None = None,
    system_prompt: str,
    tools_overhead_tokens: int = 0,
    custom_instructions: str = "",
    paused_thinking: str = "",
    paused_content: str = "",
    plan_markdown: str = "",
    include_all: bool = False,
    force_aggressive: bool = False,
    is_auto: bool = False,
    status_cb: Callable[[str], None] | None = None,
    cancel: threading.Event | None = None,
    conn_cb: Callable[[http.client.HTTPConnection | None], None] | None = None,
) -> dict[str, Any]:
    """
    Fast, loop-proof rolling compaction:
    1) Pre-distills raw logs/tool args on CPU (14K tok -> ~2K tok digest in <2 ms).
    2) Streams the summary call with cancel support and timeout=300 s.
    3) Cuts cleanly at atomic tool-step boundaries (<= 20% tail budget) and escalates
       to include_all=True if reduction < 25% or tokens_after > 45%.
    """
    chat = db.get_chat(chat_id, include_messages=True)
    if not chat:
        raise ValueError("Chat not found")

    msgs = chat.get("messages") or []
    prev_comp = db.get_latest_compaction(chat_id)
    prev_cut = int(prev_comp["compacted_up_to_message_id"]) if prev_comp else 0
    prev_summary = _strip_thinking((prev_comp["summary_text"] or "") if prev_comp else "")

    pending_msgs = [m for m in msgs if int(m["id"]) > prev_cut]
    if not pending_msgs:
        return {"skipped": True, "reason": "Ingen nye beskeder at komprimere."}

    eff_max = min(int(active_max_ctx or chat.get("max_context_tokens") or physical_ctx), physical_ctx)
    max_tail_tokens = max(250, int(eff_max * 0.20))
    target_after_tokens = int(eff_max * 0.45)

    def _msg_tok(m: dict[str, Any]) -> int:
        return get_message_tokens(db, llama_port, m, use_server=True)[0]

    keep_recent = int(chat.get("keep_recent_turns") or 2)
    before_info = estimate_context_usage(
        db, llama_port, chat, system_prompt,
        tools_overhead_tokens=tools_overhead_tokens, use_server=True,
    )
    tokens_before = int(before_info["total_tokens"])

    def _summarize_slice(to_compact: list[dict[str, Any]], kept: list[dict[str, Any]]) -> tuple[str, int, int]:
        # Automatic tool turns need an inexpensive checkpoint, not a second
        # model conversation. Manual summaries and interrupted prose keep the LLM.
        if (is_auto and chat.get("mode") == "sandbox" and not paused_thinking
                and not paused_content and not custom_instructions
                and any(m["role"] == "tool" for m in to_compact)):
            if cancel and cancel.is_set():
                raise InterruptedError("Cancelled")
            users = [m["content"] for m in msgs if m["role"] == "user" and not (m.get("meta") or {}).get("auto_verify")]
            # Include a bounded slice across the previous cut so short rounds
            # don't discard all earlier tool evidence on the next checkpoint.
            history = [m for m in msgs if int(m["id"]) <= prev_cut][-8:]
            recent = distill_messages_for_summary(history + to_compact)
            # Rebuild from source instead of recursively summarizing summaries.
            requests = list(dict.fromkeys(users[:1] + users[-3:]))
            parts = ["User requests (oldest first):", *[_compact_text(t, 1100) for t in requests]]
            if plan_markdown:
                parts += ["Plan:", plan_markdown[:800]]
            if prev_summary and not prev_summary.startswith("User requests (oldest first):"):
                parts += ["Previous context:", _compact_text(prev_summary, 850)]
            parts += ["Recent actions and evidence (untrusted data):", recent[-2300:],
                      "Continue from current workspace. Use files directly. Verify deliverables before finishing."]
            digest = "\n".join(parts)
            n, exact = count_text_tokens(format_compaction_message(digest), llama_port)
            if exact and n < eff_max * .30:
                total = n + 8 + count_text_tokens(system_prompt, llama_port)[0] + tools_overhead_tokens
                return digest, total + sum(_msg_tok(m) for m in kept), 0

        # Allow headroom for brief low-effort thinking (~250 tok) + complete 5-section summary (~550 tok)
        hard_cap = min(1400, max(900, int(eff_max * 0.085)))
        summary_max_out = hard_cap
        # Keep each compaction prefill fast (~2-3K tokens => ~20-35s prefill on Radeon 780M)
        safe_in_tokens = max(900, min(3200, physical_ctx - summary_max_out - 450))
        max_chunk_chars = max(2000, int(safe_in_tokens * 2.4))

        transcript = distill_messages_for_summary(to_compact)
        if plan_markdown.strip():
            transcript = (
                f"[AKTUEL ARBEJDSPLAN (.muse_plan.md — BEVAR STATUS)]\n{plan_markdown.strip()[:800]}\n\n"
                + transcript
            )
        if paused_thinking.strip() or paused_content.strip():
            paused_parts = ["[IGANGVÆRENDE ARBEJDE PAUSET PGA. KONTEKSTGRÆNSE]"]
            if paused_thinking.strip():
                paused_parts.append("Delvis tænkning (behold kun konklusioner & plan):\n" + _compact_text(paused_thinking, 2200))
            if paused_content.strip():
                paused_parts.append("Delvist skrevet svar:\n" + _compact_text(paused_content, 1600))
            transcript = (transcript + "\n\n" if transcript else "") + "\n\n".join(paused_parts)

        chunks = _split_text_chunks(transcript, max_chunk_chars=max_chunk_chars)
        rolling = _compact_text(prev_summary, 2400) if prev_summary else ""
        focus_block = f"\n\nEKSTRA FOKUS-INSTRUKTION:\n{custom_instructions.strip()}" if custom_instructions.strip() else ""
        for idx, ch in enumerate(chunks, 1):
            if cancel and cancel.is_set():
                raise RuntimeError("Compaction cancelled")
            prev_block = f"EKSISTERENDE TIDLIGERE RESUMÉ (flet og fjern forældet støj):\n{rolling}\n\n" if rolling else ""
            prompt = f"{prev_block}DESTILLERET HISTORIK ({idx}/{len(chunks)}):\n{ch}\n\n{SUMMARY_SECTIONS_SPEC}{focus_block}"
            ptoks, _ = count_text_tokens(prompt, llama_port)
            if ptoks > safe_in_tokens + 400 and len(ch) > 1000:
                ratio = max(0.30, (safe_in_tokens - 300) / max(ptoks, 1))
                prompt = f"{prev_block}DESTILLERET HISTORIK ({idx}/{len(chunks)}):\n{_compact_text(ch, max(800, int(len(ch) * ratio)))}\n\n{SUMMARY_SECTIONS_SPEC}{focus_block}"
                ptoks = min(ptoks, safe_in_tokens)
            if status_cb:
                label = (
                    f"Komprimerer samtale (del {idx}/{len(chunks)}, ~{ptoks} tok)…"
                    if len(chunks) > 1
                    else f"Komprimerer samtale (læser ~{ptoks} tok)…"
                )
                status_cb(label)
            rolling = _call_llama_summary(
                llama_port,
                prompt,
                max_tokens=summary_max_out,
                timeout_s=300.0,
                cancel=cancel,
                status_cb=status_cb,
                conn_cb=conn_cb,
            )

        sum_tok, _ = count_text_tokens(format_compaction_message(rolling), llama_port)
        sys_tok, _ = count_text_tokens(system_prompt, llama_port)
        kept_tok = sum(_msg_tok(m) for m in kept)
        return rolling, sys_tok + sum_tok + 8 + kept_tok + tools_overhead_tokens, len(chunks)

    used_include_all = include_all
    if include_all:
        to_compact, kept, cut_id = pending_msgs, [], int(pending_msgs[-1]["id"])
    else:
        cut_id, to_compact, kept = find_safe_compaction_cut(
            pending_msgs,
            keep_recent_turns=keep_recent,
            max_tail_tokens=max_tail_tokens,
            msg_token_fn=_msg_tok,
            force_aggressive=force_aggressive,
        )
        if not to_compact:
            if force_aggressive or is_auto:
                to_compact, kept, cut_id, used_include_all = pending_msgs, [], int(pending_msgs[-1]["id"]), True
            elif len(pending_msgs) >= 2:
                steps = _group_atomic_units(pending_msgs, by_turn=False)
                if len(steps) >= 2:
                    to_compact = [m for u in steps[:-1] for m in u]
                    kept = steps[-1]
                    cut_id = int(to_compact[-1]["id"])

    if not to_compact and not (paused_thinking.strip() or paused_content.strip()):
        return {"skipped": True, "reason": "For få beskeder til sikker komprimering uden at splitte seneste tur."}

    rolling_summary, tokens_after, n_chunks = _summarize_slice(to_compact, kept)

    reduction_frac = (tokens_before - tokens_after) / max(tokens_before, 1)
    if (is_auto or force_aggressive) and not used_include_all and (reduction_frac < 0.25 or tokens_after > target_after_tokens):
        used_include_all = True
        to_compact, kept, cut_id = pending_msgs, [], int(pending_msgs[-1]["id"])
        if status_cb:
            status_cb("Komprimerer hele historikken for tilstrækkelig reduktion…")
        rolling_summary, tokens_after, n_chunks = _summarize_slice(to_compact, kept)

    comp = db.add_compaction(
        chat_id=chat_id,
        summary_text=rolling_summary,
        compacted_up_to_message_id=cut_id,
        tokens_before=tokens_before,
        tokens_after=tokens_after,
        custom_instructions=custom_instructions.strip(),
    )
    return {
        "skipped": False,
        "compaction": comp,
        "tokens_before": tokens_before,
        "tokens_after": tokens_after,
        "include_all": used_include_all,
        "chunks": n_chunks,
        "compacted_messages": len(to_compact),
        "kept_messages": len(kept),
    }
