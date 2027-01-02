"""Mechanical Verify-on-Stop guard & explicit .muse_plan.md artifact helpers (Fase 8.3)."""
from __future__ import annotations

import csv
import json
import pathlib
import re
import shlex
import shutil
import subprocess
import zipfile
from typing import Any

MAX_VERIFY_RETRIES = 2
PLAN_REL_PATH = ".muse_plan.md"


def validate_plan_steps(steps: Any) -> list[dict[str, str]]:
    if not isinstance(steps, list) or not steps:
        raise ValueError("steps must be a non-empty list of {id, title, status}")
    allowed = {"pending", "in_progress", "done", "skipped", "failed"}
    out: list[dict[str, str]] = []
    for idx, item in enumerate(steps[:16], 1):
        if not isinstance(item, dict):
            continue
        sid = str(item.get("id") or idx).strip()[:24]
        title = " ".join(str(item.get("title") or "").split())[:140]
        if not title:
            continue
        st = str(item.get("status") or "pending").strip().lower()
        if st not in allowed:
            st = "pending"
        out.append({"id": sid, "title": title, "status": st})
    if not out:
        raise ValueError("No valid plan steps provided")
    return out


def format_plan_markdown(steps: list[dict[str, str]]) -> str:
    icon = {"done": "x", "in_progress": "~", "failed": "!", "skipped": "-", "pending": " "}
    lines = ["# Arbejdsplan", ""]
    for s in steps:
        lines.append(f"- [{icon.get(s['status'], ' ')}] ({s['id']}) {s['title']} — {s['status']}")
    return "\n".join(lines) + "\n"


def read_plan_summary(workspace_dir: pathlib.Path, max_chars: int = 800) -> str:
    pf = workspace_dir / PLAN_REL_PATH
    if not pf.exists() or pf.is_symlink():
        return ""
    try:
        return pf.read_text(encoding="utf-8", errors="ignore").strip()[:max_chars]
    except OSError:
        return ""


def matlab_diagnostics(source: str) -> list[str]:
    """Flag unambiguous mistakes only. Never execute user-generated MATLAB on host."""
    code = "\n".join(line.partition("%")[0] for line in source.splitlines())
    issues = []
    if re.search(r"""\bbode\s*\(\s*\w+\s*,\s*['"](?:Hz|rad/s)['"]\s*\)""", code, re.I):
        issues.append("bode(sys,'Hz') er ikke en gyldig enhedsindstilling. Brug bode(sys) eller bodeoptions.")
    if re.search(r"""\bbode\s*\(\s*\w+\s*,\s*['"]FrequencyRange['"]\s*,""", code, re.I):
        issues.append("Brug bode(G,{wmin,wmax}) eller bode(G,w) med en frekvensvektor.")
    if re.search(r"sqrt\s*\(\s*-real\(p\(1\)\)\^2\s*\+\s*imag\(p\(1\)\)\^2", code):
        issues.append("Polens størrelse er abs(p(1)). Begge kvadrater skal lægges sammen.")
    if (re.search(r"\bG\s*=\s*tf\s*\(", code) and re.search(r"num\s*=\s*G\.Numerator\s*;", code)
            and re.search(r"num\(1\)\s*[-+]", code)):
        issues.append("Brug [num,den]=tfdata(G,'v') til numeriske SISO-koefficienter.")
    # In a strictly proper realization the leading numerator coefficient is C*B.
    # Restrict to explicit two-state SISO companion form with a monic quadratic.
    def assignment(name):
        values = re.findall(r"(?m)(?:^|;)\s*" + name + r"\s*=\s*(\[[^\]]+\]|[^;\n]+)", code)
        return re.sub(r"[\s,]+", " ", values[0]).strip() if len(values) == 1 else ""
    if (re.match(r"\[\s*0 1\s*;", assignment("A"))
            and re.fullmatch(r"\[\s*0\s*;\s*1\s*\]", assignment("B"))
            and re.fullmatch(r"\[\s*1 0\s*\]", assignment("C"))
            and assignment("D") == "0" and re.search(r"\btf\s*\(\s*num\s*,\s*den\s*\)", code)
            and re.fullmatch(r"\[\s*1 0\s*\]", assignment("num"))
            and re.match(r"\[\s*1 ", assignment("den"))):
        issues.append("Tjek H(s) mod C*(sI-A)^(-1)*B+D. C*B er 0, men num=[1 0] giver "
                      "et s-led. Udled fra tf(ss(A,B,C,D)) og opdater også rapporten.")
    return issues


def _check_output_integrity(fp: pathlib.Path) -> list[str]:
    issues: list[str] = []
    if not fp.exists() or fp.is_symlink():
        return issues
    sz = fp.stat().st_size
    if sz == 0:
        return [f"outputs/{fp.name} er tom (0 bytes)."]
    ext = fp.suffix.lower()
    try:
        if ext == ".m" and sz < 1024 * 1024:
            issues.extend(matlab_diagnostics(fp.read_text(errors="replace")))
        elif ext == ".zip":
            with zipfile.ZipFile(fp, "r") as zf:
                bad = zf.testzip()
                if bad is not None:
                    issues.append(f"outputs/{fp.name}: korrupt ZIP-medlem '{bad}'.")
        elif ext == ".json":
            json.loads(fp.read_text(encoding="utf-8"))
        elif ext == ".csv":
            with open(fp, encoding="utf-8", errors="strict", newline="") as f:
                first = next(csv.reader(f), None)
            if first is None:
                issues.append(f"outputs/{fp.name}: tom CSV uden header.")
        elif ext in (".xlsx", ".docx", ".pptx"):
            with zipfile.ZipFile(fp, "r") as zf:
                names = zf.namelist()
                if "[Content_Types].xml" not in names:
                    issues.append(f"outputs/{fp.name}: ugyldig Office-ZIP (mangler [Content_Types].xml).")
                bad = zf.testzip()
                if bad is not None:
                    issues.append(f"outputs/{fp.name}: korrupt Office-arkiv ved '{bad}'.")
        elif ext == ".png":
            with fp.open("rb") as stream:
                signature = stream.read(8)
            if signature != b"\x89PNG\r\n\x1a\n":
                issues.append(f"outputs/{fp.name}: ugyldig PNG-header.")
        elif ext == ".pdf":
            with fp.open("rb") as stream:
                signature = stream.read(4)
            if signature != b"%PDF":
                issues.append(f"outputs/{fp.name}: ugyldig PDF-header.")
    except Exception as e:
        issues.append(f"outputs/{fp.name}: integritetsfejl ({str(e)[:180]}).")
    return issues


def requested_formats(prompt: str) -> set[str]:
    """Conservative output checks for explicit requests, excluding source files."""
    result = set()
    for part in re.split(r"[!?;\n]|\.\s+", prompt.lower()):
        if not re.search(r"download|lever|gener[eé]r|lav\b|opret|create |export|skriv |gem |giv ", part):
            continue
        if re.search(r"\b(uden|ikke|ingen|no|without|instead of)\b", part):
            continue
        for match in re.finditer(r"\b(?:pdf|xlsx|docx|pptx|zip)\b|\.m\b|matlab[- ]?script", part):
            left = part[:match.start()]
            if re.search(r"\b(fra|from|indlæs|uploadet|vedhæftede?|attached|input)\b[^,]{0,40}$", left):
                continue
            result.add(".m" if match[0].startswith(("matlab", ".")) else "." + match[0])
    return result


def python_snapshot(ws):
    return {p.relative_to(ws).as_posix(): (st.st_size, st.st_mtime_ns)
            for p in ws.rglob("*.py")
            if not any(x in (".venv", "uploads", ".muse_tmp", "__pycache__", "node_modules")
                       for x in p.relative_to(ws).parts)
            if not p.is_symlink() and p.is_file() and (st := p.stat())}


def verify_workspace_changes(
    sandbox: Any,
    touched_paths: set[str],
    *,
    sandbox_venv_dir: pathlib.Path | None = None,
    tests_already_passed: bool = False,
) -> dict[str, Any]:
    """Deterministic post-turn verification on files created/edited in this turn (<= 15s)."""
    ws: pathlib.Path = sandbox.workspace_dir
    failures: list[str] = []
    checked: list[str] = []

    py_targets: list[pathlib.Path] = []
    out_targets: list[pathlib.Path] = []
    for raw in sorted(touched_paths):
        rel = raw[len("/workspace/") :] if raw.startswith("/workspace/") else raw
        if not rel or rel.startswith(".muse_tmp/") or rel.startswith("uploads/"):
            continue
        fp = ws / rel
        if not fp.resolve().is_relative_to(ws.resolve()) or fp.is_symlink() or not fp.is_file():
            continue
        if rel.startswith("outputs/"):
            out_targets.append(fp)
        if fp.suffix.lower() == ".py":
            py_targets.append(fp)

    # Also inspect any newly created/existing files in outputs/ if touched_paths referenced outputs/
    if (ws / "outputs").exists() and not out_targets:
        for p in sorted((ws / "outputs").rglob("*")):
            if p.is_file() and not p.is_symlink() and p.relative_to(ws).as_posix() in touched_paths:
                out_targets.append(p)

    if not py_targets and not out_targets:
        return {"ok": True, "skipped": True, "failures": [], "checked_files": []}

    # (a) py_compile + ruff hard runtime/syntax checks
    import py_compile
    docker = getattr(sandbox, "engine", "") == "docker"
    ruff_exe = None
    if not docker:
        if sandbox_venv_dir is not None:
            cand = sandbox_venv_dir / "bin" / "ruff"
            if cand.exists():
                ruff_exe = str(cand)
        if ruff_exe is None:
            ruff_exe = shutil.which("ruff")

    for fp in py_targets:
        rel = fp.relative_to(ws).as_posix()
        checked.append(rel)
        try:
            py_compile.compile(str(fp), doraise=True)
        except py_compile.PyCompileError as e:
            err = e.exc_value
            ln = getattr(err, "lineno", "?")
            failures.append(f"{rel} (linje {ln}): syntaksfejl — {getattr(err, 'msg', str(e))}")
            continue
        if ruff_exe:
            try:
                r = subprocess.run(
                    [ruff_exe, "check", "--no-cache", "--output-format", "concise", "--select", "E9,F63,F7,F82", str(fp)],
                    capture_output=True, text=True, timeout=5,
                )
                if r.returncode != 0:
                    lines = [ln.strip().replace(str(fp), rel) for ln in (r.stdout or "").splitlines() if ln.strip() and not ln.startswith("Found ")]
                    failures.extend(lines[:8])
            except Exception:
                pass

    # The Windows host need not have Ruff. Use the installed Docker toolchain.
    if py_targets and docker and not failures:
        paths = " ".join(shlex.quote("./" + fp.relative_to(ws).as_posix()) for fp in py_targets)
        result = sandbox.run_command(
            f"ruff check --no-cache --output-format concise --select E9,F63,F7,F82 -- {paths}",
            timeout_s=15, allow_network=False,
        )
        if result["returncode"]:
            failures.append("Ruff: " + (result["stdout"] or result["stderr"])[-900:])

    # (b) Output deliverable integrity
    for fp in out_targets:
        rel = fp.relative_to(ws).as_posix()
        if rel not in checked:
            checked.append(rel)
        failures.extend(_check_output_integrity(fp))

    pdfs = [fp.relative_to(ws).as_posix() for fp in out_targets if fp.suffix.lower() == ".pdf"]
    if pdfs and not failures:
        # Keep document parsing in the isolated runtime, including native dependencies.
        code = ("from pypdf import PdfReader\n"
                f"for path in {pdfs!r}:\n"
                "    pages = PdfReader(path).pages\n"
                "    assert len(pages), path\n"
                "    for page in pages: page.mediabox\n")
        result = sandbox.run_command("python3 -P -c " + shlex.quote(code), timeout_s=15, allow_network=False)
        if result["returncode"]:
            failures.append("PDF kunne ikke læses: " + result["stderr"][-500:])

    # (c) Run pytest -q if a test_*.py exists in workspace and tests didn't already pass since last edit
    if py_targets and not tests_already_passed and not failures:
        test_files = [
            p for p in sorted(ws.rglob("test_*.py"))
            if not any(part in ("uploads", ".muse_tmp", "__pycache__") for part in p.relative_to(ws).parts)
        ]
        if test_files:
            targets = " ".join(shlex.quote("./" + p.relative_to(ws).as_posix()) for p in test_files)
            try:
                r = sandbox.run_command(f"python3 -m pytest -q {targets}", timeout_s=15, allow_network=False)
                if r.get("returncode") != 0:
                    tail = ((r.get("stdout") or "") + "\n" + (r.get("stderr") or "")).strip()[-900:]
                    failures.append(f"pytest fejlede (rc={r.get('returncode')}):\n{tail}")
            except Exception as e:
                failures.append(f"pytest kunne ikke køres: {e}")

    return {
        "ok": len(failures) == 0,
        "skipped": False,
        "checked_files": checked,
        "failures": failures[:12],
        "summary": "OK" if not failures else f"{len(failures)} fejl fundet i automatisk verifikation",
    }
