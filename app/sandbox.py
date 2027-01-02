"""Per-chat isolated airlock: Bubblewrap (Linux) + hardened Docker (Windows), fail-closed, plus Host PC workspace."""
from __future__ import annotations

import difflib
import io
import json
import mimetypes
import os
import pathlib
import platform
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import uuid
import zipfile
from typing import Any

APP_DIR = pathlib.Path(__file__).resolve().parent
DATA_DIR = APP_DIR / "data"
SANDBOX_VENV_DIR = APP_DIR / "sandbox_venv"
SANDBOXES_ROOT = DATA_DIR / "sandboxes"

DOCKER_SANDBOX_IMAGE = "muse-glimmer-sandbox:latest"
DOCKER_NOT_RUNNING_MSG = (
    "Docker Desktop kører ikke — start Docker Desktop for at bruge Sandkasse-mode, "
    "eller skift aktivt til Host-mode med manuel godkendelse."
)

MAX_READ_BYTES = 128 * 1024
MAX_WRITE_BYTES = 64 * 1024 * 1024
MAX_UPLOAD_BYTES = 100 * 1024 * 1024  # 100 MiB per uploaded file
MAX_WORKSPACE_BYTES = 512 * 1024 * 1024  # 512 MiB per chat sandbox
MAX_OUTPUT_CHARS = 32 * 1024
DEFAULT_CMD_TIMEOUT_S = 45

# Virtual address space raised to 3 GiB so NumPy/SciPy/OpenBLAS/g++ never crash on virtual reservation.
# Linux bwrap uses soft+hard rootless cgroup limits (MemoryHigh=1024M, MemoryMax=1536M, MemorySwapMax=256M)
# paired with oom_score_adj=900; Windows Docker stays capped at 768m (matching .wslconfig memory=1024MB).
MAX_CMD_RLIMIT_AS_BYTES = 3 * 1024 * 1024 * 1024
MAX_CMD_PHYS_HIGH = "1024M"
MAX_CMD_PHYS_MEM = "1536M"
MAX_CMD_PHYS_SWAP = "256M"
MAX_CMD_DOCKER_MEM = "768m"
MAX_CMD_FSIZE_BYTES = 128 * 1024 * 1024
MAX_CMD_CPU_S = 45
SKILLS_ROOT = DATA_DIR / "skills"

_SAFE_CHAT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".svg"}
_TEXT_EXTS = {
    ".py", ".m", ".c", ".cc", ".cpp", ".h", ".hpp", ".js", ".ts", ".jsx", ".tsx",
    ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".txt", ".md", ".csv", ".tsv",
    ".html", ".css", ".xml", ".sh", ".bash", ".sql", ".log", ".rs", ".go", ".java", ".r", ".svg",
}


def is_windows() -> bool:
    return platform.system().lower().startswith("win")


def is_linux() -> bool:
    return platform.system() == "Linux"


def _discover_sandbox_py_dir() -> pathlib.Path | None:
    """Dynamically discovers the base Python 3.12 runtime referenced by app/sandbox_venv/pyvenv.cfg."""
    cfg = SANDBOX_VENV_DIR / "pyvenv.cfg"
    if not cfg.exists():
        return None
    try:
        for line in cfg.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("home"):
                _, val = line.split("=", 1)
                bin_dir = pathlib.Path(val.strip())
                if bin_dir.name == "bin":
                    return bin_dir.parent
                return bin_dir
    except Exception:
        pass
    return None


def sanitize_filename(name: str) -> str:
    base = os.path.basename((name or "file").replace("\\", "/")).strip()
    base = re.sub(r"[\x00-\x1f\x7f]+", "", base)
    base = base.replace("..", "_").strip(". ")
    if not base:
        base = "uploaded_file"
    return base[:180]


def _resolve_confined(root: pathlib.Path, rel_path: str, *, allow_new: bool = False) -> pathlib.Path:
    root_real = pathlib.Path(os.path.realpath(root))
    raw = (rel_path or ".").strip()
    if raw.startswith("/workspace/"):
        raw = raw[len("/workspace/") :]
    elif raw == "/workspace":
        raw = "."
    if os.path.isabs(raw):
        raise ValueError(f"Absolute paths are not allowed outside workspace: {rel_path}")
    candidate = root_real / raw
    real = pathlib.Path(os.path.realpath(candidate))
    if not (real == root_real or real.is_relative_to(root_real)):
        raise ValueError(f"Path escapes workspace boundary: {rel_path}")
    if not allow_new and not real.exists():
        raise FileNotFoundError(f"Path does not exist: {rel_path}")
    return real


def _dir_size(path: pathlib.Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path, followlinks=False):
        for fn in files:
            fp = os.path.join(root, fn)
            try:
                if not os.path.islink(fp):
                    total += os.path.getsize(fp)
            except OSError:
                pass
    return total


def _truncate(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [truncated {len(text) - limit} chars]"


def make_unified_diff(old_text: str, new_text: str, rel_path: str) -> str:
    old_lines = old_text.splitlines(keepends=True)
    new_lines = new_text.splitlines(keepends=True)
    diff = difflib.unified_diff(old_lines, new_lines, fromfile=f"a/{rel_path}", tofile=f"b/{rel_path}")
    return _truncate("".join(diff), 16 * 1024)


def _list_dir_impl(root: pathlib.Path, rel_path: str = ".") -> dict[str, Any]:
    target = _resolve_confined(root, rel_path)
    if not target.is_dir():
        raise NotADirectoryError(f"Not a directory: {rel_path}")
    entries = []
    root_real = pathlib.Path(os.path.realpath(root))
    for entry in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
        try:
            st = entry.lstat()
            entries.append(
                {
                    "name": entry.name,
                    "path": str(entry.relative_to(root_real)).replace("\\", "/"),
                    "type": "symlink" if entry.is_symlink() else ("dir" if entry.is_dir() else "file"),
                    "size": st.st_size if entry.is_file() and not entry.is_symlink() else 0,
                }
            )
        except OSError:
            continue
        if len(entries) >= 500:
            break
    return {"path": rel_path or ".", "entries": entries}


def _read_file_impl(root: pathlib.Path, rel_path: str, max_bytes: int = MAX_READ_BYTES) -> dict[str, Any]:
    target = _resolve_confined(root, rel_path)
    if target.is_symlink():
        raise ValueError("Refusing to read symlink")
    if not target.is_file():
        raise IsADirectoryError(f"Not a regular file: {rel_path}")
    size = target.stat().st_size
    ext = target.suffix.lower()
    with target.open("rb") as stream:
        data = stream.read(max_bytes)
    try:
        text = data.decode("utf-8")
        binary = False
    except UnicodeDecodeError:
        text = data.decode("utf-8", errors="replace")
        binary = True
    rel = str(target.relative_to(pathlib.Path(os.path.realpath(root)))).replace("\\", "/")
    return {
        "path": rel,
        "name": target.name,
        "ext": ext,
        "size": size,
        "truncated": size > max_bytes,
        "binary": binary,
        "is_image": ext in _IMAGE_EXTS,
        "is_csv": ext in (".csv", ".tsv"),
        "content": text,
    }


def _search_files_impl(root: pathlib.Path, pattern: str, rel_path: str = ".") -> dict[str, Any]:
    target = _resolve_confined(root, rel_path)
    if not pattern:
        raise ValueError("Empty search pattern")
    rx = re.compile(pattern, re.IGNORECASE)
    matches = []
    root_real = pathlib.Path(os.path.realpath(root))
    for cur_root, dirs, files in os.walk(target, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in (".git", ".venv", "__pycache__", "node_modules"))
        for fn in sorted(files):
            fp = pathlib.Path(cur_root) / fn
            if fp.is_symlink():
                continue
            try:
                if fp.stat().st_size > 2 * 1024 * 1024:
                    continue
                with open(fp, "r", encoding="utf-8", errors="ignore") as f:
                    for ln, line in enumerate(f, 1):
                        if rx.search(line):
                            matches.append(
                                {
                                    "path": str(fp.relative_to(root_real)).replace("\\", "/"),
                                    "line": ln,
                                    "text": line.rstrip("\r\n")[:300],
                                }
                            )
                            if len(matches) >= 100:
                                return {"pattern": pattern, "matches": matches, "truncated": True}
            except OSError:
                continue
    return {"pattern": pattern, "matches": matches, "truncated": False}


def _lint_file(fp: pathlib.Path) -> dict[str, Any] | None:
    """Fast post-edit syntax/lint validation with line numbers and concrete fix hints."""
    ext = fp.suffix.lower()
    if ext == ".py":
        import py_compile
        try:
            py_compile.compile(str(fp), doraise=True)
        except py_compile.PyCompileError as e:
            err = e.exc_value
            ln = getattr(err, "lineno", None)
            msg = getattr(err, "msg", str(e))
            hint = f"Syntaksfejl linje {ln}: {msg}. Ret syntaksen og tjek parenteser/indrykning." if ln else f"Syntaksfejl: {msg}"
            return {"ok": False, "checker": "py_compile", "issues": [hint]}
        ruff_bin = SANDBOX_VENV_DIR / ("Scripts/ruff.exe" if is_windows() else "bin/ruff")
        ruff_exe = str(ruff_bin) if ruff_bin.exists() else shutil.which("ruff")
        if ruff_exe:
            try:
                r = subprocess.run(
                    [ruff_exe, "check", "--no-cache", "--output-format", "concise", "--select", "E9,F63,F7,F82,F401,F841,E711,E712", str(fp)],
                    capture_output=True, text=True, timeout=5,
                )
                if r.returncode != 0:
                    lines = [ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip() and not ln.startswith("Found ")]
                    issues = [ln.replace(str(fp), fp.name) for ln in lines[:12]]
                    if issues:
                        return {"ok": False, "checker": "ruff", "issues": issues, "hint": "Ret rapporterede fejl (F82/E9 er runtime-fejl)."}
            except Exception:
                pass
        return {"ok": True, "checker": "py_compile+ruff" if ruff_exe else "py_compile"}

    if ext == ".json":
        try:
            json.loads(fp.read_text(encoding="utf-8"))
            return {"ok": True, "checker": "json"}
        except json.JSONDecodeError as je:
            return {"ok": False, "checker": "json", "issues": [f"JSON-fejl linje {je.lineno}, kolonne {je.colno}: {je.msg}. Tjek kommaer og anførselstegn."]}

    if ext in (".yaml", ".yml"):
        raw = fp.read_text(encoding="utf-8")
        try:
            import yaml  # type: ignore
            yaml.safe_load(raw)
            return {"ok": True, "checker": "yaml"}
        except ImportError:
            py_exe = SANDBOX_VENV_DIR / ("Scripts/python.exe" if is_windows() else "bin/python3")
            if py_exe.exists():
                try:
                    r = subprocess.run(
                        [str(py_exe), "-c", "import sys, yaml; yaml.safe_load(open(sys.argv[1], encoding='utf-8'))", str(fp)],
                        capture_output=True, text=True, timeout=5,
                    )
                    if r.returncode == 0:
                        return {"ok": True, "checker": "yaml"}
                    msg = (r.stderr or r.stdout).strip().splitlines()[-1][:220]
                    return {"ok": False, "checker": "yaml", "issues": [f"YAML-fejl: {msg}"]}
                except Exception:
                    return None
        except Exception as ye:
            return {"ok": False, "checker": "yaml", "issues": [f"YAML-fejl: {ye}"]}
    return None


def _closest_line_hint(text: str, needle: str) -> str:
    target_first = next((ln.strip() for ln in needle.splitlines() if ln.strip()), "")
    if not target_first:
        return ""
    best_ln, best_ratio, best_txt = 0, 0.0, ""
    for idx, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not s:
            continue
        r = difflib.SequenceMatcher(None, target_first, s).ratio()
        if r > best_ratio:
            best_ratio, best_ln, best_txt = r, idx, line.rstrip()[:120]
    if best_ratio >= 0.45:
        return f" Nærmeste linje er {best_ln}: {best_txt!r}"
    return ""


def _resolve_read_root(workspace_root: pathlib.Path, rel_path: str) -> tuple[pathlib.Path, str, bool]:
    """Allows read-only access to /opt/skills/* mapped to SKILLS_ROOT, else confines to workspace_root."""
    raw = (rel_path or ".").strip()
    if raw == "/opt/skills" or raw.startswith("/opt/skills/"):
        sub = raw[len("/opt/skills") :].lstrip("/") or "."
        SKILLS_ROOT.mkdir(parents=True, exist_ok=True)
        return SKILLS_ROOT, sub, True
    return workspace_root, raw, False


def _grep_files_impl(
    root: pathlib.Path,
    pattern: str,
    rel_path: str = ".",
    *,
    glob_pat: str = "",
    context_lines: int = 1,
    max_matches: int = 50,
    prefix: str = "",
) -> dict[str, Any]:
    import fnmatch
    target = _resolve_confined(root, rel_path)
    if not pattern:
        raise ValueError("Empty search pattern")
    rx = re.compile(pattern, re.IGNORECASE)
    ctx_n = max(0, min(int(context_lines), 3))
    cap = max(1, min(int(max_matches), 50))
    matches: list[dict[str, Any]] = []
    root_real = pathlib.Path(os.path.realpath(root))

    def _scan_file(fp: pathlib.Path) -> bool:
        if fp.is_symlink():
            return False
        if glob_pat and not fnmatch.fnmatch(fp.name, glob_pat):
            return False
        try:
            if fp.stat().st_size > 2 * 1024 * 1024:
                return False
            from collections import deque
            from itertools import islice
            rel = prefix + str(fp.relative_to(root_real)).replace("\\", "/")
            with fp.open(encoding="utf-8", errors="ignore") as stream:
                # Match str.splitlines(), including embedded Unicode separators.
                lines = (line for raw in stream for line in raw.splitlines())
                window = deque(islice(lines, ctx_n + 1))
                previous = deque(maxlen=ctx_n)
                number = 0
                while window:
                    line = window.popleft()
                    number += 1
                    if rx.search(line):
                        entry = {"path": rel, "line": number, "text": line[:260]}
                        if previous:
                            entry["before"] = list(previous)
                        if window:
                            entry["after"] = [s[:200] for s in window]
                        matches.append(entry)
                        if len(matches) >= cap:
                            return True
                    previous.append(line[:200])
                    following = next(lines, None)
                    if following is not None:
                        window.append(following)
        except OSError:
            return False
        return False

    if target.is_file():
        trunc = _scan_file(target)
        return {"pattern": pattern, "match_count": len(matches), "matches": matches, "truncated": trunc}

    for cur_root, dirs, files in os.walk(target, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in (".git", ".venv", "__pycache__", "node_modules"))
        for fn in sorted(files):
            if _scan_file(pathlib.Path(cur_root) / fn):
                return {"pattern": pattern, "match_count": len(matches), "matches": matches, "truncated": True}
    return {"pattern": pattern, "match_count": len(matches), "matches": matches, "truncated": False}


def _find_files_impl(
    root: pathlib.Path,
    pattern: str = "*",
    rel_path: str = ".",
    *,
    max_results: int = 100,
    prefix: str = "",
) -> dict[str, Any]:
    import fnmatch
    target = _resolve_confined(root, rel_path)
    root_real = pathlib.Path(os.path.realpath(root))
    pat = (pattern or "*").strip()
    cap = max(1, min(int(max_results), 100))
    found: list[dict[str, Any]] = []
    truncated = False
    for cur_root, dirs, files in os.walk(target, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in (".git", ".venv", "__pycache__", "node_modules"))
        for fn in sorted(files):
            fp = pathlib.Path(cur_root) / fn
            if fp.is_symlink():
                continue
            rel = str(fp.relative_to(root_real)).replace("\\", "/")
            if pat == "*" or fnmatch.fnmatch(fn, pat) or fnmatch.fnmatch(rel, pat) or (pat.lower() in rel.lower()):
                try:
                    sz = fp.lstat().st_size
                except OSError:
                    sz = 0
                found.append({"path": prefix + rel, "size": sz})
                if len(found) >= cap:
                    truncated = True
                    break
        if truncated:
            break
    return {"pattern": pat, "count": len(found), "files": found, "truncated": truncated}


def _edit_file_impl(
    root: pathlib.Path, rel_path: str, old_text: str, new_text: str, *, enforce_quota: bool = False
) -> dict[str, Any]:
    if not old_text:
        raise ValueError("old_text must not be empty")
    target = _resolve_confined(root, rel_path)
    if target.is_symlink():
        raise ValueError("Refusing to edit symlink")
    if not target.is_file():
        raise FileNotFoundError(f"File not found: {rel_path}")
    cur = target.read_text(encoding="utf-8")
    count = cur.count(old_text)
    if count == 0:
        hint = _closest_line_hint(cur, old_text)
        raise ValueError(f"old_text not found in {rel_path}.{hint}")
    if count > 1:
        hit_lines: list[int] = []
        pos = 0
        while True:
            idx = cur.find(old_text, pos)
            if idx == -1:
                break
            hit_lines.append(cur.count("\n", 0, idx) + 1)
            pos = idx + max(1, len(old_text))
        raise ValueError(
            f"old_text matched {count} times in {rel_path} at lines {hit_lines}; include more surrounding lines for a unique match."
        )
    idx = cur.index(old_text)
    start_ln = cur.count("\n", 0, idx) + 1
    end_ln = start_ln + new_text.count("\n")
    updated = cur[:idx] + new_text + cur[idx + len(old_text) :]
    raw_bytes = updated.encode("utf-8")
    if len(raw_bytes) > MAX_WRITE_BYTES:
        raise ValueError(f"File too large ({len(raw_bytes)} > {MAX_WRITE_BYTES} bytes)")
    if enforce_quota and (_dir_size(root) - len(cur.encode("utf-8")) + len(raw_bytes) > MAX_WORKSPACE_BYTES):
        raise ValueError(f"Sandbox workspace quota exceeded ({MAX_WORKSPACE_BYTES // (1024 * 1024)} MiB)")
    target.write_bytes(raw_bytes)
    rel = str(target.relative_to(pathlib.Path(os.path.realpath(root)))).replace("\\", "/")
    diff_lines = make_unified_diff(cur, updated, rel).splitlines()
    short_diff = "\n".join(diff_lines[:24])
    if len(diff_lines) > 24:
        short_diff += f"\n... ({len(diff_lines) - 24} more diff lines)"
    out: dict[str, Any] = {
        "path": rel,
        "action": "edited",
        "lines_changed": f"{start_ln}-{end_ln}",
        "diff": short_diff,
        "status": "ok",
    }
    lint = _lint_file(target)
    if lint is not None:
        out["lint"] = lint
    return out


def _write_file_impl(root: pathlib.Path, rel_path: str, content: str, *, enforce_quota: bool = False) -> dict[str, Any]:
    raw_bytes = content.encode("utf-8")
    if len(raw_bytes) > MAX_WRITE_BYTES:
        raise ValueError(f"File too large ({len(raw_bytes)} > {MAX_WRITE_BYTES} bytes)")
    target = _resolve_confined(root, rel_path, allow_new=True)
    if target.is_symlink():
        raise ValueError("Refusing to write through symlink")
    if enforce_quota and (_dir_size(root) + len(raw_bytes) > MAX_WORKSPACE_BYTES):
        raise ValueError(f"Sandbox workspace quota exceeded ({MAX_WORKSPACE_BYTES // (1024 * 1024)} MiB)")
    target.parent.mkdir(parents=True, exist_ok=True)
    existed = target.exists() and target.is_file()
    target.write_bytes(raw_bytes)
    rel = str(target.relative_to(pathlib.Path(os.path.realpath(root)))).replace("\\", "/")
    out: dict[str, Any] = {
        "path": rel,
        "bytes": len(raw_bytes),
        "lines": content.count("\n") + (1 if content and not content.endswith("\n") else 0),
        "action": "updated" if existed else "created",
        "status": "ok",
    }
    if target.suffix.lower() in (".py", ".json", ".yaml", ".yml"):
        lint = _lint_file(target)
        if lint is not None and not lint.get("ok"):
            out["lint"] = lint
    return out


def _apply_patch_impl(
    root: pathlib.Path, rel_path: str, old_str: str, new_str: str, *, enforce_quota: bool = False
) -> dict[str, Any]:
    res = _edit_file_impl(root, rel_path, old_str, new_str, enforce_quota=enforce_quota)
    res["action"] = "patched"
    return res


def _preview_write(root: pathlib.Path, rel_path: str, content: str) -> str:
    target = _resolve_confined(root, rel_path, allow_new=True)
    old_text = target.read_text(encoding="utf-8", errors="replace") if target.exists() and target.is_file() else ""
    rel = str(target.relative_to(pathlib.Path(os.path.realpath(root)))).replace("\\", "/")
    return make_unified_diff(old_text, content, rel) or f"(new/identical file: {rel}, {len(content.encode('utf-8'))} bytes)"


def _preview_patch(root: pathlib.Path, rel_path: str, old_str: str, new_str: str) -> str:
    target = _resolve_confined(root, rel_path)
    cur = target.read_text(encoding="utf-8")
    if cur.count(old_str) != 1:
        return f"Patch preview warning: match count = {cur.count(old_str)} in {rel_path}"
    updated = cur.replace(old_str, new_str, 1)
    rel = str(target.relative_to(pathlib.Path(os.path.realpath(root)))).replace("\\", "/")
    return make_unified_diff(cur, updated, rel)


def _probe_systemd_memcap() -> bool:
    if not is_linux() or not shutil.which("systemd-run"):
        return False
    try:
        r = subprocess.run(
            [
                "systemd-run", "--user", "--scope", "--quiet",
                "-p", f"MemoryHigh={MAX_CMD_PHYS_HIGH}",
                "-p", f"MemoryMax={MAX_CMD_PHYS_MEM}",
                "-p", f"MemorySwapMax={MAX_CMD_PHYS_SWAP}",
                "--", "/bin/true",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        return r.returncode == 0
    except Exception:
        return False


def docker_is_available() -> tuple[bool, str]:
    """Checks whether Docker CLI is installed and Docker daemon is reachable."""
    if not shutil.which("docker"):
        return False, "Docker CLI ikke fundet i PATH"
    try:
        r = subprocess.run(
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=5,
        )
        if r.returncode == 0 and r.stdout.strip():
            return True, f"Docker {r.stdout.strip()}"
        return False, (r.stderr or r.stdout or "Docker daemon svarer ikke").strip()[:200]
    except Exception as e:
        return False, str(e)


def docker_image_exists(image: str = DOCKER_SANDBOX_IMAGE) -> bool:
    if not shutil.which("docker"):
        return False
    try:
        r = subprocess.run(
            ["docker", "image", "inspect", image],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        return r.returncode == 0
    except Exception:
        return False


def detect_sandbox_engine() -> str:
    if is_windows():
        return "docker" if shutil.which("docker") else "unavailable"
    return "bubblewrap" if is_linux() and shutil.which("bwrap") else "unavailable"


def _file_info(fp: pathlib.Path, root_real: pathlib.Path) -> dict[str, Any]:
    st = fp.lstat()
    ext = fp.suffix.lower()
    rel = str(fp.relative_to(root_real)).replace("\\", "/")
    return {
        "name": fp.name,
        "path": rel,
        "size": st.st_size,
        "ext": ext,
        "is_image": ext in _IMAGE_EXTS,
        "is_text": ext in _TEXT_EXTS,
        "is_csv": ext in (".csv", ".tsv"),
        "mtime": st.st_mtime,
    }


def _kill_proc_tree(proc: subprocess.Popen[str]) -> None:
    if is_windows():
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=4,
            )
        except Exception:
            try:
                proc.kill()
            except OSError:
                pass
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass


class ChatSandbox:
    """Isolated, persistent per-chat airlock (Linux: bwrap + sandbox_venv; Windows: hardened Docker)."""

    def __init__(self, chat_id: str, root_dir: pathlib.Path, *, use_systemd_memcap: bool) -> None:
        if not _SAFE_CHAT_ID_RE.match(chat_id):
            raise ValueError(f"Invalid chat_id for sandbox: {chat_id!r}")
        self.chat_id = chat_id
        self.engine = detect_sandbox_engine()
        self.use_systemd_memcap = use_systemd_memcap
        self.base_dir = root_dir / chat_id
        self.workspace_dir = self.base_dir / "workspace"
        self.uploads_dir = self.workspace_dir / "uploads"
        self.outputs_dir = self.workspace_dir / "outputs"
        self.tmp_dir = self.base_dir / "tmp"
        self.meta_file = self.base_dir / ".meta.json"
        self._lock = threading.Lock()
        self._active_procs: set[subprocess.Popen[str]] = set()
        self._active_containers: set[str] = set()
        self.ensure_dirs()
        self.touch()

    def ensure_dirs(self) -> None:
        self.base_dir.mkdir(parents=True, exist_ok=True)
        if not is_windows():
            try:
                os.chmod(self.base_dir, 0o700)
            except OSError:
                pass
        for d in (self.workspace_dir, self.uploads_dir, self.outputs_dir, self.tmp_dir):
            d.mkdir(parents=True, exist_ok=True)
            if not is_windows():
                try:
                    os.chmod(d, 0o700)
                except OSError:
                    pass

    def touch(self) -> None:
        now = time.time()
        meta = {"chat_id": self.chat_id, "created_at": now, "last_accessed": now}
        if self.meta_file.exists():
            try:
                old = json.loads(self.meta_file.read_text(encoding="utf-8"))
                meta["created_at"] = float(old.get("created_at", now))
            except Exception:
                pass
        try:
            self.meta_file.write_text(json.dumps(meta), encoding="utf-8")
        except OSError:
            pass

    def get_meta(self) -> dict[str, Any]:
        if self.meta_file.exists():
            try:
                return json.loads(self.meta_file.read_text(encoding="utf-8"))
            except Exception:
                pass
        now = time.time()
        return {"chat_id": self.chat_id, "created_at": now, "last_accessed": now}

    def kill_active(self) -> None:
        with self._lock:
            procs = list(self._active_procs)
            containers = list(self._active_containers)
            self._active_procs.clear()
            self._active_containers.clear()
        for cname in containers:
            try:
                subprocess.run(["docker", "rm", "-f", cname], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4)
            except Exception:
                pass
        for p in procs:
            _kill_proc_tree(p)
            try:
                p.wait(timeout=2)
            except Exception:
                pass

    def reset(self) -> dict[str, Any]:
        self.kill_active()
        if self.base_dir.exists():
            shutil.rmtree(self.base_dir, ignore_errors=True)
        self.ensure_dirs()
        self.touch()
        return {"ok": True, "engine": self.engine, "files": []}

    def used_bytes(self) -> int:
        self.ensure_dirs()
        return _dir_size(self.workspace_dir)

    def upload_file(self, filename: str, data: bytes) -> dict[str, Any]:
        return self.upload_file_stream(filename, io.BytesIO(data), len(data))

    def upload_file_stream(self, filename: str, src: Any, length: int, chunk_size: int = 1024 * 1024) -> dict[str, Any]:
        self.ensure_dirs()
        self.touch()
        if length < 0 or length > MAX_UPLOAD_BYTES:
            raise ValueError(f"File exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MiB upload limit")
        cur_used = _dir_size(self.workspace_dir)
        if cur_used + length > MAX_WORKSPACE_BYTES:
            raise ValueError(f"Sandbox quota exceeded ({MAX_WORKSPACE_BYTES // (1024 * 1024)} MiB)")
        safe = sanitize_filename(filename)
        dest = _resolve_confined(self.workspace_dir, f"uploads/{safe}", allow_new=True)
        if dest.is_symlink():
            raise ValueError("Refusing to overwrite symlink")
        tmp = dest.parent / f".upload.{uuid.uuid4().hex}.tmp"
        written = 0
        rem = length
        try:
            with open(tmp, "wb") as fout:
                while rem > 0:
                    chunk = src.read(min(rem, chunk_size))
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > MAX_UPLOAD_BYTES:
                        raise ValueError(f"File exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MiB upload limit")
                    if cur_used + written > MAX_WORKSPACE_BYTES:
                        raise ValueError(f"Sandbox quota exceeded ({MAX_WORKSPACE_BYTES // (1024 * 1024)} MiB)")
                    fout.write(chunk)
                    rem -= len(chunk)
            os.replace(tmp, dest)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
        info = _file_info(dest, pathlib.Path(os.path.realpath(self.workspace_dir)))
        info["sandbox_path"] = f"/workspace/{info['path']}"
        return info

    def delete_file(self, rel_path: str) -> bool:
        self.ensure_dirs()
        self.touch()
        target = _resolve_confined(self.workspace_dir, rel_path)
        if target.is_symlink() or not target.is_file():
            return False
        target.unlink()
        return True

    def prompt_uploads(self) -> list[dict[str, Any]]:
        """Match the first 40 displayed uploads without scanning outputs or temporary files."""
        self.ensure_dirs()
        ws = self.workspace_dir.resolve()
        root = ws / "uploads"
        if root.is_symlink():
            return []
        items = []
        for cur, dirs, files in os.walk(root, followlinks=False):
            dirs[:] = sorted(d for d in dirs if d not in (".muse_tmp", "__pycache__"))
            for name in sorted(files):
                fp = pathlib.Path(cur) / name
                try:
                    if not fp.is_symlink():
                        items.append(_file_info(fp, ws))
                except OSError:
                    continue
                if len(items) == 40:
                    return items
        return items

    def list_categorized(self) -> dict[str, Any]:
        self.ensure_dirs()
        ws_real = pathlib.Path(os.path.realpath(self.workspace_dir))
        uploads, outputs, workspace = [], [], []
        for cur_root, dirs, files in os.walk(ws_real, followlinks=False):
            dirs[:] = sorted(d for d in dirs if d not in (".muse_tmp", "__pycache__"))
            for fn in sorted(files):
                fp = pathlib.Path(cur_root) / fn
                if fp.is_symlink():
                    continue
                try:
                    info = _file_info(fp, ws_real)
                except OSError:
                    continue
                if info["path"].startswith("uploads/"):
                    uploads.append(info)
                elif info["path"].startswith("outputs/"):
                    outputs.append(info)
                else:
                    workspace.append(info)
        return {
            "uploads": uploads,
            "outputs": outputs,
            "workspace": workspace,
            "used_bytes": _dir_size(self.workspace_dir),
            "quota_bytes": MAX_WORKSPACE_BYTES,
        }

    def list_workspace_files(self) -> list[dict[str, Any]]:
        cat = self.list_categorized()
        return cat["uploads"] + cat["outputs"] + cat["workspace"]

    def export_file(self, rel_path: str, dest_name: str | None = None) -> dict[str, Any]:
        self.ensure_dirs()
        self.touch()
        src = _resolve_confined(self.workspace_dir, rel_path)
        if src.is_symlink() or not src.is_file():
            raise FileNotFoundError(f"File not found: {rel_path}")
        safe_dest = sanitize_filename(dest_name or src.name)
        dst = _resolve_confined(self.workspace_dir, f"outputs/{safe_dest}", allow_new=True)
        if dst.is_symlink():
            raise ValueError("Refusing to write through symlink")
        if src != dst:
            shutil.copy2(src, dst)
        info = _file_info(dst, pathlib.Path(os.path.realpath(self.workspace_dir)))
        info["sandbox_path"] = f"/workspace/{info['path']}"
        return info

    def create_zip_file(self, scope: str = "outputs", zip_name: str = "outputs.zip", paths: list[str] | None = None) -> dict[str, Any]:
        self.ensure_dirs()
        self.touch()
        safe_zip = sanitize_filename(zip_name or "archive.zip")
        if not safe_zip.lower().endswith(".zip"):
            safe_zip += ".zip"
        dst = _resolve_confined(self.workspace_dir, f"outputs/{safe_zip}", allow_new=True)
        if dst.is_symlink():
            raise ValueError("Refusing to write through symlink")
        ws_real = pathlib.Path(os.path.realpath(self.workspace_dir))
        dst_real = pathlib.Path(os.path.realpath(dst))
        members = self._collect_zip_members(ws_real, scope=scope, paths=paths, exclude=dst_real)
        if not members:
            raise ValueError("Ingen filer fundet at pakke i ZIP-arkivet.")
        with zipfile.ZipFile(dst, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for fp, arcname in members:
                zf.write(fp, arcname)
        info = _file_info(dst, ws_real)
        info["sandbox_path"] = f"/workspace/{info['path']}"
        info["member_count"] = len(members)
        return info

    def build_zip_to_temp(self, scope: str = "all") -> tuple[pathlib.Path, str]:
        self.ensure_dirs()
        self.touch()
        ws_real = pathlib.Path(os.path.realpath(self.workspace_dir))
        members = self._collect_zip_members(ws_real, scope=scope)
        fd, tmp_name = tempfile.mkstemp(prefix="muse_dl_", suffix=".zip")
        os.close(fd)
        tmp_path = pathlib.Path(tmp_name)
        try:
            with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for fp, arcname in members:
                    zf.write(fp, arcname)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
        fname = f"muse_{self.chat_id[:8]}_{'outputs' if scope == 'outputs' else 'workspace'}.zip"
        return tmp_path, fname

    def build_zip_bytes(self, scope: str = "all") -> tuple[bytes, str]:
        tmp_path, fname = self.build_zip_to_temp(scope=scope)
        try:
            return tmp_path.read_bytes(), fname
        finally:
            tmp_path.unlink(missing_ok=True)

    def _collect_zip_members(
        self,
        ws_real: pathlib.Path,
        *,
        scope: str = "outputs",
        paths: list[str] | None = None,
        exclude: pathlib.Path | None = None,
    ) -> list[tuple[pathlib.Path, str]]:
        members: list[tuple[pathlib.Path, str]] = []
        if paths:
            for raw in paths:
                fp = _resolve_confined(ws_real, raw)
                if fp.is_symlink() or not fp.is_file():
                    continue
                if exclude and fp == exclude:
                    continue
                rel = fp.relative_to(ws_real).as_posix()
                if rel.startswith("/") or ".." in rel.split("/"):
                    continue
                members.append((fp, rel))
            return members

        base = self.outputs_dir if scope == "outputs" else ws_real
        for cur_root, dirs, files in os.walk(base, followlinks=False):
            dirs[:] = sorted(d for d in dirs if d not in (".muse_tmp", "__pycache__"))
            for fn in sorted(files):
                fp = pathlib.Path(cur_root) / fn
                if fp.is_symlink():
                    continue
                try:
                    fp_real = pathlib.Path(os.path.realpath(fp))
                except OSError:
                    continue
                if not fp_real.is_relative_to(ws_real) or (exclude and fp_real == exclude):
                    continue
                if not fp_real.is_file():
                    continue
                rel = fp_real.relative_to(ws_real).as_posix()
                if rel.startswith("/") or ".." in rel.split("/"):
                    continue
                members.append((fp_real, rel))
        return members

    def resolve_binary_confined(self, rel_path: str) -> tuple[pathlib.Path, str, str]:
        self.ensure_dirs()
        root_real = pathlib.Path(os.path.realpath(self.workspace_dir))
        raw = (rel_path or "").strip()
        if raw.startswith("/workspace/"):
            raw = raw[len("/workspace/") :]
        if raw and not os.path.isabs(raw):
            cand = root_real / raw
            if cand.is_symlink():
                raise ValueError("Refusing to serve symlink")
            cur = root_real
            for part in pathlib.PurePosixPath(raw.replace("\\", "/")).parts:
                if part in ("", "."):
                    continue
                cur = cur / part
                if cur.is_symlink():
                    raise ValueError("Refusing to traverse symlink")
        target = _resolve_confined(self.workspace_dir, rel_path)
        if target.is_symlink() or not target.is_file():
            raise FileNotFoundError(f"File not found: {rel_path}")
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        return target, sanitize_filename(target.name), ctype

    def read_binary_confined(self, rel_path: str) -> tuple[bytes, str, str]:
        target, fname, ctype = self.resolve_binary_confined(rel_path)
        return target.read_bytes(), fname, ctype

    def list_dir(self, rel_path: str = ".") -> dict[str, Any]:
        self.ensure_dirs(); self.touch()
        root, sub, is_skills = _resolve_read_root(self.workspace_dir, rel_path)
        res = _list_dir_impl(root, sub)
        if is_skills:
            res["path"] = "/opt/skills" if sub == "." else f"/opt/skills/{sub}"
            for e in res.get("entries", []):
                e["path"] = f"/opt/skills/{e['path']}"
        return res

    def read_file(self, rel_path: str, max_bytes: int = MAX_READ_BYTES) -> dict[str, Any]:
        self.ensure_dirs(); self.touch()
        root, sub, is_skills = _resolve_read_root(self.workspace_dir, rel_path)
        res = _read_file_impl(root, sub, max_bytes=max_bytes)
        if is_skills:
            res["path"] = f"/opt/skills/{res['path']}"
        return res

    def search_files(self, pattern: str, rel_path: str = ".") -> dict[str, Any]:
        return self.grep_files(pattern, rel_path)

    def grep_files(
        self, pattern: str, rel_path: str = ".", *, glob_pat: str = "", context_lines: int = 1, max_matches: int = 50
    ) -> dict[str, Any]:
        self.ensure_dirs(); self.touch()
        root, sub, is_skills = _resolve_read_root(self.workspace_dir, rel_path)
        return _grep_files_impl(
            root, pattern, sub, glob_pat=glob_pat, context_lines=context_lines,
            max_matches=max_matches, prefix=("/opt/skills/" if is_skills else ""),
        )

    def find_files(self, pattern: str = "*", rel_path: str = ".", *, max_results: int = 100) -> dict[str, Any]:
        self.ensure_dirs(); self.touch()
        root, sub, is_skills = _resolve_read_root(self.workspace_dir, rel_path)
        return _find_files_impl(
            root, pattern, sub, max_results=max_results, prefix=("/opt/skills/" if is_skills else ""),
        )

    def write_file(self, rel_path: str, content: str) -> dict[str, Any]:
        self.ensure_dirs(); self.touch()
        return _write_file_impl(self.workspace_dir, rel_path, content, enforce_quota=True)

    def edit_file(self, rel_path: str, old_text: str, new_text: str) -> dict[str, Any]:
        self.ensure_dirs(); self.touch()
        return _edit_file_impl(self.workspace_dir, rel_path, old_text, new_text, enforce_quota=True)

    def apply_patch(self, rel_path: str, old_str: str, new_str: str) -> dict[str, Any]:
        self.ensure_dirs(); self.touch()
        return _apply_patch_impl(self.workspace_dir, rel_path, old_str, new_str, enforce_quota=True)

    def preview_write(self, rel_path: str, content: str) -> str:
        self.ensure_dirs()
        return _preview_write(self.workspace_dir, rel_path, content)

    def preview_patch(self, rel_path: str, old_str: str, new_str: str) -> str:
        self.ensure_dirs()
        return _preview_patch(self.workspace_dir, rel_path, old_str, new_str)

    def build_docker_cmd(self, command: str, *, allow_network: bool = False, container_name: str | None = None) -> list[str]:
        """Builds a hardened ephemeral Docker airlock command mounting ONLY this chat's /workspace."""
        cname = container_name or f"muse-sb-{self.chat_id[:8]}-{uuid.uuid4().hex[:6]}"
        ws_host = str(pathlib.Path(os.path.realpath(self.workspace_dir)))
        return [
            "docker", "run", "--rm",
            "--name", cname,
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--pids-limit=128",
            f"--memory={MAX_CMD_DOCKER_MEM}",
            f"--memory-swap={MAX_CMD_DOCKER_MEM}",
            "--tmpfs", "/tmp:rw,nosuid,size=128m",
            "--user", "1000:1000",
            "--network=bridge" if allow_network else "--network=none",
            "-e", "HOME=/workspace",
            "-e", "TMPDIR=/tmp",
            "-e", "LANG=C.UTF-8",
            "-e", "OPENBLAS_NUM_THREADS=1",
            "-e", "OMP_NUM_THREADS=1",
            "-e", "MKL_NUM_THREADS=1",
            "-e", "NUMEXPR_NUM_THREADS=1",
            "-e", "MPLBACKEND=Agg",
            "-e", "MPLCONFIGDIR=/tmp/mplconfig",
            "-w", "/workspace",
            "-v", f"{ws_host}:/workspace:rw",
            "-v", f"{SKILLS_ROOT.resolve()}:/opt/skills:ro",
            DOCKER_SANDBOX_IMAGE,
            "bash", "-lc", f"mkdir -p /tmp/mplconfig && {command}",
        ]

    def _run_docker(self, command: str, timeout_s: int, *, allow_network: bool) -> dict[str, Any]:
        # Fail closed on Windows: NEVER fall back to Host PC execution.
        ok, info = docker_is_available()
        if not ok:
            raise RuntimeError(f"{DOCKER_NOT_RUNNING_MSG} ({info})")
        if not docker_image_exists(DOCKER_SANDBOX_IMAGE):
            raise RuntimeError(
                f"Sandkasse-image '{DOCKER_SANDBOX_IMAGE}' er ikke bygget endnu. "
                "Kør install.ps1 igen eller: docker build -t muse-glimmer-sandbox:latest -f docker/Dockerfile.sandbox ."
            )

        cname = f"muse-sb-{self.chat_id[:8]}-{uuid.uuid4().hex[:6]}"
        full_cmd = self.build_docker_cmd(command, allow_network=allow_network, container_name=cname)
        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "errors": "replace",
        }
        if is_windows():
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        else:
            popen_kwargs["preexec_fn"] = os.setsid

        proc = subprocess.Popen(full_cmd, **popen_kwargs)
        with self._lock:
            self._active_procs.add(proc)
            self._active_containers.add(cname)
        timed_out = False
        try:
            stdout, stderr = proc.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                subprocess.run(["docker", "rm", "-f", cname], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
            except Exception:
                pass
            _kill_proc_tree(proc)
            stdout, stderr = proc.communicate(timeout=3)
        finally:
            with self._lock:
                self._active_procs.discard(proc)
                self._active_containers.discard(cname)

        ws_bytes = _dir_size(self.workspace_dir)
        quota_note = ""
        if ws_bytes > MAX_WORKSPACE_BYTES:
            quota_note = f"\n[warning: workspace size {ws_bytes // (1024 * 1024)} MiB exceeded {MAX_WORKSPACE_BYTES // (1024 * 1024)} MiB quota]"

        return {
            "command": command,
            "returncode": -1 if timed_out else proc.returncode,
            "timed_out": timed_out,
            "network": allow_network,
            "engine": "docker",
            "mem_cap": f"docker {MAX_CMD_DOCKER_MEM} (no swap, pids=128, ro-root)",
            "stdout": _truncate(stdout),
            "stderr": _truncate(stderr + quota_note),
        }

    def run_command(self, command: str, timeout_s: int = DEFAULT_CMD_TIMEOUT_S, *, allow_network: bool = False) -> dict[str, Any]:
        self.ensure_dirs()
        self.touch()
        timeout_s = max(1, min(int(timeout_s), 120))

        # Windows -> hardened Docker airlock (fail-closed)
        if is_windows():
            if self.engine != "docker":
                raise RuntimeError(DOCKER_NOT_RUNNING_MSG)
            return self._run_docker(command, timeout_s, allow_network=allow_network)

        # Linux -> Bubblewrap airlock (fail-closed, NEVER fall back to Host PC)
        if not is_linux() or self.engine != "bubblewrap":
            raise RuntimeError("bubblewrap (bwrap) is not available — refusing to execute on host PC")

        bwrap_cmd = [
            "bwrap",
            "--unshare-all",
            "--die-with-parent",
            "--new-session",
            "--cap-drop", "ALL",
            "--clearenv",
            "--ro-bind", "/usr", "/usr",
            "--ro-bind", str(SKILLS_ROOT), "/opt/skills",
            "--symlink", "usr/lib", "/lib",
            "--symlink", "usr/lib64", "/lib64",
            "--symlink", "usr/bin", "/bin",
            "--symlink", "usr/sbin", "/sbin",
            "--proc", "/proc",
            "--dev", "/dev",
            "--bind", str(self.workspace_dir), "/workspace",
            "--bind", str(self.tmp_dir), "/tmp",
            "--setenv", "HOME", "/workspace",
            "--setenv", "TMPDIR", "/tmp",
            "--setenv", "LANG", "C.UTF-8",
            "--setenv", "OPENBLAS_NUM_THREADS", "1",
            "--setenv", "OMP_NUM_THREADS", "1",
            "--setenv", "MKL_NUM_THREADS", "1",
            "--setenv", "NUMEXPR_NUM_THREADS", "1",
            "--setenv", "MPLBACKEND", "Agg",
            "--setenv", "MPLCONFIGDIR", "/tmp/mplconfig",
            "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
            "--setenv", "MALLOC_ARENA_MAX", "1",
            "--chdir", "/workspace",
        ]

        path_val = "/usr/local/bin:/usr/bin:/bin"
        py_dir = _discover_sandbox_py_dir()
        py_bin = "/usr/bin/python3"
        if py_dir is not None and py_dir.exists() and SANDBOX_VENV_DIR.exists():
            # Mount ONLY the Python 3.12 runtime and sandbox_venv read-only (0 access to /home/$USER)
            site_pkgs = next(SANDBOX_VENV_DIR.glob("lib/python*/site-packages"), None)
            if site_pkgs is not None:
                rel_sp = site_pkgs.relative_to(SANDBOX_VENV_DIR).as_posix()
                bwrap_cmd += [
                    "--ro-bind", str(py_dir), "/opt/python3.12",
                    "--ro-bind", str(SANDBOX_VENV_DIR), "/opt/sandbox_venv",
                    "--setenv", "VIRTUAL_ENV", "/opt/sandbox_venv",
                    "--setenv", "PYTHONPATH", f"/opt/sandbox_venv/{rel_sp}",
                ]
                if (py_dir / "bin" / "python3").exists():
                    path_val = "/opt/sandbox_venv/bin:/opt/python3.12/bin:/usr/local/bin:/usr/bin:/bin"
                    py_bin = "/opt/python3.12/bin/python3"
        bwrap_cmd += ["--setenv", "PATH", path_val]

        for opt in ("/etc/alternatives", "/etc/ld.so.cache", "/etc/fonts", "/etc/texlive", "/var/lib/texmf"):
            if os.path.exists(opt):
                bwrap_cmd += ["--ro-bind", opt, opt]
        if allow_network:
            bwrap_cmd.append("--share-net")
            for opt in ("/etc/resolv.conf", "/etc/hosts", "/etc/nsswitch.conf", "/etc/ssl", "/etc/pki", "/etc/ca-certificates"):
                if os.path.exists(opt):
                    bwrap_cmd += ["--ro-bind", opt, opt]
        bwrap_cmd += ["--remount-ro", "/"]

        limiter_py = (
            "import os, resource, sys\n"
            "os.makedirs('/tmp/mplconfig', exist_ok=True)\n"
            f"resource.setrlimit(resource.RLIMIT_AS, ({MAX_CMD_RLIMIT_AS_BYTES}, {MAX_CMD_RLIMIT_AS_BYTES}))\n"
            f"resource.setrlimit(resource.RLIMIT_FSIZE, ({MAX_CMD_FSIZE_BYTES}, {MAX_CMD_FSIZE_BYTES}))\n"
            f"resource.setrlimit(resource.RLIMIT_CPU, ({MAX_CMD_CPU_S}, {MAX_CMD_CPU_S}))\n"
            "os.execv('/bin/bash', ['/bin/bash', '-lc', sys.argv[1]])\n"
        )
        bwrap_cmd += ["--", py_bin, "-c", limiter_py, command]

        if self.use_systemd_memcap:
            full_cmd = [
                "systemd-run", "--user", "--scope", "--quiet",
                "-p", f"MemoryHigh={MAX_CMD_PHYS_HIGH}",
                "-p", f"MemoryMax={MAX_CMD_PHYS_MEM}",
                "-p", f"MemorySwapMax={MAX_CMD_PHYS_SWAP}",
                "--",
            ] + bwrap_cmd
        else:
            full_cmd = bwrap_cmd

        def _sandbox_preexec() -> None:
            os.setsid()
            try:
                with open("/proc/self/oom_score_adj", "w", encoding="utf-8") as _of:
                    _of.write("900")
            except OSError:
                pass

        proc = subprocess.Popen(
            full_cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            preexec_fn=_sandbox_preexec,
        )
        with self._lock:
            self._active_procs.add(proc)
        timed_out = False
        try:
            stdout, stderr = proc.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_proc_tree(proc)
            stdout, stderr = proc.communicate(timeout=3)
        finally:
            with self._lock:
                self._active_procs.discard(proc)

        ws_bytes = _dir_size(self.workspace_dir)
        quota_note = ""
        if ws_bytes > MAX_WORKSPACE_BYTES:
            quota_note = f"\n[warning: workspace size {ws_bytes // (1024 * 1024)} MiB exceeded {MAX_WORKSPACE_BYTES // (1024 * 1024)} MiB quota]"

        return {
            "command": command,
            "returncode": -1 if timed_out else proc.returncode,
            "timed_out": timed_out,
            "network": allow_network,
            "engine": "bubblewrap",
            "mem_cap": f"systemd {MAX_CMD_PHYS_HIGH}/{MAX_CMD_PHYS_MEM} + swap {MAX_CMD_PHYS_SWAP} + RLIMIT_AS 3G" if self.use_systemd_memcap else "RLIMIT_AS 3G (fallback)",
            "stdout": _truncate(stdout),
            "stderr": _truncate(stderr + quota_note),
        }


class SandboxManager:
    """Manages persistent per-chat airlock sandboxes (bwrap on Linux, Docker on Windows) with TTL expiration."""

    def __init__(self, root_dir: pathlib.Path = SANDBOXES_ROOT) -> None:
        self.root_dir = root_dir
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self.engine = detect_sandbox_engine()
        self.use_systemd_memcap = _probe_systemd_memcap()
        self.allow_network: bool = False
        self._lock = threading.Lock()
        self._instances: dict[str, ChatSandbox] = {}
        self._cap_cache: dict[str, Any] | None = None

    def get_capabilities(self) -> dict[str, Any]:
        """Caches verified sandbox tool/package inventory so the model never wastes turns guessing."""
        if self._cap_cache is not None:
            return self._cap_cache
        if is_windows() or self.engine == "docker":
            caps: dict[str, Any] = {
                "engine": "docker",
                "py_pkgs": [
                    "numpy", "scipy", "h5py", "pandas", "openpyxl", "pypdf",
                    "pdfplumber", "python-docx", "python-pptx", "matplotlib", "pillow", "pyyaml", "tabulate", "ruff", "pytest",
                ],
                "missing_pkgs": ["sympy", "reportlab", "weasyprint", "fpdf"],
                "pdf_tools": ["matplotlib PdfPages", "python-docx (no pdflatex in slim image)"],
                "cli_tools": ["python3", "g++ (-std=c++20)"],
                "missing_bins": ["pdflatex", "xelatex", "lualatex", "libreoffice", "pandoc", "wkhtmltopdf"],
                "latex_ok": False,
            }
            self._cap_cache = caps
            return caps

        if not is_linux():
            return {"engine": "unavailable", "py_pkgs": [], "cli_tools": []}

        # Linux bwrap: check exact host read-only binaries & TeX Live fmt availability
        tex_fmts = pathlib.Path("/var/lib/texmf/web2c/pdftex/pdflatex.fmt").exists() and pathlib.Path("/etc/texlive/web2c/texmf.cnf").exists()
        check_bins = {
            "g++": "g++ (-std=c++20)",
            "gcc": "gcc",
            "make": "make",
            "cmake": "cmake",
            "zip": "zip",
            "unzip": "unzip",
            "libreoffice": "libreoffice --headless --convert-to pdf",
            "gs": "gs",
            "pdftoppm": "pdftoppm",
            "pdfinfo": "pdfinfo",
        }
        cli_tools = ["python3"] + [lbl for b, lbl in check_bins.items() if shutil.which(b)]
        pdf_tools: list[str] = []
        missing_bins: list[str] = []
        for tex_bin, fmt_rel in [
            ("pdflatex", "pdftex/pdflatex.fmt"),
            ("xelatex", "xetex/xelatex.fmt"),
            ("lualatex", "luahbtex/lualatex.fmt"),
        ]:
            if shutil.which(tex_bin) and tex_fmts and pathlib.Path(f"/var/lib/texmf/web2c/{fmt_rel}").exists():
                pdf_tools.append(f"{tex_bin} (-interaction=nonstopmode)")
            else:
                missing_bins.append(tex_bin)
        if shutil.which("libreoffice"):
            pdf_tools.append("libreoffice --headless --convert-to pdf (from .docx/.pptx/.html)")
        pdf_tools.append("matplotlib.backends.backend_pdf.PdfPages (plots & math)")
        for miss_b in ("pandoc", "wkhtmltopdf", "clang"):
            if not shutil.which(miss_b):
                missing_bins.append(miss_b)

        py_pkgs = [
            "numpy", "scipy", "h5py", "pandas", "openpyxl", "pypdf",
            "pdfplumber", "python-docx", "python-pptx", "matplotlib", "pillow", "pyyaml", "tabulate", "ruff", "pytest",
        ]
        missing_pkgs: list[str] = []
        if SANDBOX_VENV_DIR.exists():
            sp = next(SANDBOX_VENV_DIR.glob("lib/python*/site-packages"), None)
            if sp is not None:
                installed_names = {p.name.lower().replace("-", "_") for p in sp.iterdir()}
                for probe in ("sympy", "reportlab", "weasyprint", "fpdf", "fpdf2"):
                    if probe not in installed_names:
                        missing_pkgs.append(probe)
        else:
            missing_pkgs = ["sympy", "reportlab", "weasyprint", "fpdf"]

        self._cap_cache = {
            "engine": "bubblewrap",
            "py_pkgs": py_pkgs,
            "missing_pkgs": missing_pkgs,
            "pdf_tools": pdf_tools,
            "cli_tools": cli_tools,
            "missing_bins": missing_bins,
            "latex_ok": any(t.startswith(("pdflatex", "xelatex", "lualatex")) for t in pdf_tools),
        }
        return self._cap_cache

    def mem_cap_label(self) -> str:
        if is_windows() or self.engine == "docker":
            return f"docker {MAX_CMD_DOCKER_MEM} (no swap, ro-root)"
        if not is_linux():
            return "unavailable"
        return f"systemd {MAX_CMD_PHYS_HIGH}/{MAX_CMD_PHYS_MEM} + swap {MAX_CMD_PHYS_SWAP} + RLIMIT_AS 3G" if self.use_systemd_memcap else "RLIMIT_AS 3G (fallback)"

    def get(self, chat_id: str) -> ChatSandbox:
        with self._lock:
            sb = self._instances.get(chat_id)
            if sb is None:
                sb = ChatSandbox(chat_id, self.root_dir, use_systemd_memcap=self.use_systemd_memcap)
                self._instances[chat_id] = sb
            else:
                sb.ensure_dirs()
                sb.touch()
            return sb

    def delete_chat_sandbox(self, chat_id: str) -> None:
        with self._lock:
            sb = self._instances.pop(chat_id, None)
        if sb:
            sb.kill_active()
        target = self.root_dir / chat_id
        if _SAFE_CHAT_ID_RE.match(chat_id) and target.exists():
            shutil.rmtree(target, ignore_errors=True)

    def kill_all_active(self) -> None:
        with self._lock:
            inst = list(self._instances.values())
        for sb in inst:
            sb.kill_active()

    def cleanup_expired(self, ttl_seconds: int, *, session_end: bool = False, db: Any = None) -> list[str]:
        cleared: list[str] = []
        now = time.time()
        if not self.root_dir.exists():
            return cleared
        for d in list(self.root_dir.iterdir()):
            if not d.is_dir() or not _SAFE_CHAT_ID_RE.match(d.name):
                continue
            cid = d.name
            should_clear = False
            if ttl_seconds == 0:
                should_clear = session_end
            else:
                meta_f = d / ".meta.json"
                last_acc = d.stat().st_mtime
                if meta_f.exists():
                    try:
                        last_acc = float(json.loads(meta_f.read_text(encoding="utf-8")).get("last_accessed", last_acc))
                    except Exception:
                        pass
                if now - last_acc >= ttl_seconds:
                    should_clear = True
            if should_clear:
                had_files = any((d / "workspace").rglob("*")) if (d / "workspace").exists() else False
                self.delete_chat_sandbox(cid)
                cleared.append(cid)
                if had_files and db is not None:
                    try:
                        db.set_sandbox_expired_note(cid, "Sandkasse-filer udløb og blev ryddet automatisk.")
                    except Exception:
                        pass
        return cleared


class HostWorkspace:
    """Explicit opt-in host PC workspace operations. All mutations/commands require approval."""

    def __init__(self, workdir: str) -> None:
        self.set_workdir(workdir)

    def set_workdir(self, workdir: str) -> None:
        p = pathlib.Path(os.path.realpath(os.path.expanduser(workdir or os.getcwd())))
        if not p.exists() or not p.is_dir():
            raise FileNotFoundError(f"Host workdir does not exist: {workdir}")
        self.workdir = p

    def list_dir(self, rel_path: str = ".") -> dict[str, Any]:
        return _list_dir_impl(self.workdir, rel_path)

    def read_file(self, rel_path: str, max_bytes: int = MAX_READ_BYTES) -> dict[str, Any]:
        return _read_file_impl(self.workdir, rel_path, max_bytes=max_bytes)

    def search_files(self, pattern: str, rel_path: str = ".") -> dict[str, Any]:
        return self.grep_files(pattern, rel_path)

    def grep_files(
        self, pattern: str, rel_path: str = ".", *, glob_pat: str = "", context_lines: int = 1, max_matches: int = 50
    ) -> dict[str, Any]:
        return _grep_files_impl(self.workdir, pattern, rel_path, glob_pat=glob_pat, context_lines=context_lines, max_matches=max_matches)

    def find_files(self, pattern: str = "*", rel_path: str = ".", *, max_results: int = 100) -> dict[str, Any]:
        return _find_files_impl(self.workdir, pattern, rel_path, max_results=max_results)

    def write_file(self, rel_path: str, content: str) -> dict[str, Any]:
        return _write_file_impl(self.workdir, rel_path, content, enforce_quota=False)

    def edit_file(self, rel_path: str, old_text: str, new_text: str) -> dict[str, Any]:
        return _edit_file_impl(self.workdir, rel_path, old_text, new_text, enforce_quota=False)

    def apply_patch(self, rel_path: str, old_str: str, new_str: str) -> dict[str, Any]:
        return _apply_patch_impl(self.workdir, rel_path, old_str, new_str, enforce_quota=False)

    def preview_write(self, rel_path: str, content: str) -> str:
        return _preview_write(self.workdir, rel_path, content)

    def preview_patch(self, rel_path: str, old_str: str, new_str: str) -> str:
        return _preview_patch(self.workdir, rel_path, old_str, new_str)

    def run_command(self, command: str, timeout_s: int = DEFAULT_CMD_TIMEOUT_S, **_kw: Any) -> dict[str, Any]:
        timeout_s = max(1, min(int(timeout_s), 120))
        if is_windows():
            shell_cmd = ["powershell", "-NoProfile", "-NonInteractive", "-Command", command]
            popen_kwargs: dict[str, Any] = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
        else:
            shell_cmd = ["/bin/bash", "-lc", command]
            popen_kwargs = {"preexec_fn": os.setsid}
        proc = subprocess.Popen(
            shell_cmd,
            cwd=str(self.workdir),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            **popen_kwargs,
        )
        timed_out = False
        try:
            stdout, stderr = proc.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_proc_tree(proc)
            stdout, stderr = proc.communicate(timeout=3)
        return {
            "command": command,
            "cwd": str(self.workdir),
            "returncode": -1 if timed_out else proc.returncode,
            "timed_out": timed_out,
            "stdout": _truncate(stdout),
            "stderr": _truncate(stderr),
        }
