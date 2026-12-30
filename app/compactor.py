"""Exact /tokenize counting (excluding historical thinking), token-budgeted atomic cutting, and rolling compaction."""
from __future__ import annotations

import http.client
import json
import re
import threading
import urllib.request
from typing import Any, Callable

SUMMARY_SYSTEM_PROMPT = (
    "Du er en præcis teknisk opsummeringsmotor til en lokal kode- og arbejdsassistent. "
    "Skriv et tæt, faktuelt og bevarende resumé på dansk uden fyldord. "
    "Behold ALLE vigtige filstier, funktionsnavne, tal, målinger, kommandoer, fejltekster, "
    "brugerkrav og arkitekturbeslutninger. Opfind aldrig noget. Skriv IKKE [Start thinking]-blokke."
)

SUMMARY_SECTIONS_SPEC = (
    "Brug præcis disse fem korte Markdown-sektioner (maks ca. 600–900 tokens i alt):\n"
    "## Mål & brugerkrav\n"
    "## Tekniske beslutninger & begrænsninger\n"
    "## Relevante filer, stier & nøgleændringer\n"
    "## Kommandoer, testresultater & fejl\n"
    "## Åbne punkter & næste konkrete skridt"
)

_THINK_TAG_RE = re.compile(r"\[Start thinking\].*?\[End thinking\]", re.S)


def fallback_estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, (len(text) + 2) // 3)


def count_text_tokens(text: str, llama_port: int, timeout_s: float = 2.5) -> tuple[int, bool]:
    if not text:
        return 0, True
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{llama_port}/tokenize",
            data=json.dumps({"content": text, "add_special": False}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            toks = data.get("tokens")
            if isinstance(toks, list):
                return len(toks), True
    except Exception:
        pass
    return fallback_estimate_tokens(text), False


def _message_text_for_count(msg: dict[str, Any]) -> str:
    # Historical reasoning_content is NEVER sent back to llama-server, so exclude it completely!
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
        "[Tidligere samtale-resumé — brug disse fakta som historik fra før komprimeringspunktet]\n\n"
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
        "total_message_count": len(msgs),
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

    # Atomic tool-step units: assistant(tool_calls) + all immediately following tool(results) NEVER split.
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
    """
    Token-budgeted atomic cut (Fase 6 Del 1).
    NEVER splits an assistant(tool_calls) / tool(result) pair.
    """
    if not msgs:
        return 0, [], []

    tok_of = msg_token_fn or (lambda m: fallback_estimate_tokens(_message_text_for_count(m)) + 8)
    unit_toks = lambda u: sum(tok_of(m) for m in u)

    turns = _group_atomic_units(msgs, by_turn=True)
    keep_n = max(1, int(keep_recent_turns))

    if max_tail_tokens is not None and max_tail_tokens > 0:
        # 1) Try keeping up to keep_n complete turns within max_tail_tokens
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
            # 2) Even 1 turn exceeded max_tail_tokens (or single giant agent turn):
            # cut cleanly between atomic (assistant(tool_calls) + tool(results)) steps!
            steps = _group_atomic_units(msgs, by_turn=False)
            kept_steps: list[list[dict[str, Any]]] = []
            used_s = 0
            for u in reversed(steps):
                ut = unit_toks(u)
                if kept_steps and (used_s + ut > max_tail_tokens):
                    break
                if not kept_steps and ut > max_tail_tokens:
                    # Even the single latest step exceeds budget -> compact EVERYTHING (include_all)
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


def _format_messages_for_summary(msgs: list[dict[str, Any]], max_msg_chars: int = 6000) -> str:
    lines: list[str] = []
    for m in msgs:
        role = m.get("role", "unknown")
        if role == "user":
            tag, txt = "BRUGER", (m.get("content") or "").strip()
        elif role == "assistant":
            tag = "ASSISTENT"
            txt = (m.get("content") or "").strip()
            if m.get("tool_calls"):
                tc_desc = []
                for tc in m["tool_calls"]:
                    fn = tc.get("function") or {}
                    tc_desc.append(f"{fn.get('name')}({str(fn.get('arguments', ''))[:400]})")
                txt = (txt + "\n" if txt else "") + "Tool calls: " + "; ".join(tc_desc)
        elif role == "tool":
            tag = f"TOOL({m.get('tool_name') or 'tool'})"
            txt = (m.get("content") or "").strip()
        else:
            tag, txt = role.upper(), (m.get("content") or "").strip()
        if len(txt) > max_msg_chars:
            h = int(max_msg_chars * 0.6)
            t = max_msg_chars - h
            txt = txt[:h] + f"\n... [trunkeret {len(txt) - max_msg_chars} tegn] ...\n" + txt[-t:]
        lines.append(f"[{tag}]\n{txt}")
    return "\n\n".join(lines)


def _strip_thinking(text: str) -> str:
    cleaned = _THINK_TAG_RE.sub("", text or "")
    cleaned = cleaned.replace("[Start thinking]", "").replace("[End thinking]", "")
    return cleaned.strip()


def _call_llama_summary(
    llama_port: int,
    prompt_text: str,
    *,
    max_tokens: int = 900,
    timeout_s: float = 120.0,
    cancel: threading.Event | None = None,
) -> str:
    payload = {
        "model": "muse-glimmer-1.5-30b",
        "messages": [
            {"role": "system", "content": SUMMARY_SYSTEM_PROMPT},
            {"role": "user", "content": prompt_text},
        ],
        "temperature": 0.0,
        "max_tokens": max_tokens,
        "stream": False,
        "chat_template_kwargs": {"reasoning_effort": "low"},
    }
    conn = http.client.HTTPConnection("127.0.0.1", llama_port, timeout=timeout_s)
    try:
        if cancel and cancel.is_set():
            raise RuntimeError("Compaction cancelled")
        conn.request("POST", "/v1/chat/completions", body=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        if resp.status != 200:
            raise RuntimeError(f"Compaction llama-server HTTP {resp.status}: {raw[:500]}")
        data = json.loads(raw)
        msg = ((data.get("choices") or [{}])[0].get("message") or {})
        content = _strip_thinking(msg.get("content") or "")
        if not content:
            raise RuntimeError("Empty summary returned by model")
        return content
    finally:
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
    include_all: bool = False,
    force_aggressive: bool = False,
    is_auto: bool = False,
    status_cb: Callable[[str], None] | None = None,
    cancel: threading.Event | None = None,
) -> dict[str, Any]:
    """
    Non-destructive rolling compaction targeting 65-85% reduction (Fase 6 Del 1).
    Enforces a hard ~20% tail token budget, atomic tool-step cutting, tight ~600-900 tok summaries,
    and automatic fallback to include_all=True if reduction < 25% or tokens_after > 45%.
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
        slice_toks = sum(_msg_tok(m) for m in to_compact)
        # Tight summary cap: ~600-900 tok at 16K, scaled down proportionally for small slices.
        hard_cap = min(900, max(280, int(eff_max * 0.055)))
        summary_max_out = min(hard_cap, max(260, int((slice_toks + fallback_estimate_tokens(prev_summary)) * 0.35)))
        safe_in_tokens = max(900, physical_ctx - summary_max_out - 450)
        max_msg_chars = max(1200, int(safe_in_tokens * 1.2))
        max_chunk_chars = max(2000, int(safe_in_tokens * 2.0))

        transcript = _format_messages_for_summary(to_compact, max_msg_chars=max_msg_chars)
        if paused_thinking.strip() or paused_content.strip():
            paused_parts = ["[IGANGVÆRENDE ARBEJDE DER BLEV PAUSET PGA. KONTEKSTGRÆNSE]"]
            if paused_thinking.strip():
                pt_txt = paused_thinking.strip()
                if len(pt_txt) > max_msg_chars:
                    h = int(max_msg_chars * 0.4)
                    pt_txt = pt_txt[:h] + "\n... [midte udeladt] ...\n" + pt_txt[-(max_msg_chars - h):]
                paused_parts.append(f"Delvis tænkning (behold vigtige delkonklusioner & plan):\n{pt_txt}")
            if paused_content.strip():
                pc_txt = paused_content.strip()
                if len(pc_txt) > max_msg_chars:
                    h = int(max_msg_chars * 0.4)
                    pc_txt = pc_txt[:h] + "\n... [midte udeladt] ...\n" + pc_txt[-(max_msg_chars - h):]
                paused_parts.append(f"Delvist skrevet svar (fortsæt direkte herfra):\n{pc_txt}")
            transcript = (transcript + "\n\n" if transcript else "") + "\n\n".join(paused_parts)

        chunks = _split_text_chunks(transcript, max_chunk_chars=max_chunk_chars)
        rolling = prev_summary
        focus_block = f"\n\nEKSTRA FOKUS-INSTRUKTION:\n{custom_instructions.strip()}" if custom_instructions.strip() else ""
        for idx, ch in enumerate(chunks, 1):
            if cancel and cancel.is_set():
                raise RuntimeError("Compaction cancelled")
            if status_cb:
                status_cb(f"Komprimerer samtale (trin {idx}/{len(chunks)})…" if len(chunks) > 1 else "Komprimerer samtale…")
            prev_block = f"EKSISTERENDE TIDLIGERE RESUMÉ (flet og bevar nøglefakta):\n{rolling}\n\n" if rolling else ""
            prompt = f"{prev_block}NYE BESKEDER DER SKAL KOMPRIMERES:\n{ch}\n\n{SUMMARY_SECTIONS_SPEC}{focus_block}"
            ptoks, _ = count_text_tokens(prompt, llama_port)
            if ptoks > safe_in_tokens and len(ch) > 1000:
                ratio = max(0.30, (safe_in_tokens - 350) / max(ptoks, 1))
                keep_c = max(800, int(len(ch) * ratio))
                h = keep_c // 2
                ch_trim = ch[:h] + "\n... [afkortet for at undgå kontekst-overflow] ...\n" + ch[-h:]
                prompt = f"{prev_block}NYE BESKEDER DER SKAL KOMPRIMERES:\n{ch_trim}\n\n{SUMMARY_SECTIONS_SPEC}{focus_block}"
            rolling = _call_llama_summary(llama_port, prompt, max_tokens=summary_max_out, cancel=cancel)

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

    # Anti-thrash (Fase 6 Del 1): if auto/aggressive reduction < 25% OR still > 45% of active_max, escalate to include_all!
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
