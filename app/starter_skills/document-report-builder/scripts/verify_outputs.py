"""Deterministic deliverable integrity checker for /workspace/outputs/."""
from __future__ import annotations

import csv
import json
import pathlib
import sys
import zipfile


def verify_file(fp: pathlib.Path) -> tuple[bool, str]:
    if not fp.exists() or fp.stat().st_size == 0:
        return False, "empty or missing"
    ext = fp.suffix.lower()
    if ext == ".zip":
        with zipfile.ZipFile(fp, "r") as zf:
            bad = zf.testzip()
            if bad:
                return False, f"corrupt member {bad}"
            for n in zf.namelist():
                if n.startswith("/") or ".." in n.split("/"):
                    return False, f"unsafe path {n}"
        return True, "zip ok"
    if ext in (".xlsx", ".docx", ".pptx"):
        with zipfile.ZipFile(fp, "r") as zf:
            if "[Content_Types].xml" not in zf.namelist():
                return False, "missing [Content_Types].xml"
            if zf.testzip() is not None:
                return False, "corrupt office zip"
        return True, "office ok"
    if ext == ".pdf":
        return (fp.read_bytes()[:4] == b"%PDF", "pdf ok" if fp.read_bytes()[:4] == b"%PDF" else "bad pdf magic")
    if ext == ".png":
        ok = fp.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
        return ok, "png ok" if ok else "bad png magic"
    if ext == ".json":
        json.loads(fp.read_text(encoding="utf-8"))
        return True, "json ok"
    if ext == ".csv":
        with open(fp, encoding="utf-8", newline="") as f:
            rows = list(csv.reader(f))
        return (len(rows) >= 1, f"csv ok ({len(rows)} rows)")
    return True, "non-empty ok"


def verify_dir(path: str) -> dict:
    d = pathlib.Path(path)
    out = {}
    all_ok = True
    for p in sorted(d.rglob("*")):
        if not p.is_file():
            continue
        ok, msg = verify_file(p)
        out[str(p.relative_to(d))] = {"ok": ok, "detail": msg}
        all_ok = all_ok and ok
    return {"ok": all_ok, "files": out}


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "/workspace/outputs"
    res = verify_dir(target)
    print(json.dumps(res, indent=2))
    sys.exit(0 if res["ok"] else 1)
