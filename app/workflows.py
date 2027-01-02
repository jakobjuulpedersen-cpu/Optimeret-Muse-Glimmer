"""Bounded sandbox actions. No model-supplied shell fragments or host execution."""

import json
import math
import re
import shlex
from concurrent.futures import ThreadPoolExecutor

import quality
import sandbox
import tools_engine as tools

ACTIONS = {
    "bode": (
        "matlab-data-analysis",
        "A,B,C,D continuous SISO matrices OR mass,damping,stiffness,cubic[,equilibrium]. Optional stem. Matrix models support title and label. Omit calculated values in labels. Writes outputs/<stem>.m and .pdf. MATLAB not executed.",
    ),
    "check_python": ("python-tdd", "path: Python file. Compile and lint."),
    "check_outputs": (
        "document-report-builder",
        "No parameters. Validate output directory.",
    ),
    "triage_log": (
        "codebase-refactor",
        "path: log file. Find anomalies and line numbers.",
    ),
}
READ = {"check_equation", "describe_skill", "read_files", "inspect_project"}
WRITE = {"run_skill", "edit_files"}


def schemas(prompt):
    extra = []
    if re.search(
        r"enhed|equation|ligning|energi|fysik|physics|SI unit|dimensions",
        prompt,
        re.IGNORECASE,
    ):
        extra.append(
            tools.schema(
                "check_equation",
                "Compare two numerical expressions including units. Use * / + - ** and kg g m km mm cm s h ms N J W Pa Hz. Example: 2*kg*m/s**2 vs 2*N",
                "left right",
            )
        )
    if re.search(
        r"matlab|bode|skill|rapport|report|\.mat\b|\.xlsx\b", prompt, re.IGNORECASE
    ):
        extra += [
            tools.schema(
                "describe_skill", "List enabled actions or describe one", "", "name"
            ),
            tools.schema("run_skill", "Execute action offline", "name parameters"),
        ]
        extra[-1]["function"]["parameters"]["properties"]["parameters"] = {
            "type": "object"
        }
    if re.search(
        r"project|projekt|refactor|refaktor|codebase|kodebase|bugfix|flere filer",
        prompt,
        re.IGNORECASE,
    ):
        extra += [
            tools.schema(
                "inspect_project", "List files and Python definitions", "", "path"
            ),
            tools.schema("read_files", "Read up to 6 files", "paths"),
            tools.schema("edit_files", "Unique replacements, precheck all", "edits"),
        ]
        extra[-1]["function"]["parameters"]["properties"]["edits"] = {
            "type": "array",
            "items": tools.schema("", "", "path old_text new_text")["function"][
                "parameters"
            ],
        }
    return extra


def enabled(manager):
    names = {s["name"] for s in manager.list_skills() if s["enabled"]}
    return {k: v[1] for k, v in ACTIONS.items() if v[0] in names}


def siso_gain(value):
    # MATLAB and SciPy accept both scalar D and a 1x1 direct feedthrough matrix.
    for _ in range(2):
        if isinstance(value, list) and len(value) == 1:
            value = value[0]
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("SISO requires D to be a finite scalar or a 1x1 matrix")
    return value


def _skill(box, manager, action, params):
    if action not in enabled(manager) or not isinstance(params, dict):
        raise ValueError("Unknown or disabled skill, or invalid parameters")
    base = "/opt/skills/" + ACTIONS[action][0] + "/scripts/"
    params = dict(params)
    if action == "bode":
        stem = params.pop("stem", "response")
        if not isinstance(stem, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,60}", stem):
            raise ValueError("Use a plain output stem")
        osc = "mass" in params
        required = (
            {"mass", "damping", "stiffness", "cubic"} if osc else {"A", "B", "C", "D"}
        )
        if not required <= params.keys() or params.keys() - required - (
            {"equilibrium"} if osc else {"title", "label", "notes"}
        ):
            raise ValueError(ACTIONS[action][1])
        for k in ("title", "label", "notes"):
            if k in params and (not isinstance(params[k], str) or len(params[k]) > 500):
                raise ValueError("Invalid text parameter")
        if osc and not all(
            type(v) in (float, int) and math.isfinite(v) for v in params.values()
        ):
            raise ValueError("Invalid oscillator parameters")
        if not osc:
            params["D"] = siso_gain(params["D"])
            # Numeric claims in free-form notes may disagree with the actual matrices.
            params["notes"] = (
                "Continuous linear SISO model. The supplied state matrices are the linearization. Coefficients and plots below are calculated from A, B, C and D."
            )
        payload = json.dumps(params, allow_nan=False)
        if len(payload) > 16000:
            raise ValueError("Model too large")
        args = [
            base + "bode_report.py",
            payload,
            f"outputs/{stem}.pdf",
            "--matlab",
            f"outputs/{stem}.m",
        ]
        if osc:
            args.append("--oscillator")
    elif action == "check_outputs":
        args = [base + "verify_outputs.py"]
    else:
        path = sandbox._resolve_confined(box.workspace_dir, str(params["path"]))
        if not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
            raise ValueError("Expected workspace file <= 2 MiB")
        local = "/workspace/" + path.relative_to(box.workspace_dir.resolve()).as_posix()
        if action == "triage_log":
            args = [
                "-c",
                "import json,sys,runpy,pathlib; print(json.dumps(runpy.run_path(sys.argv[1])['scan_log_anomalies'](pathlib.Path(sys.argv[2]).read_text(errors='replace'))))",
                base + "log_triage.py",
                local,
            ]
        else:
            args = [base + "quick_check.py", local]
    raw = box.run_command(
        shlex.join(["python3", "-P", *args]), timeout_s=45, allow_network=False
    )
    if raw["returncode"]:
        raise ValueError((raw["stderr"] or raw["stdout"])[-800:])
    report = json.loads(raw["stdout"])
    if action == "bode":
        if report["samples"] != 801 or not math.isfinite(report["max_error"]):
            raise ValueError("Invalid frequency response")
        if osc:
            report.update(quality.check_oscillator(params, report))
        report.update(quality.second_order(report["num"], report["den"]))
        report.update(files=[args[2], args[4]], matlab_executed=False, plot="bode(G,w)")
    return {"action": action, "report": report}


def execute(box, manager, name, args):
    if name == "check_equation":
        return quality.equation(args["left"], args["right"])
    if name == "describe_skill":
        available = enabled(manager)
        key = args.get("name")
        return {key: available[key]} if key in available else available
    if name == "run_skill":
        return _skill(box, manager, args["name"], args["parameters"])
    if name == "inspect_project":
        path = args.get("path", ".")
        result = box.find_files("*", path, max_results=40)
        result["definitions"] = box.grep_files(
            r"^\s*(async +def|def|class)\s+",
            path,
            glob_pat="*.py",
            context_lines=0,
            max_matches=20,
        )["matches"]
        return result
    if name == "read_files":
        paths = args["paths"]
        if (
            not isinstance(paths, list)
            or not 1 <= len(paths) <= 6
            or not all(isinstance(p, str) for p in paths)
        ):
            raise ValueError("Expected 1–6 file paths")

        def read(p):
            try:
                r = box.read_file(p)
                n = 2100 // len(paths)
                return {
                    "path": p,
                    "text": r["content"][:n],
                    "more": r["truncated"] or len(r["content"]) > n,
                }
            except (OSError, ValueError) as e:
                return {"path": p, "error": str(e)}

        with ThreadPoolExecutor(max_workers=3) as pool:
            return {"files": list(pool.map(read, paths))}
    if name != "edit_files":
        raise ValueError("Unsupported action")
    edits = args["edits"]
    if not isinstance(edits, list) or not 1 <= len(edits) <= 8:
        raise ValueError("Expected 1–8 edits")
    originals, updated = {}, {}
    for edit in edits:
        path = sandbox._resolve_confined(box.workspace_dir, edit["path"])
        if not path.is_file() or path.stat().st_size > 1024 * 1024:
            raise ValueError("Expected text file <= 1 MiB")
        if path not in originals:
            originals[path] = path.read_bytes()
            updated[path] = originals[path].decode()
        old = edit["old_text"]
        if not old or updated[path].count(old) != 1:
            raise ValueError(f"{path.name}: expected a unique match")
        updated[path] = updated[path].replace(old, edit["new_text"], 1)
        if len(updated[path]) > 2**20:
            raise ValueError("Edit too large")
    done = []
    try:
        for path, text in updated.items():
            if path.read_bytes() != originals[path]:
                raise ValueError("Concurrent modification")
            rel = path.relative_to(box.workspace_dir.resolve()).as_posix()
            done.append(path)
            result = box.write_file(rel, text)
            if result.get("lint"):
                raise ValueError(str(result["lint"])[:500])
    except Exception:
        for path in reversed(done):
            path.write_bytes(originals[path])
        raise
    return {
        "changed": [p.relative_to(box.workspace_dir.resolve()).as_posix() for p in done]
    }
