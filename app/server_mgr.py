"""Cross-platform llama-server lifecycle, runtime/config management, PIDs, and telemetry."""
from __future__ import annotations

import json
import os
import pathlib
import platform
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from typing import Any

APP_DIR = pathlib.Path(__file__).resolve().parent
ENGINE_DIR = APP_DIR.parent
DATA_DIR = APP_DIR / "data"
MODELS_DIR = ENGINE_DIR / "models"

SERVER_PID_FILE = DATA_DIR / "llama-server.pid"
WEB_PID_FILE = DATA_DIR / "webapp.pid"
STATE_FILE = DATA_DIR / "state.json"
CONFIG_FILE = DATA_DIR / "config.json"
RUNTIME_FILE = DATA_DIR / "runtime.json"
TOKEN_FILE = DATA_DIR / "session.token"
SERVER_LOG_FILE = DATA_DIR / "llama-server.log"
WEB_LOG_FILE = DATA_DIR / "webapp.log"

DEFAULT_PROFILE = "code"
DEFAULT_CTX_LINUX = 16384
DEFAULT_CTX_WINDOWS_16G = 8192
DEFAULT_SANDBOX_TTL = "7d"
SLEEP_IDLE_SECONDS = 300

_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

SANDBOX_TTL_OPTIONS: dict[str, int] = {
    "session": 0,
    "24h": 86400,
    "7d": 7 * 86400,
    "30d": 30 * 86400,
}

PROFILES: dict[str, dict[str, Any]] = {
    "code": {"label": "Standard / Code (dm=11)", "dm": 11, "use_draft": True},
    "free": {"label": "Chat / Fri tekst (dm=4)", "dm": 4, "use_draft": True},
    "base": {"label": "Base (uden drafter)", "dm": 0, "use_draft": False},
}

# Discrete safe snap ceilings (< 12 000 MiB GPU, >= 1 500 MiB MemAvailable on 16 GiB RDNA3).
SAFE_CTX_OPTIONS: dict[str, list[int]] = {
    "code": [4096, 8192, 16384, 32768],
    "free": [4096, 8192, 16384, 32768],
    "base": [4096, 8192, 16384, 32768, 65536],
}

# Updated after Tier 1A (C++ fix, -b 512, cp=1, -otd selector_*=CPU, convQ8_0) measurements on 16 GiB RDNA3.
# code/free 16K and 32K directly measured (G: 10640 / 2918 MiB, H: 10839 / 2537 MiB); 4K/8K extrapolated cleanly.
CTX_RAM_EST_MIB: dict[str, dict[str, int]] = {
    "code": {"4096": 10330, "8192": 10485, "16384": 10640, "32768": 10839},
    "free": {"4096": 10310, "8192": 10465, "16384": 10620, "32768": 10820},
    "base": {"4096": 9027, "8192": 9140, "16384": 9300, "32768": 9540, "65536": 10019},
}

CTX_FREE_EST_MIB: dict[str, dict[str, int]] = {
    "code": {"4096": 3220, "8192": 3070, "16384": 2918, "32768": 2537},
    "free": {"4096": 3240, "8192": 3090, "16384": 2940, "32768": 2560},
    "base": {"4096": 4463, "8192": 4250, "16384": 4050, "32768": 3803, "65536": 3292},
}

_BENCH_DIR = ENGINE_DIR / "benchmarks"
if _BENCH_DIR.is_dir():
    sys.path.insert(0, str(_BENCH_DIR))
try:
    import telemetry_gpu as _tg  # type: ignore
except Exception:
    _tg = None

try:
    import psutil as _psutil  # type: ignore
except Exception:
    _psutil = None


def is_windows() -> bool:
    return platform.system().lower().startswith("win")


def is_linux() -> bool:
    return platform.system().lower() == "linux"


def _default_server_bin() -> pathlib.Path:
    exe = "llama-server.exe" if is_windows() else "llama-server"
    candidates = [
        ENGINE_DIR / "llama-vk-custom" / "build" / "bin" / exe,
        ENGINE_DIR / "llama" / exe,
        ENGINE_DIR / "llama" / "bin" / exe,
    ]
    for c in candidates:
        if c.exists():
            return c
    found = shutil.which(exe)
    if found:
        return pathlib.Path(found)
    return candidates[0] if not is_windows() else candidates[1]


def _default_target_model() -> pathlib.Path:
    for name in (
        "Muse-Glimmer-1.5-30B-GSQ-RCO-IQ2_XS-embdQ4_K.gguf",
        "Muse-Glimmer-1.5-30B-GSQ-RCO-IQ3_XXS-embdQ4_K.gguf",
        "Muse-Glimmer-1.5-30B-GSQ-RCO-IQ2_XS.gguf",
        "Muse-Glimmer-1.5-30B-GSQ-RCO-IQ3_XXS.gguf",
    ):
        p = MODELS_DIR / name
        if p.exists():
            return p
    return MODELS_DIR / "Muse-Glimmer-1.5-30B-GSQ-RCO-IQ2_XS-embdQ4_K.gguf"


def _default_draft_model() -> pathlib.Path:
    for name in (
        "Muse-Glimmer-1.5-30B-DFlash-Q2_K_smart-convQ8_0.gguf",
        "Muse-Glimmer-1.5-30B-DFlash-Q2_K_smart-b13806.gguf",
        "Muse-Glimmer-1.5-30B-DFlash-Q2_K_smart.gguf",
    ):
        p = MODELS_DIR / name
        if p.exists():
            return p
    return MODELS_DIR / "Muse-Glimmer-1.5-30B-DFlash-Q2_K_smart-b13806.gguf"


def _resolve_path(raw: str | None, fallback: pathlib.Path) -> pathlib.Path:
    if not raw:
        return fallback
    p = pathlib.Path(raw)
    if not p.is_absolute():
        p = ENGINE_DIR / p
    return p


def read_runtime() -> dict[str, Any]:
    """Reads installer-written runtime.json with safe auto-detection fallback."""
    default_bin = _default_server_bin()
    auto_soa = "llama-vk-custom" in str(default_bin) or "vk-soa" in str(default_bin).lower()
    rt: dict[str, Any] = {
        "server_bin": str(default_bin),
        "backend": "vulkan",
        "is_custom_rdna3_soa": auto_soa,
        "default_profile": DEFAULT_PROFILE,
        "default_ctx": DEFAULT_CTX_WINDOWS_16G if is_windows() else DEFAULT_CTX_LINUX,
        "ngl": 99,
        "target_model": str(_default_target_model()),
        "draft_model": str(_default_draft_model()),
        "custom_llama_url": "",
    }
    if RUNTIME_FILE.exists():
        try:
            raw = json.loads(RUNTIME_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                if raw.get("server_bin"):
                    rt["server_bin"] = str(_resolve_path(str(raw["server_bin"]), default_bin))
                if raw.get("target_model"):
                    rt["target_model"] = str(_resolve_path(str(raw["target_model"]), _default_target_model()))
                if raw.get("draft_model"):
                    rt["draft_model"] = str(_resolve_path(str(raw["draft_model"]), _default_draft_model()))
                if raw.get("backend") in ("vulkan", "cuda", "cpu", "metal", "rocm"):
                    rt["backend"] = raw["backend"]
                if "is_custom_rdna3_soa" in raw:
                    rt["is_custom_rdna3_soa"] = bool(raw["is_custom_rdna3_soa"])
                if raw.get("default_profile") in PROFILES:
                    rt["default_profile"] = raw["default_profile"]
                if "default_ctx" in raw:
                    dctx = int(raw["default_ctx"])
                    if dctx in SAFE_CTX_OPTIONS[rt["default_profile"]]:
                        rt["default_ctx"] = dctx
                if "ngl" in raw:
                    rt["ngl"] = max(0, min(999, int(raw["ngl"])))
                if raw.get("custom_llama_url"):
                    rt["custom_llama_url"] = str(raw["custom_llama_url"])
        except Exception:
            pass
    return rt


def write_runtime(data: dict[str, Any]) -> dict[str, Any]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    cur = read_runtime()
    cur.update(data)
    RUNTIME_FILE.write_text(json.dumps(cur, indent=2) + "\n", encoding="utf-8")
    return cur


# Dynamic module-level path getters (kept as attributes via helpers for callers)
def get_server_bin() -> pathlib.Path:
    return pathlib.Path(read_runtime()["server_bin"])


def get_target_model() -> pathlib.Path:
    return pathlib.Path(read_runtime()["target_model"])


def get_draft_model() -> pathlib.Path:
    return pathlib.Path(read_runtime()["draft_model"])


# Backward-compat attributes evaluated at import time for legacy scripts
SERVER_BIN = get_server_bin()
TARGET_MODEL = get_target_model()
DRAFT_MODEL = get_draft_model()
DEFAULT_CTX = DEFAULT_CTX_WINDOWS_16G if is_windows() else DEFAULT_CTX_LINUX


def read_config() -> dict[str, Any]:
    """Reads persisted user defaults (profile, ctx, sandbox_ttl, optional ngl)."""
    rt = read_runtime()
    default_prof = rt.get("default_profile", DEFAULT_PROFILE)
    default_ctx = int(rt.get("default_ctx", DEFAULT_CTX_WINDOWS_16G if is_windows() else DEFAULT_CTX_LINUX))
    if default_ctx not in SAFE_CTX_OPTIONS.get(default_prof, [4096, 8192, 16384]):
        default_ctx = DEFAULT_CTX_WINDOWS_16G if is_windows() else DEFAULT_CTX_LINUX
    cfg: dict[str, Any] = {"profile": default_prof, "ctx": default_ctx, "sandbox_ttl": DEFAULT_SANDBOX_TTL}
    if CONFIG_FILE.exists():
        try:
            raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            prof = raw.get("profile")
            if prof in PROFILES:
                cfg["profile"] = prof
            ctx = int(raw.get("ctx", default_ctx))
            if ctx in SAFE_CTX_OPTIONS[cfg["profile"]]:
                cfg["ctx"] = ctx
            ttl = raw.get("sandbox_ttl")
            if ttl in SANDBOX_TTL_OPTIONS:
                cfg["sandbox_ttl"] = ttl
            if "ngl" in raw:
                cfg["ngl"] = max(0, min(999, int(raw["ngl"])))
        except Exception:
            pass
    return cfg


def write_config(profile: str, ctx: int, sandbox_ttl: str | None = None, ngl: int | None = None) -> dict[str, Any]:
    if profile not in PROFILES:
        raise ValueError(f"Unknown profile: {profile}")
    ctx = int(ctx)
    if ctx not in SAFE_CTX_OPTIONS[profile]:
        raise ValueError(f"ctx={ctx} is not a valid snap value for profile '{profile}': {SAFE_CTX_OPTIONS[profile]}")
    cur = read_config()
    ttl = sandbox_ttl if sandbox_ttl in SANDBOX_TTL_OPTIONS else cur["sandbox_ttl"]
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    cfg: dict[str, Any] = {"profile": profile, "ctx": ctx, "sandbox_ttl": ttl}
    if ngl is not None:
        cfg["ngl"] = max(0, min(999, int(ngl)))
    elif "ngl" in cur:
        cfg["ngl"] = cur["ngl"]
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    return cfg


def set_sandbox_ttl(ttl_key: str) -> dict[str, Any]:
    if ttl_key not in SANDBOX_TTL_OPTIONS:
        raise ValueError(f"Invalid sandbox_ttl: {ttl_key} (allowed: {list(SANDBOX_TTL_OPTIONS)})")
    cur = read_config()
    return write_config(cur["profile"], cur["ctx"], sandbox_ttl=ttl_key)


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if _psutil is not None:
        try:
            p = _psutil.Process(pid)
            return p.is_running() and p.status() != _psutil.STATUS_ZOMBIE
        except Exception:
            return False
    if is_windows():
        try:
            r = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=3,
            )
            return str(pid) in (r.stdout or "")
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def read_pid(path: pathlib.Path) -> int | None:
    try:
        pid = int(path.read_text(encoding="utf-8").strip())
        return pid if _pid_alive(pid) else None
    except Exception:
        return None


def read_state() -> dict[str, Any]:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def write_state(data: dict[str, Any]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _read_int_sys(path: str) -> int | None:
    try:
        return int(pathlib.Path(path).read_text(encoding="utf-8").strip())
    except Exception:
        return None


def _parse_proc_meminfo() -> dict[str, float | None]:
    out: dict[str, float | None] = {"mem_avail_mib": None, "mem_used_mib": None, "swap_used_mib": None}
    try:
        kv: dict[str, int] = {}
        for line in pathlib.Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            parts = line.split(":")
            if len(parts) == 2:
                val = parts[1].strip().split()[0]
                if val.isdigit():
                    kv[parts[0].strip()] = int(val)
        tot = kv.get("MemTotal")
        avail = kv.get("MemAvailable")
        sw_tot = kv.get("SwapTotal")
        sw_free = kv.get("SwapFree")
        if avail is not None:
            out["mem_avail_mib"] = round(avail / 1024.0, 1)
        if tot is not None and avail is not None:
            out["mem_used_mib"] = round((tot - avail) / 1024.0, 1)
        if sw_tot is not None and sw_free is not None:
            out["swap_used_mib"] = round((sw_tot - sw_free) / 1024.0, 1)
    except Exception:
        pass
    return out


def _get_nvidia_smi_telemetry() -> dict[str, float | None]:
    out: dict[str, float | None] = {}
    if not shutil.which("nvidia-smi"):
        return out
    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,temperature.gpu,power.draw,clocks.gr", "--format=csv,noheader,nounits"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2.5,
        )
        if r.returncode != 0 or not r.stdout.strip():
            return out
        first = r.stdout.strip().splitlines()[0]
        parts = [p.strip() for p in first.split(",")]
        def _f(idx: int) -> float | None:
            if idx >= len(parts) or parts[idx] in ("", "N/A", "[N/A]"):
                return None
            try:
                return float(parts[idx])
            except ValueError:
                return None
        mem = _f(0)
        if mem is not None:
            out["vram_used_mib"] = round(mem, 1)
            out["gpu_total_used_mib"] = round(mem, 1)
        temp = _f(1)
        if temp is not None:
            out["gpu_edge_c"] = round(temp, 1)
        pwr = _f(2)
        if pwr is not None:
            out["ppt_avg_w"] = round(pwr, 2)
        clk = _f(3)
        if clk is not None:
            out["sclk_mhz"] = round(clk, 0)
    except Exception:
        pass
    return out


def _get_windows_telemetry() -> dict[str, Any]:
    out: dict[str, Any] = {
        "vram_used_mib": None,
        "gtt_used_mib": None,
        "gpu_total_used_mib": None,
        "mem_avail_mib": None,
        "mem_total_mib": None,
        "mem_used_mib": None,
        "swap_used_mib": None,
        "zram_orig_mib": None,
        "ppt_avg_w": None,
        "sclk_mhz": None,
        "gpu_edge_c": None,
    }
    if _psutil is not None:
        try:
            vm = _psutil.virtual_memory()
            sm = _psutil.swap_memory()
            out["mem_avail_mib"] = round(vm.available / 1048576.0, 1)
            out["mem_total_mib"] = round(vm.total / 1048576.0, 1)
            out["mem_used_mib"] = round((vm.total - vm.available) / 1048576.0, 1)
            out["swap_used_mib"] = round(sm.used / 1048576.0, 1)
        except Exception:
            pass
    out.update(_get_nvidia_smi_telemetry())
    return out


def get_telemetry() -> dict[str, Any]:
    """Cross-platform RAM/GPU telemetry (precise /proc+/sys on Linux; psutil+nvidia-smi fallback on Windows)."""
    if is_windows():
        return _get_windows_telemetry()

    out: dict[str, Any] = {
        "vram_used_mib": None,
        "gtt_used_mib": None,
        "gpu_total_used_mib": None,
        "mem_avail_mib": None,
        "zram_orig_mib": None,
        "ppt_avg_w": None,
        "sclk_mhz": None,
        "gpu_edge_c": None,
    }
    try:
        vram_u = _read_int_sys("/sys/class/drm/card1/device/mem_info_vram_used")
        gtt_u = _read_int_sys("/sys/class/drm/card1/device/mem_info_gtt_used")
        if vram_u is not None:
            out["vram_used_mib"] = round(vram_u / 1048576.0, 1)
        if gtt_u is not None:
            out["gtt_used_mib"] = round(gtt_u / 1048576.0, 1)
        if vram_u is not None and gtt_u is not None:
            out["gpu_total_used_mib"] = round((vram_u + gtt_u) / 1048576.0, 1)

        if _tg is not None:
            out.update(_tg.parse_meminfo())
            out.update(_tg.parse_zram())
            hw = _tg.find_hwmon("amdgpu")
            if hw:
                p_avg = _tg.read_int(f"{hw}/power1_average")
                f_sclk = _tg.read_int(f"{hw}/freq1_input")
                t_edge = _tg.read_int(f"{hw}/temp1_input")
                out["ppt_avg_w"] = round(p_avg / 1e6, 2) if p_avg is not None else None
                out["sclk_mhz"] = round(f_sclk / 1e6, 0) if f_sclk is not None else None
                out["gpu_edge_c"] = round(t_edge / 1000.0, 1) if t_edge is not None else None
        else:
            out.update(_parse_proc_meminfo())
            if _psutil is not None and out.get("mem_avail_mib") is None:
                vm = _psutil.virtual_memory()
                out["mem_avail_mib"] = round(vm.available / 1048576.0, 1)
    except Exception:
        pass
    return out


def llama_health(port: int, timeout_s: float = 1.5) -> bool:
    try:
        with _NO_PROXY_OPENER.open(f"http://127.0.0.1:{port}/health", timeout=timeout_s) as resp:
            return resp.status == 200
    except Exception:
        return False


def llama_props(port: int, timeout_s: float = 1.0) -> dict[str, Any] | None:
    """GET /props (bypass_sleep=true in llama-server — safe to poll without waking!)."""
    try:
        with _NO_PROXY_OPENER.open(f"http://127.0.0.1:{port}/props", timeout=timeout_s) as resp:
            if resp.status == 200:
                return json.loads(resp.read().decode("utf-8"))
    except Exception:
        pass
    return None


def llama_is_sleeping(port: int, timeout_s: float = 1.0) -> bool:
    props = llama_props(port, timeout_s=timeout_s)
    return bool(props and props.get("is_sleeping") is True)


def is_server_paused() -> bool:
    return bool(read_state().get("paused"))


def pause_llama_server(wait_s: float = 10.0) -> dict[str, Any]:
    """Cleanly stops llama-server to immediately free 100% of VRAM+GTT+RSS while keeping state for Wake."""
    stop_pid_file(SERVER_PID_FILE, wait_s=wait_s)
    state = read_state()
    state["paused"] = True
    state["llama_pid"] = None
    write_state(state)
    return state


def wake_llama_server(wait_ready_s: float = 120.0) -> dict[str, Any]:
    """Restarts llama-server using the saved profile/ctx/port from state.json (or config.json defaults)."""
    st = read_state()
    cfg = read_config()
    profile = str(st.get("profile") or cfg.get("profile") or DEFAULT_PROFILE)
    if profile not in PROFILES:
        profile = DEFAULT_PROFILE
    ctx = int(st.get("ctx") or cfg.get("ctx") or DEFAULT_CTX_LINUX)
    if ctx not in SAFE_CTX_OPTIONS[profile]:
        ctx = SAFE_CTX_OPTIONS[profile][0]
    llama_port = int(st.get("llama_port") or 18080)
    return start_llama_server(profile, llama_port, ctx, wait_ready_s=wait_ready_s, persist_config=False)


def stop_pid_file(path: pathlib.Path, wait_s: float = 8.0) -> bool:
    pid = read_pid(path)
    if pid is None:
        path.unlink(missing_ok=True)
        return False

    if is_windows():
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=max(5.0, wait_s),
            )
        except Exception:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline:
            if not _pid_alive(pid):
                break
            time.sleep(0.15)
        path.unlink(missing_ok=True)
        return True

    # POSIX process group stop
    try:
        os.killpg(pid, signal.SIGTERM)
    except OSError:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            break
        time.sleep(0.15)
    else:
        try:
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    path.unlink(missing_ok=True)
    return True


def build_llama_env(runtime: dict[str, Any] | None = None) -> dict[str, str]:
    rt = runtime if runtime is not None else read_runtime()
    env = os.environ.copy()
    # ONLY enable custom Tile-16 SoA flags on our patched RDNA3 Vulkan build!
    if rt.get("is_custom_rdna3_soa"):
        env["GGML_VK_SOA_REPACK"] = "1"
        env["GGML_VK_SOA_MMV_MAX_N"] = "6"
    else:
        env.pop("GGML_VK_SOA_REPACK", None)
        env.pop("GGML_VK_SOA_MMV_MAX_N", None)
    if is_linux():
        env.setdefault("MALLOC_ARENA_MAX", "2")
        env.setdefault("MALLOC_TRIM_THRESHOLD_", "131072")
        radeon_icd = "/usr/share/vulkan/icd.d/radeon_icd.x86_64.json"
        if rt.get("backend", "vulkan") == "vulkan" and rt.get("is_custom_rdna3_soa") and os.path.exists(radeon_icd):
            env.setdefault("VK_DRIVER_FILES", radeon_icd)
    return env


def kv_cache_dir() -> pathlib.Path:
    return DATA_DIR / "kv_cache"


def ensure_kv_cache_dir() -> pathlib.Path:
    d = kv_cache_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d


def build_llama_cmd(profile: str, llama_port: int, ctx: int, runtime: dict[str, Any] | None = None, config: dict[str, Any] | None = None) -> list[str]:
    rt = runtime if runtime is not None else read_runtime()
    user_cfg = config if config is not None else read_config()
    p_cfg = PROFILES[profile]
    ngl = int(user_cfg.get("ngl", rt.get("ngl", 99)))
    # Keep 512 MiB in-RAM prompt cache at <=16K ctx so compactions / subtasks /
    # intent_spec calls do not force full 15-55s re-prefills of the active chat.
    # Above 16K ctx keep --cache-ram 0 to preserve unified-RAM headroom.
    use_ram_cache = int(ctx) <= 16384
    is_foreign_win = os.name != "nt" and "\\" in str(rt.get("server_bin", ""))
    kv_dir = kv_cache_dir()
    use_slot_save = use_ram_cache and not is_foreign_win and kv_dir.is_dir()
    cmd = [
        str(rt["server_bin"]),
        "-m", str(rt["target_model"]),
        "-a", "muse-glimmer-1.5-30b",
        "-ngl", str(ngl),
        "-c", str(ctx),
        "-b", "512",
        "-np", "1",
        "--ctx-checkpoints", "1",
        "--cache-ram", "512" if use_ram_cache else "0",
        *([] if use_ram_cache else ["--no-cache-idle-slots"]),
        *(["--slot-save-path", str(kv_dir)] if use_slot_save else []),
        "--no-reasoning-preserve",
        "--no-warmup",
        "--no-slots",
        "--threads-http", "2",
        "--poll", "0",
        "--prio", "-1",
        "--sleep-idle-seconds", str(SLEEP_IDLE_SECONDS),
        "-ctk", "f16",
        "-ctv", "f16",
        "-fa", "1",
        "-lm", "mmap",
        "--jinja",
        "--host", "127.0.0.1",
        "--port", str(llama_port),
        "--no-ui",
    ]
    if p_cfg["use_draft"]:
        cmd += [
            "-md", str(rt["draft_model"]),
            "--spec-type", "draft-dflash2",
            "-ngld", str(ngl),
            "-ctkd", "f16",
            "-ctvd", "f16",
            "--spec-draft-n-max", str(p_cfg["dm"]),
            "--spec-draft-p-min", "0.70",
            "--override-tensor-draft",
            "selector_predecessor.weight=CPU,selector_successor.weight=CPU",
        ]
    return cmd


def spawn_detached(
    cmd: list[str],
    log_path: pathlib.Path,
    *,
    env: dict[str, str] | None = None,
    cwd: str | None = None,
    oom_score_adj: int | None = None,
) -> subprocess.Popen[Any]:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_f = open(log_path, "a", encoding="utf-8")
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": log_f,
        "stderr": subprocess.STDOUT,
        "env": env,
        "cwd": cwd,
    }
    if is_windows():
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        kwargs["creationflags"] = flags
    elif oom_score_adj is not None:
        adj_str = str(int(oom_score_adj))

        def _preexec() -> None:
            os.setsid()
            try:
                with open("/proc/self/oom_score_adj", "w", encoding="utf-8") as _of:
                    _of.write(adj_str)
            except OSError:
                pass

        kwargs["preexec_fn"] = _preexec
    else:
        kwargs["start_new_session"] = True
    try:
        proc = subprocess.Popen(cmd, **kwargs)
    finally:
        log_f.close()
    return proc


def start_llama_server(
    profile: str, llama_port: int, ctx: int, wait_ready_s: float = 120.0, *, persist_config: bool = False
) -> dict[str, Any]:
    if profile not in PROFILES:
        raise ValueError(f"Unknown profile: {profile}")
    allowed = SAFE_CTX_OPTIONS[profile]
    ctx = int(ctx)
    if ctx not in allowed:
        raise ValueError(f"ctx={ctx} is outside safe snap limits for profile '{profile}': {allowed}")
    rt = read_runtime()
    srv_bin = pathlib.Path(rt["server_bin"])
    tgt_model = pathlib.Path(rt["target_model"])
    if not srv_bin.exists():
        raise FileNotFoundError(f"llama-server binary not found: {srv_bin}")
    if not tgt_model.exists():
        raise FileNotFoundError(f"Target GGUF model not found: {tgt_model}")
    if PROFILES[profile]["use_draft"] and not pathlib.Path(rt["draft_model"]).exists():
        raise FileNotFoundError(f"Draft DFlash-2 model not found: {rt['draft_model']}")

    p_cfg = PROFILES[profile]
    stop_pid_file(SERVER_PID_FILE, wait_s=10.0)
    time.sleep(0.4)

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    ensure_kv_cache_dir()
    env = build_llama_env(rt)
    cmd = build_llama_cmd(profile, llama_port, ctx, runtime=rt)

    with open(SERVER_LOG_FILE, "a", encoding="utf-8") as lf:
        lf.write(f"\n=== START profile={profile} dm={p_cfg['dm']} ctx={ctx} port={llama_port} soa={rt.get('is_custom_rdna3_soa')} ===\n")

    proc = spawn_detached(cmd, SERVER_LOG_FILE, env=env, cwd=str(srv_bin.parent), oom_score_adj=600)
    SERVER_PID_FILE.write_text(str(proc.pid), encoding="utf-8")

    deadline = time.monotonic() + wait_ready_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            SERVER_PID_FILE.unlink(missing_ok=True)
            raise RuntimeError(f"llama-server exited early with code {proc.returncode}; see {SERVER_LOG_FILE}")
        if llama_health(llama_port, timeout_s=1.0):
            state = read_state()
            state.update(
                {
                    "profile": profile,
                    "dm": p_cfg["dm"],
                    "ctx": ctx,
                    "llama_port": llama_port,
                    "llama_pid": proc.pid,
                    "backend": rt.get("backend", "vulkan"),
                    "is_custom_rdna3_soa": bool(rt.get("is_custom_rdna3_soa")),
                    "paused": False,
                }
            )
            write_state(state)
            if persist_config:
                write_config(profile, ctx)
            return state
        time.sleep(0.35)

    stop_pid_file(SERVER_PID_FILE)
    raise TimeoutError(f"llama-server did not become healthy within {wait_ready_s}s; see {SERVER_LOG_FILE}")
