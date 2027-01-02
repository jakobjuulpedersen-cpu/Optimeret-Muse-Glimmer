"""Conservative, general read-only first actions before the first model call."""

import re


def first_inspection(text, uploads):
    """Select a read-only first action for one explicitly named input."""
    if (
        len(uploads) != 1
        or text.startswith("/")
        or re.search(
            r"\b(?:ikke|ingen|aldrig|undlad|don't|never|not|delegate_subtask|delegér|deleger)\b",
            text,
            re.I,
        )
    ):
        return None
    item = uploads[0]
    path = item["path"]
    if path not in text or not re.fullmatch(r"uploads/[\w. -]+", path):
        return None
    if (
        item["ext"] == ".log"
        and item["size"] <= 2 * 1024 * 1024
        and re.search(
            r"fejl|årsag|error|fail|cause|exception|crash|diagnos", text, re.I
        )
    ):
        return "grep_files", {
            "pattern": "ERROR|FATAL|CRITICAL|Exception|Traceback",
            "context_lines": 1,
            "path": path,
        }
    if item["ext"] in (".csv", ".tsv") and re.search(
        r"rens|clean|beregn|analys|summari|aggreg|summér|group|grupp", text, re.I
    ):
        return "read_file", {"path": path}
    return None


def log_coverage(box, path, match):
    """Count exact diagnostic identifiers on distinct lines of one bounded log."""
    raw = box.read_file(path, max_bytes=2 * 1024 * 1024)
    if raw.get("binary") or raw.get("truncated"):
        return {}
    text = raw["content"]
    lines = text.splitlines()
    number = match["line"]
    if not (1 <= number <= len(lines) and lines[number - 1].startswith(match["text"])):
        return {}
    names = re.findall(
        r"\b[A-Za-z_]\w{0,80}(?:Error|Exception|Failure)\b", match["text"]
    )
    names += re.findall(
        r"\b(?:module|component|service|logger|code)\s*[=:]\s*([\w.-]{2,80})",
        match["text"],
        re.I,
    )
    counts = {}
    for name in list(dict.fromkeys(names))[:5]:
        rx = re.compile(r"(?<!\w)" + re.escape(name) + r"(?!\w)")
        counts[name] = sum(1 for line in lines if rx.search(line))
    return {"lines_scanned": len(lines), "lines_with_identifier": counts}
