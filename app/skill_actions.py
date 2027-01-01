"""Conservative, general read-only first actions before the first model call."""
import re


def first_inspection(text, uploads):
    """Select a read-only first action for one explicitly named input."""
    if len(uploads) != 1 or text.startswith("/") or re.search(
            r"\b(?:ikke|ingen|aldrig|undlad|don't|never|not|delegate_subtask|delegér|deleger)\b", text, re.I):
        return None
    item = uploads[0]
    path = item["path"]
    if path not in text or not re.fullmatch(r"uploads/[\w. -]+", path):
        return None
    if item["ext"] == ".log" and item["size"] <= 2 * 1024 * 1024 and re.search(
            r"fejl|årsag|error|fail|cause|exception|crash|diagnos", text, re.I):
        return "grep_files", {"pattern": "ERROR|FATAL|CRITICAL|Exception|Traceback",
                              "context_lines": 1, "path": path}
    if item["ext"] in (".csv", ".tsv") and re.search(
            r"rens|clean|beregn|analys|summari|aggreg|summér|group|grupp", text, re.I):
        return "read_file", {"path": path}
    return None
