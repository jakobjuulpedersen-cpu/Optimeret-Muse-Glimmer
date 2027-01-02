"""OpenAI tool definitions, compact output truncation, deliverable helpers, and fallback parser."""
from __future__ import annotations

import html
import json
import re
import uuid
from typing import Any

# Hard-capped at 3200 chars (~1000 tok) so giant ls/help/cat outputs never chew the 16K window;
# full output is preserved in /workspace/.muse_tmp/ in Sandbox mode.
MAX_TOOL_OUTPUT_FRAC = 0.10

READ_ONLY_TOOLS = {"check_equation", "read_files", "inspect_project", "describe_skill", "list_dir", "read_file", "search_files", "grep_files", "find_files"}
MUTATING_TOOLS = {"run_skill", "edit_files", "write_file", "edit_file", "apply_patch", "run_command", "export_file", "create_zip", "update_plan"}


def _head_tail(text: str, max_chars: int, note: str) -> str:
    if len(text) <= max_chars:
        return text
    head = int(max_chars * 0.55)
    tail = max(100, max_chars - head)
    omitted = len(text) - head - tail
    return f"{text[:head]}\n\n... [trunkeret {omitted} tegn; {note}] ...\n\n{text[-tail:]}"


def truncate_tool_output(
    result: dict[str, Any],
    max_context_tokens: int,
    *,
    env: str = "sandbox",
    backend: Any = None,
) -> dict[str, Any]:
    """Head+tail truncation for oversized tool outputs (<= ~10% of active ctx, capped at 3200 chars)."""
    max_chars = min(3200, max(900, int(max_context_tokens * MAX_TOOL_OUTPUT_FRAC * 3)))
    # The assistant call already holds the command (often a multi-KB heredoc).
    if "command" in result and "returncode" in result:
        result = {k: v for k, v in result.items() if k not in ("command", "engine", "mem_cap", "network")
                  and (k not in ("stdout", "stderr") or v)}
    serialized = json.dumps(result, ensure_ascii=False)
    if len(serialized) <= max_chars:
        return result

    saved_path: str | None = None
    if env == "sandbox" and backend is not None and not str(result.get("path", "")).startswith(".muse_tmp/"):
        rel = f".muse_tmp/tool_out_{uuid.uuid4().hex[:8]}.txt"
        try:
            backend.write_file(rel, serialized)
            saved_path = f"/workspace/{rel}"
        except Exception:
            saved_path = None

    note = (
        f"fuldt output gemt i {saved_path}"
        if saved_path
        else "fuldt output udeladt for ikke at sprænge kontekst eller skrive ugodkendt fil på Host PC"
    )
    out = dict(result)
    per_field_cap = max(350, int(max_chars * 0.85))
    for key in ("stdout", "stderr", "content"):
        val = out.get(key)
        if isinstance(val, str) and len(val) > per_field_cap:
            out[key] = _head_tail(val, per_field_cap, note)
    recheck = json.dumps(out, ensure_ascii=False)
    if len(recheck) > max_chars:
        return {
            "truncated": True,
            "original_chars": len(serialized),
            "saved_full_output": saved_path,
            "preview": _head_tail(serialized, max_chars - 200, note),
        }
    out["truncated_for_context"] = True
    out["original_chars"] = len(serialized)
    if saved_path:
        out["saved_full_output"] = saved_path
    return out


def schema(name, description, required="", optional=""):
    props = {}
    for key in (required + " " + optional).split():
        props[key] = {"type": "integer" if key in ("context_lines", "timeout_s", "start_line") else "string"}
    if "paths" in props:
        props["paths"] = {"type": "array", "items": {"type": "string"}}
    if "steps" in props:
        props["steps"] = {"type": "array", "items": {"type": "object"}}
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": props, "required": required.split()}}}


BASE_TOOL_SCHEMAS = [
    schema("list_dir", "List directory", "", "path"),
    schema("read_file", "Read text from line", "path", "start_line"),
    schema("grep_files", "Regex with line numbers", "pattern", "path glob context_lines"),
    schema("find_files", "Find by glob", "", "pattern path"),
    schema("write_file", "Overwrite text and lint", "path content"),
    schema("edit_file", "Replace unique match and lint", "path old_text new_text"),
    schema("run_command", "Run bash", "command", "timeout_s"),
]
SANDBOX_EXTRA_SCHEMAS = [
    schema("memory_search", "Search user notes", "query"),
    schema("delegate_subtask", "Read-only file investigation", "goal files_or_focus"),
    schema("update_plan", "List of {title,status:pending|in_progress|done}", "steps"),
    # export_file remains callable for history. New turns write directly to outputs/.
    schema("create_zip", "Zip outputs, all or paths", "", "scope zip_name paths"),
]

# Backward-compat alias for callers inspecting schemas
TOOL_SCHEMAS = BASE_TOOL_SCHEMAS


def get_tool_schemas(mode: str) -> list[dict[str, Any]]:
    if mode == "sandbox":
        # find_files covers directory discovery. Keep list_dir callable for old turns.
        return [s for s in BASE_TOOL_SCHEMAS if s["function"]["name"] != "list_dir"] + SANDBOX_EXTRA_SCHEMAS
    if mode == "host":
        return BASE_TOOL_SCHEMAS
    return []


_ATEM_BLOCK_RE = re.compile(r"<atem:function_calls>(.*?)</atem:function_calls>", re.S)
_ATEM_INVOKE_RE = re.compile(r'<atem:invoke\s+name="([^"]+)">(.*?)</atem:invoke>', re.S)
_ATEM_PARAM_RE = re.compile(r'<atem:parameter\s+name="([^"]+)">(.*?)</atem:parameter>', re.S)
_JSON_TC_RE = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.S)


def extract_fallback_tool_calls(text: str) -> tuple[str, list[dict[str, Any]]]:
    calls: list[dict[str, Any]] = []
    cleaned = text
    for m in _ATEM_BLOCK_RE.finditer(text):
        for inv in _ATEM_INVOKE_RE.finditer(m.group(1)):
            name = html.unescape(inv.group(1))
            args: dict[str, Any] = {}
            for pm in _ATEM_PARAM_RE.finditer(inv.group(2)):
                k = html.unescape(pm.group(1))
                v_raw = html.unescape(pm.group(2))
                if v_raw == "true":
                    args[k] = True
                elif v_raw == "false":
                    args[k] = False
                elif v_raw == "null":
                    args[k] = None
                elif (v_raw.startswith("{") and v_raw.endswith("}")) or (v_raw.startswith("[") and v_raw.endswith("]")):
                    try:
                        args[k] = json.loads(v_raw)
                    except json.JSONDecodeError:
                        args[k] = v_raw
                else:
                    args[k] = v_raw
            calls.append({"id": f"call_{uuid.uuid4().hex[:12]}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}})
    if calls:
        return _ATEM_BLOCK_RE.sub("", cleaned).strip(), calls

    for m in _JSON_TC_RE.finditer(text):
        try:
            obj = json.loads(m.group(1))
            name, args = obj.get("name"), obj.get("arguments", {})
            if isinstance(name, str) and isinstance(args, dict):
                calls.append({"id": f"call_{uuid.uuid4().hex[:12]}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}})
        except json.JSONDecodeError:
            continue
    if calls:
        return _JSON_TC_RE.sub("", cleaned).strip(), calls
    return cleaned, calls


def build_approval_preview(backend: Any, name: str, args: dict[str, Any]) -> str:
    if name == "run_command":
        return str(args.get("command", ""))
    if name == "write_file":
        try:
            return backend.preview_write(str(args.get("path", "")), str(args.get("content", "")))
        except Exception as e:
            return f"Preview error: {e}"
    if name in ("apply_patch", "edit_file"):
        try:
            old_t = str(args.get("old_text", args.get("old_str", "")))
            new_t = str(args.get("new_text", args.get("new_str", "")))
            return backend.preview_patch(str(args.get("path", "")), old_t, new_t)
        except Exception as e:
            return f"Preview error: {e}"
    return json.dumps(args, indent=2, ensure_ascii=False)


def _table_profile(text: str, tsv: bool) -> dict[str, Any]:
    """Report quality signals from the bounded file buffer without echoing cell values."""
    import csv
    import io
    try:
        reader = csv.reader(io.StringIO(text), delimiter="\t" if tsv else ",", strict=True)
        headers = [h.strip()[:48] for h in next(reader)[:16]]
        cols = [dict() for _ in headers]
        variations, spaces, missing = set(), set(), set()
        count = 0
        for row in reader:
            count += 1
            for i, raw in enumerate(row[:len(headers)]):
                val = raw.strip()
                if val != raw:
                    spaces.add(headers[i])
                if not val:
                    missing.add(headers[i])
                elif len(val) <= 120:
                    key = val.casefold()
                    if cols[i].get(key, val) != val:
                        variations.add(headers[i])
                    elif len(cols[i]) < 256:
                        cols[i][key] = val
            if count >= 2000:
                break
        return {"records_scanned": count, "case_variants": sorted(variations),
                "surrounding_spaces": sorted(spaces), "blank_values": sorted(missing)}
    except (csv.Error, StopIteration):
        return {}


def execute_tool(backend: Any, name: str, args: dict[str, Any], *, allow_network: bool = False) -> dict[str, Any]:
    if name == "list_dir":
        return backend.list_dir(str(args.get("path", ".")))
    if name == "read_file":
        result = backend.read_file(str(args["path"]))
        text = result.get("content", "")
        start = max(1, int(args.get("start_line") or 1))
        if len(text) > 2400 or start > 1:
            lines = text.splitlines(keepends=True)
            # For tabular inputs show the schema and sample once. Explicit line
            # requests still paginate exactly, even when records span lines.
            if ("start_line" not in args and str(args["path"]).lower().endswith((".csv", ".tsv"))
                    and len(lines) > 12):
                result.update(content="".join(lines[:10])[:1500], sample_only=True,
                              lines_in_buffer=len(lines),
                              profile=_table_profile(text, str(args["path"]).lower().endswith(".tsv")),
                              hint="Sample only. Process the full file with Python csv in run_command. "
                                   "Check case and whitespace variants before grouping. Validate totals. "
                                   "For exact text pages specify start_line=1.")
                return result
            page = []
            size = 0
            for line in lines[start - 1:]:
                if page and size + len(line) > 2400:
                    break
                page.append(line)
                size += len(line)
            end = start - 1 + len(page)
            result.update(content="".join(page), start_line=start, total_lines=len(lines))
            if end < len(lines):
                result["next_start_line"] = end + 1
        return result
    if name == "search_files":
        return backend.search_files(str(args["pattern"]), str(args.get("path", ".")))
    if name == "grep_files":
        return backend.grep_files(
            str(args["pattern"]),
            str(args.get("path", ".")),
            glob_pat=str(args.get("glob", "") or ""),
            context_lines=int(args.get("context_lines", 1)) if args.get("context_lines") is not None else 1,
        )
    if name == "find_files":
        return backend.find_files(str(args.get("pattern", "*") or "*"), str(args.get("path", ".")))
    if name == "write_file":
        return backend.write_file(str(args["path"]), str(args["content"]))
    if name == "edit_file":
        return backend.edit_file(str(args["path"]), str(args["old_text"]), str(args["new_text"]))
    if name == "apply_patch":
        return backend.apply_patch(str(args["path"]), str(args["old_str"]), str(args["new_str"]))
    if name == "run_command":
        timeout_s = int(args.get("timeout_s", 45)) if args.get("timeout_s") is not None else 45
        return backend.run_command(str(args["command"]), timeout_s=timeout_s, allow_network=allow_network)
    if name == "update_plan":
        import verifier as _vf
        steps = _vf.validate_plan_steps(args.get("steps"))
        md = _vf.format_plan_markdown(steps)
        backend.write_file(_vf.PLAN_REL_PATH, md)
        return {"status": "ok", "path": _vf.PLAN_REL_PATH, "steps": steps}
    if name == "export_file":
        return backend.export_file(str(args["path"]), str(args["dest_name"]) if args.get("dest_name") else None)
    if name == "create_zip":
        paths = args.get("paths")
        return backend.create_zip_file(
            scope=str(args.get("scope", "outputs")),
            zip_name=str(args.get("zip_name", "outputs.zip")),
            paths=[str(p) for p in paths] if isinstance(paths, list) else None,
        )
    raise ValueError(f"Unknown tool: {name}")


def uploads_block_text(uploads: list[dict[str, Any]] | None) -> str:
    """Format the per-chat upload listing separately so the static system prefix stays cacheable."""
    if not uploads:
        return ""
    lines = [f"- /workspace/{u['path']} ({u['size']} B)" for u in uploads[:40]]
    return "Uploaded files in /workspace/uploads/:\n" + "\n".join(lines)


def system_prompt_for_mode(
    mode: str,
    workdir: str = "",
    allow_network: bool = False,
    uploads: list[dict[str, Any]] | None = None,
    sandbox_engine: str = "bubblewrap",
    capabilities: dict[str, Any] | None = None,
) -> str:
    pinned = (capabilities or {}).get("pinned", "")
    preferences = "\nUser preferences:\n" + pinned if pinned else ""
    math_note = "Format mathematical formulas with LaTeX delimiters ($...$ inline, $$...$$ display) so the UI renders typeset math."
    if mode == "chat":
        return (
            "You are Muse Glimmer 1.5, a helpful, concise technical assistant running locally on the user's laptop. "
            f"Respond in the same language as the user. {math_note}{preferences}"
        )
    if mode == "sandbox":
        net_note = "Online." if allow_network else "Offline."
        ub = uploads_block_text(uploads)
        upload_block = ("\n" + ub + "\n") if ub else ""

        caps = capabilities or {}
        latex = "pdflatex" if caps.get("latex_ok") else "PdfPages"
        index = caps.get("skill_index", "")
        return (
            f"{sandbox_engine.capitalize()} sandbox. {net_note}\n"
            "/workspace: inputs uploads/, respect requested paths. "
            "Downloads in outputs/. Delegate large logs. "
            "Build and test all deliverables. Script file processing instead of rereading chunks. "

            "Reply in the user's language.\n"
            f"Python3, scipy, matplotlib, openpyxl, pytest, {latex}.\n"
            + ("Skills: /opt/skills/<name>/SKILL.md\n" + index if index else "")
            + preferences
            + upload_block
        )
    return (
        "You are Muse Glimmer 1.5 running locally with explicit opt-in access to the user's host PC directory:\n"
        f"{workdir}\n"
        "Use relative paths inside that directory. All writes and shell commands require explicit user approval before running. "
        f"{math_note} Write a brief 1-line status update before larger work blocks and keep changes minimal.{preferences}"
    )
