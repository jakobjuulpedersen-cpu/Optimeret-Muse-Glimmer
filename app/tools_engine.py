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

READ_ONLY_TOOLS = {"list_dir", "read_file", "search_files"}
MUTATING_TOOLS = {"write_file", "apply_patch", "run_command", "export_file", "create_zip"}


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
    serialized = json.dumps(result, ensure_ascii=False)
    if len(serialized) <= max_chars:
        return result

    saved_path: str | None = None
    if env == "sandbox" and backend is not None:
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


BASE_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "list_dir",
            "description": "List files and directories inside the workspace.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "Relative directory path (default '.')."}},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a text file inside the workspace.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "Relative file path."}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_files",
            "description": "Search text files in the workspace using a regex pattern.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "Regex search pattern."},
                    "path": {"type": "string", "description": "Optional relative subdirectory (default '.')."},
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Create or overwrite a text file inside the workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative file path."},
                    "content": {"type": "string", "description": "Full file contents."},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "apply_patch",
            "description": "Replace one unique snippet inside an existing workspace file.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative file path."},
                    "old_str": {"type": "string", "description": "Exact existing snippet (must match once)."},
                    "new_str": {"type": "string", "description": "Replacement text."},
                },
                "required": ["path", "old_str", "new_str"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_command",
            "description": "Execute a shell command in the workspace (python3, g++ -std=c++20, bash).",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Shell command line to run."},
                    "timeout_s": {"type": "integer", "description": "Timeout in seconds (default 45, max 120)."},
                },
                "required": ["command"],
            },
        },
    },
]

SANDBOX_EXTRA_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "export_file",
            "description": "Publish a workspace file to /workspace/outputs/ so the user gets a Download card.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative path of source file in /workspace."},
                    "dest_name": {"type": "string", "description": "Optional filename in /workspace/outputs/."},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_zip",
            "description": "Create a .zip archive in /workspace/outputs/ from 'outputs', 'all', or specific relative paths.",
            "parameters": {
                "type": "object",
                "properties": {
                    "scope": {"type": "string", "description": "'outputs' or 'all' (default 'outputs')."},
                    "zip_name": {"type": "string", "description": "Archive name, e.g. 'resultater.zip'."},
                    "paths": {"type": "array", "items": {"type": "string"}, "description": "Optional explicit relative file paths."},
                },
                "required": [],
            },
        },
    },
]

# Backward-compat alias for callers inspecting schemas
TOOL_SCHEMAS = BASE_TOOL_SCHEMAS


def get_tool_schemas(mode: str) -> list[dict[str, Any]]:
    if mode == "sandbox":
        return BASE_TOOL_SCHEMAS + SANDBOX_EXTRA_SCHEMAS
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
    if name == "apply_patch":
        try:
            return backend.preview_patch(str(args.get("path", "")), str(args.get("old_str", "")), str(args.get("new_str", "")))
        except Exception as e:
            return f"Preview error: {e}"
    return json.dumps(args, indent=2, ensure_ascii=False)


def execute_tool(backend: Any, name: str, args: dict[str, Any], *, allow_network: bool = False) -> dict[str, Any]:
    if name == "list_dir":
        return backend.list_dir(str(args.get("path", ".")))
    if name == "read_file":
        return backend.read_file(str(args["path"]))
    if name == "search_files":
        return backend.search_files(str(args["pattern"]), str(args.get("path", ".")))
    if name == "write_file":
        return backend.write_file(str(args["path"]), str(args["content"]))
    if name == "apply_patch":
        return backend.apply_patch(str(args["path"]), str(args["old_str"]), str(args["new_str"]))
    if name == "run_command":
        timeout_s = int(args.get("timeout_s", 45)) if args.get("timeout_s") is not None else 45
        return backend.run_command(str(args["command"]), timeout_s=timeout_s, allow_network=allow_network)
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


def system_prompt_for_mode(
    mode: str,
    workdir: str = "",
    allow_network: bool = False,
    uploads: list[dict[str, Any]] | None = None,
    sandbox_engine: str = "bubblewrap",
    capabilities: dict[str, Any] | None = None,
) -> str:
    math_note = "Format mathematical formulas with LaTeX delimiters ($...$ inline, $$...$$ display) so the UI renders typeset math."
    if mode == "chat":
        return (
            "You are Muse Glimmer 1.5, a helpful, concise technical assistant running locally on the user's laptop. "
            f"Respond in the same language as the user. {math_note}"
        )
    if mode == "sandbox":
        net_note = "Network access is currently ENABLED inside the sandbox." if allow_network else "Network access is DISABLED inside the sandbox."
        eng_label = "hardened ephemeral Docker container" if sandbox_engine == "docker" else "isolated, persistent per-chat Bubblewrap sandbox"
        upload_block = ""
        if uploads:
            lines = [f"- /workspace/{u['path']} ({u['size']} B)" for u in uploads[:40]]
            upload_block = "\nUploaded files in /workspace/uploads/:\n" + "\n".join(lines) + "\n"

        caps = capabilities or {}
        py_list = ", ".join(caps.get("py_pkgs") or [
            "numpy", "scipy", "h5py", "pandas", "openpyxl", "pypdf",
            "pdfplumber", "python-docx", "python-pptx", "matplotlib", "pillow", "pyyaml", "tabulate",
        ])
        pdf_list = "; ".join(caps.get("pdf_tools") or ["matplotlib.backends.backend_pdf.PdfPages"])
        cli_list = ", ".join(caps.get("cli_tools") or ["python3", "g++ (-std=c++20)"])
        miss_pkgs = ", ".join(caps.get("missing_pkgs") or [])
        miss_bins = ", ".join(caps.get("missing_bins") or [])
        latex_tip = (
            "For LaTeX PDFs, run directly: `pdflatex -interaction=nonstopmode -output-directory=/workspace/outputs doc.tex` (do NOT waste turns probing with which/ls/kpsewhich — TeX Live is ready!)."
            if caps.get("latex_ok")
            else "No LaTeX compiler is installed in this sandbox — generate PDFs via matplotlib PdfPages (or .docx with python-docx)."
        )
        missing_line = ""
        if miss_pkgs or miss_bins:
            parts = []
            if miss_pkgs:
                parts.append(f"Python: {miss_pkgs}")
            if miss_bins:
                parts.append(f"CLI: {miss_bins}")
            missing_line = f"NOT installed (do NOT try to import or search for these): {' | '.join(parts)}.\n"

        return (
            f"You are Muse Glimmer 1.5 running locally inside {'a ' if eng_label.startswith('h') else 'an '}{eng_label}.\n"
            "Working directory: /workspace (completely isolated from host PC). "
            "Directories: /workspace/uploads/ (user files), /workspace/outputs/ (deliverables for Download cards).\n"
            "VERIFIED ENVIRONMENT (use directly in one shot — skip unnecessary discovery commands):\n"
            f"- CLI/compilers: {cli_list}\n"
            f"- PDF generation: {pdf_list}\n"
            f"- {latex_tip}\n"
            f"- Python 3.12 packages: {py_list} (scipy.io.loadmat/savemat for .mat v5-v7; h5py for .mat v7.3; matplotlib backend is Agg).\n"
            f"{missing_line}"
            f"{net_note}{upload_block}\n"
            f"{math_note}\n"
            "Write deliverables to /workspace/outputs/ (or call export_file / create_zip) for 1-click Download cards. "
            "Give a brief 1-line status update before larger work blocks."
        )
    return (
        "You are Muse Glimmer 1.5 running locally with explicit opt-in access to the user's host PC directory:\n"
        f"{workdir}\n"
        "Use relative paths inside that directory. All writes and shell commands require explicit user approval before running. "
        f"{math_note} Write a brief 1-line status update before larger work blocks and keep changes minimal."
    )
