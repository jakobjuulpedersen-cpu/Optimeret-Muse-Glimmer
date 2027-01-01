"""Minimal deterministic check helper for python-tdd skill."""
from __future__ import annotations

import pathlib
import py_compile
import subprocess
import sys
import time
from typing import Callable


def check_py_file(path: str) -> dict:
    fp = pathlib.Path(path)
    py_compile.compile(str(fp), doraise=True)
    ruff_ok = True
    ruff_out = ""
    try:
        r = subprocess.run(
            ["ruff", "check", "--no-cache", "--output-format", "concise", "--select", "E9,F63,F7,F82", str(fp)],
            capture_output=True, text=True, timeout=5,
        )
        ruff_ok = (r.returncode == 0)
        ruff_out = (r.stdout or r.stderr).strip()
    except FileNotFoundError:
        pass
    return {"file": str(fp), "compile_ok": True, "ruff_ok": ruff_ok, "ruff_output": ruff_out}


def timed_roundtrip(encode_fn: Callable[[str], list[int]], decode_fn: Callable[[list[int]], str], text: str, max_s: float = 1.5) -> dict:
    t0 = time.monotonic()
    ids = encode_fn(text)
    rec = decode_fn(ids)
    dt = time.monotonic() - t0
    return {
        "roundtrip_ok": rec == text,
        "elapsed_s": round(dt, 4),
        "within_budget": dt < max_s,
        "token_count": len(ids),
        "byte_count": len(text.encode("utf-8")),
    }


if __name__ == "__main__":
    import json
    if len(sys.argv) < 2:
        print("Usage: quick_check.py <file.py>")
        sys.exit(2)
    print(json.dumps(check_py_file(sys.argv[1]), indent=2))
