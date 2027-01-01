"""Progressive-disclosure SKILL.md library + gated staging workflow (Fase 8.4)."""
from __future__ import annotations

import json
import pathlib
import re
import shutil
import time
import uuid
from typing import Any

_SAFE_SKILL_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,48}$")
MAX_SKILL_INDEX_CHARS = 1150  # strictly <= ~400 tokens


def parse_frontmatter(md_text: str) -> tuple[dict[str, Any], str]:
    """Minimal pure-Python YAML frontmatter parser (zero external deps)."""
    if not md_text.startswith("---"):
        return {}, md_text
    parts = md_text.split("---", 2)
    if len(parts) < 3:
        return {}, md_text
    meta: dict[str, Any] = {}
    for line in parts[1].splitlines():
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        k, v = line.split(":", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if v.startswith("[") and v.endswith("]"):
            meta[k] = [x.strip().strip('"').strip("'") for x in v[1:-1].split(",") if x.strip()]
        else:
            meta[k] = v
    return meta, parts[2].lstrip("\n")


def extract_implicit_defaults_section(body: str, max_chars: int = 450) -> str:
    m = re.search(r"##\s*Implicit Quality Defaults\s*\n(.*?)(?=\n##\s|\Z)", body, re.S | re.I)
    if not m:
        return ""
    return m.group(1).strip()[:max_chars]


class SkillsManager:
    def __init__(self, data_dir: pathlib.Path) -> None:
        self.data_dir = data_dir
        self.skills_dir = data_dir / "skills"
        self.staging_dir = data_dir / "skills_staging"
        self.state_file = data_dir / "skills_state.json"
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        seeds = pathlib.Path(__file__).parent / "starter_skills"
        if seeds.is_dir() and not (data_dir / ".skills_seeded").exists():
            for seed in seeds.iterdir():
                if seed.is_dir() and not (self.skills_dir / seed.name).exists():
                    shutil.copytree(seed, self.skills_dir / seed.name)
            (data_dir / ".skills_seeded").touch()

    def _read_state(self) -> dict[str, bool]:
        if self.state_file.exists():
            try:
                d = json.loads(self.state_file.read_text(encoding="utf-8"))
                if isinstance(d, dict):
                    return {str(k): bool(v) for k, v in d.items()}
            except Exception:
                pass
        return {}

    def _write_state(self, st: dict[str, bool]) -> None:
        self.state_file.write_text(json.dumps(st, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    def list_skills(self) -> list[dict[str, Any]]:
        st = self._read_state()
        out: list[dict[str, Any]] = []
        if not self.skills_dir.exists():
            return out
        for d in sorted(self.skills_dir.iterdir()):
            if not d.is_dir() or d.is_symlink() or not _SAFE_SKILL_RE.match(d.name):
                continue
            sm = d / "SKILL.md"
            if not sm.exists():
                continue
            raw = sm.read_text(encoding="utf-8", errors="replace")
            meta, body = parse_frontmatter(raw)
            scripts = sorted(p.name for p in (d / "scripts").glob("*.py")) if (d / "scripts").is_dir() else []
            has_test = (d / "tests" / "test_skill.py").exists()
            out.append({
                "name": d.name,
                "description": str(meta.get("description") or "")[:180],
                "triggers": meta.get("triggers") if isinstance(meta.get("triggers"), list) else [],
                "version": str(meta.get("version") or "1.0.0"),
                "enabled": st.get(d.name, True),
                "scripts": scripts,
                "has_test": has_test,
                "path": f"/opt/skills/{d.name}/SKILL.md",
                "implicit_defaults": extract_implicit_defaults_section(body),
                "content_preview": raw[:2400],
            })
        return out

    def set_enabled(self, name: str, enabled: bool) -> dict[str, Any]:
        if not _SAFE_SKILL_RE.match(name) or not (self.skills_dir / name).is_dir():
            raise FileNotFoundError(f"Unknown skill: {name}")
        st = self._read_state()
        st[name] = bool(enabled)
        self._write_state(st)
        return {"name": name, "enabled": bool(enabled)}

    def delete_skill(self, name: str) -> bool:
        if not _SAFE_SKILL_RE.match(name):
            return False
        target = self.skills_dir / name
        if not target.exists() or target.is_symlink():
            return False
        shutil.rmtree(target)
        st = self._read_state()
        st.pop(name, None)
        self._write_state(st)
        return True

    def read_skill_md(self, name: str) -> str | None:
        if not _SAFE_SKILL_RE.match(name):
            return None
        sm = self.skills_dir / name / "SKILL.md"
        if not sm.exists() or sm.is_symlink():
            return None
        return sm.read_text(encoding="utf-8", errors="replace")

    def build_index_prompt(self, max_chars: int = MAX_SKILL_INDEX_CHARS, token_counter=None) -> str:
        """Compact 1-line index per enabled skill (strictly <= ~400 tokens total)."""
        lines: list[str] = []
        used = 0
        for s in self.list_skills():
            if not s["enabled"]:
                continue
            trg = ", ".join(str(x) for x in s["triggers"][:4])
            line = f"- {s['name']}: {trg or s['description'][:48]}"
            if used + len(line) + 1 > max_chars:
                break
            lines.append(line)
            used += len(line) + 1
        while lines and token_counter and token_counter("\n".join(lines)) > 400:
            lines.pop()
        return "\n".join(lines)

    def match_defaults_for_prompt(self, prompt: str, max_chars: int = 700) -> str:
        pl = (prompt or "").lower()
        chunks: list[str] = []
        used = 0
        for s in self.list_skills():
            if not s["enabled"] or not s["implicit_defaults"]:
                continue
            if s["name"] in pl or any(str(t).lower() in pl for t in s["triggers"]):
                blk = f"[{s['name']}]\n{s['implicit_defaults']}"
                if used + len(blk) > max_chars:
                    break
                chunks.append(blk)
                used += len(blk)
        return "\n\n".join(chunks)

    # ===== Gated staging workflow (/save-skill) =====

    def stage_workspace(self, name, focus, sandbox, manager):
        """Only export the explicit skill bundle, never arbitrary chat history/uploads."""
        root = sandbox.workspace_dir

        def read(path):
            result = sandbox.read_file(path)
            if result.get("truncated") or not result.get("content", "").strip():
                raise ValueError(f"Tom eller for stor fil: {path}")
            return result["content"]

        test = read("tests/test_skill.py")
        scripts = {f.name: read("scripts/" + f.name) for f in (root / "scripts").glob("*.py")}
        md = read("SKILL.md") if (root / "SKILL.md").exists() else ""
        if not md and not focus:
            raise ValueError("Angiv fokus eller opret SKILL.md i sandkassen.")
        if not md:
            md = f"---\ndescription: {' '.join(focus.split())[:150]}\n---\n# {name}\n"
        if focus:
            md += "\n## Fokus\n" + focus
        return self.create_staging(name, md, scripts, test, manager)

    def create_staging(
        self,
        name: str,
        skill_md: str,
        scripts: dict[str, str],
        test_code: str,
        sandbox_mgr: Any,
    ) -> dict[str, Any]:
        clean = re.sub(r"[^a-z0-9_-]+", "-", (name or "").lower()).strip("-_")[:40]
        if not _SAFE_SKILL_RE.match(clean):
            raise ValueError(f"Ugyldigt skill-navn: {name!r} (brug a-z, 0-9, '-' eller '_')")
        sid = f"{clean}_{uuid.uuid4().hex[:8]}"
        sdir = self.staging_dir / sid
        (sdir / "scripts").mkdir(parents=True, exist_ok=True)
        (sdir / "tests").mkdir(parents=True, exist_ok=True)
        (sdir / "SKILL.md").write_text(skill_md, encoding="utf-8")
        for fn, code in (scripts or {}).items():
            safe_fn = pathlib.Path(fn).name
            if safe_fn.endswith(".py") and safe_fn != "test_skill.py":
                (sdir / "scripts" / safe_fn).write_text(code, encoding="utf-8")
        (sdir / "tests" / "test_skill.py").write_text(test_code, encoding="utf-8")

        # Test in a completely clean ephemeral sandbox (0 access to old chat's files!)
        tmp_cid = f"skilltest_{uuid.uuid4().hex[:8]}"
        test_passed = False
        test_output = ""
        try:
            tsb = sandbox_mgr.get(tmp_cid)
            for fn in (sdir / "scripts").glob("*.py"):
                tsb.write_file(f"scripts/{fn.name}", fn.read_text(encoding="utf-8"))
            tsb.write_file("tests/test_skill.py", test_code)
            r = tsb.run_command("PYTHONPATH=/workspace/scripts:$PYTHONPATH python3 -m pytest -q tests/test_skill.py", timeout_s=30, allow_network=False)
            test_passed = (r.get("returncode") == 0)
            test_output = ((r.get("stdout") or "") + "\n" + (r.get("stderr") or "")).strip()[:2000]
        except Exception as e:
            test_passed = False
            test_output = f"Staging-test fejlede: {e}"
        finally:
            sandbox_mgr.delete_chat_sandbox(tmp_cid)

        meta = {
            "id": sid,
            "name": clean,
            "test_passed": test_passed,
            "test_output": test_output,
            "created_at": time.time(),
            "scripts": sorted(p.name for p in (sdir / "scripts").glob("*.py")),
            "skill_md": skill_md,
            "test_code": test_code,
            "script_sources": scripts,
        }
        (sdir / "staging_meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        return meta

    def list_staging(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if not self.staging_dir.exists():
            return out
        for d in sorted(self.staging_dir.iterdir(), reverse=True):
            mf = d / "staging_meta.json"
            if d.is_dir() and mf.exists():
                try:
                    out.append(json.loads(mf.read_text(encoding="utf-8")))
                except Exception:
                    pass
        return out

    def approve_staging(self, staging_id: str) -> dict[str, Any]:
        if not re.fullmatch(r"[a-z0-9_-]{2,40}_[0-9a-f]{8}", staging_id):
            raise ValueError("Invalid staging id")
        sdir = self.staging_dir / staging_id
        if sdir.is_symlink():
            raise ValueError("Invalid staging directory")
        mf = sdir / "staging_meta.json"
        if not sdir.is_dir() or not mf.exists():
            raise FileNotFoundError(f"Staging skill not found: {staging_id}")
        meta = json.loads(mf.read_text(encoding="utf-8"))
        if not meta.get("test_passed"):
            raise ValueError("Kan ikke godkende en skill med fejlende test. Ret udkastet først.")
        name = str(meta["name"])
        if not _SAFE_SKILL_RE.match(name):
            raise ValueError("Invalid skill name")
        dst = self.skills_dir / name
        if dst.exists():
            shutil.rmtree(dst)
        dst.mkdir(parents=True, exist_ok=True)
        shutil.copy2(sdir / "SKILL.md", dst / "SKILL.md")
        if (sdir / "scripts").is_dir():
            shutil.copytree(sdir / "scripts", dst / "scripts")
        if (sdir / "tests").is_dir():
            shutil.copytree(sdir / "tests", dst / "tests")
        shutil.rmtree(sdir, ignore_errors=True)
        st = self._read_state()
        st[name] = True
        self._write_state(st)
        return {"ok": True, "name": name, "path": f"/opt/skills/{name}/SKILL.md"}

    def reject_staging(self, staging_id: str) -> bool:
        if not re.fullmatch(r"[a-z0-9_-]{2,40}_[0-9a-f]{8}", staging_id):
            raise ValueError("Invalid staging id")
        sdir = self.staging_dir / staging_id
        if sdir.is_symlink():
            raise ValueError("Invalid staging directory")
        if not sdir.is_dir() or not sdir.resolve().is_relative_to(self.staging_dir.resolve()):
            return False
        shutil.rmtree(sdir, ignore_errors=True)
        return True
