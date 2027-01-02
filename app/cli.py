#!/usr/bin/env python3
"""Unified cross-platform CLI for Muse Glimmer 1.5 (start / stop / status / doctor)."""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import platform
import secrets
import shutil
import subprocess
import sys
import time
import urllib.request
import webbrowser

APP_DIR = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(APP_DIR))

import db as _db  # noqa: E402
import sandbox as _sb  # noqa: E402
import server_mgr as _sm  # noqa: E402


def _wait_web_ready(port: int, proc: subprocess.Popen, wait_s: float = 15.0) -> bool:
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(f"http://127.0.0.1:{port}/", timeout=1.0) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(0.2)
    return False


def cmd_start(args: argparse.Namespace) -> int:
    cfg = _sm.read_config()
    rt = _sm.read_runtime()
    mode = args.mode or cfg["profile"]
    ctx = int(args.ctx) if args.ctx else int(cfg["ctx"])
    llama_port = int(args.llama_port)
    web_port = int(args.web_port)
    workdir = args.workdir or os.getcwd()

    if mode not in _sm.PROFILES:
        print(f"Ugyldig --mode: {mode} (forventet: code|free|base)", file=sys.stderr)
        return 1
    if ctx not in _sm.SAFE_CTX_OPTIONS[mode]:
        print(f"Ugyldig --ctx={ctx} for '{mode}'. Tilladte: {_sm.SAFE_CTX_OPTIONS[mode]}", file=sys.stderr)
        return 1

    _sm.DATA_DIR.mkdir(parents=True, exist_ok=True)
    # Stop any running instance cleanly so two 30B models never coexist in RAM
    cmd_stop(argparse.Namespace(quiet=True))

    # Clean expired non-session sandboxes before launch
    ttl_key = cfg.get("sandbox_ttl", _sm.DEFAULT_SANDBOX_TTL)
    ttl_s = _sm.SANDBOX_TTL_OPTIONS.get(ttl_key, 7 * 86400)
    if ttl_s > 0 and not os.getenv("MUSE_EVAL"):
        cdb = _db.ChatDB(_sm.DATA_DIR / "chats.db")
        cleared = _sb.SandboxManager().cleanup_expired(ttl_s, session_end=False, db=cdb)
        cdb.close()
        if cleared:
            print(f"Ryddede {len(cleared)} udløbne sandkasse(r) (TTL={ttl_key}).")

    # Fresh 256-bit per-session auth token
    token = secrets.token_urlsafe(32)
    _sm.TOKEN_FILE.write_text(token, encoding="utf-8")
    if not _sm.is_windows():
        try:
            os.chmod(_sm.TOKEN_FILE, 0o600)
        except OSError:
            pass

    soa_note = "SoA-v4" if rt.get("is_custom_rdna3_soa") else "stock"
    print(f"Starter llama-server (mode={mode}, ctx={ctx}, backend={rt.get('backend')}/{soa_note}, port={llama_port})…", flush=True)
    _sm.start_llama_server(mode, llama_port, ctx, wait_ready_s=120.0)

    print(f"Starter lokal web-backend på http://127.0.0.1:{web_port}…", flush=True)
    py_exe = sys.executable
    web_cmd = [
        py_exe,
        str(APP_DIR / "app.py"),
        "--port", str(web_port),
        "--llama-port", str(llama_port),
        "--workdir", workdir,
        "--token-file", str(_sm.TOKEN_FILE),
    ]
    wproc = _sm.spawn_detached(web_cmd, _sm.WEB_LOG_FILE, env=os.environ.copy(), cwd=str(APP_DIR))
    _sm.WEB_PID_FILE.write_text(str(wproc.pid), encoding="utf-8")

    if not _wait_web_ready(web_port, wproc, wait_s=15.0):
        print(f"Web-backend startede ikke rent; tjek {_sm.WEB_LOG_FILE}", file=sys.stderr)
        cmd_stop(argparse.Namespace(quiet=True))
        return 1

    url = f"http://127.0.0.1:{web_port}/?token={token}"
    print(f"Klar! Web-UI: http://127.0.0.1:{web_port}/ (TTL={ttl_key}, token gemt i {_sm.TOKEN_FILE})")
    if not args.no_browser:
        try:
            webbrowser.open(url)
        except Exception as e:
            print(f"Kunne ikke åbne browser automatisk ({e}). Åbn denne URL:\n  {url}")
    else:
        print(f"Session URL: {url}")
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    w = _sm.stop_pid_file(_sm.WEB_PID_FILE, wait_s=6.0)
    l = _sm.stop_pid_file(_sm.SERVER_PID_FILE, wait_s=10.0)
    if w or l:
        time.sleep(0.5)
    cfg = _sm.read_config()
    cleared: list[str] = []
    if cfg.get("sandbox_ttl") == "session" and not os.getenv("MUSE_EVAL"):
        cdb = _db.ChatDB(_sm.DATA_DIR / "chats.db")
        cleared = _sb.SandboxManager().cleanup_expired(0, session_end=True, db=cdb)
        cdb.close()
    if not getattr(args, "quiet", False):
        tel = _sm.get_telemetry()
        extra = f" | Ryddede session-sandkasser={len(cleared)}" if cleared else ""
        gpu_s = f"{tel.get('gpu_total_used_mib')} MiB" if tel.get("gpu_total_used_mib") is not None else "N/A"
        mem_s = f"{tel.get('mem_avail_mib')} MiB" if tel.get("mem_avail_mib") is not None else "N/A"
        print(f"Stoppet: web={'ja' if w else 'nej'}, llama-server={'ja' if l else 'nej'}{extra} | GPU={gpu_s} | MemAvail={mem_s}")
    return 0


def cmd_status(_args: argparse.Namespace) -> int:
    st = _sm.read_state()
    cfg = _sm.read_config()
    rt = _sm.read_runtime()
    wpid = _sm.read_pid(_sm.WEB_PID_FILE)
    lpid = _sm.read_pid(_sm.SERVER_PID_FILE)
    lport = int(st.get("llama_port", 8080))
    wport = int(st.get("web_port", 8081))
    health = _sm.llama_health(lport) if lpid else False
    tel = _sm.get_telemetry()
    mgr = _sb.SandboxManager()
    soa = "SoA-v4" if rt.get("is_custom_rdna3_soa") else "stock"
    if _sm.is_windows():
        d_ok, d_info = _sb.docker_is_available()
        sb_str = f"docker ({d_info}, image={'ok' if _sb.docker_image_exists() else 'mangler'})" if d_ok else f"docker (IKKE KLAR: {d_info})"
    else:
        sb_str = f"bubblewrap ({mgr.mem_cap_label()})" if mgr.engine == "bubblewrap" else "unavailable"
    gpu_s = f"{tel.get('gpu_total_used_mib')} MiB" if tel.get("gpu_total_used_mib") is not None else "N/A"
    mem_s = f"{tel.get('mem_avail_mib')} MiB" if tel.get("mem_avail_mib") is not None else "N/A"
    print(f"llama-server : {'RUNNING' if lpid else 'STOPPED'} (pid={lpid}, port={lport}, health={health}, profile={st.get('profile') or cfg['profile']}, dm={st.get('dm')}, ctx={st.get('ctx') or cfg['ctx']}, {rt.get('backend')}/{soa})")
    print(f"web-backend  : {'RUNNING' if wpid else 'STOPPED'} (pid={wpid}, port={wport}, url=http://127.0.0.1:{wport}/)")
    print(f"sandkasse    : {sb_str} | TTL={cfg.get('sandbox_ttl')}")
    print(f"GPU VRAM+GTT : {gpu_s} (VRAM={tel.get('vram_used_mib')}, GTT={tel.get('gtt_used_mib')})")
    print(f"MemAvailable : {mem_s} | zram_orig={tel.get('zram_orig_mib')}")
    return 0


def cmd_doctor(_args: argparse.Namespace) -> int:
    print("=== Muse Glimmer 1.5 Doctor ===")
    os_str = f"{platform.system()} {platform.release()} ({platform.machine()})"
    print(f"OS / Arch    : {os_str}")
    print(f"Python       : {sys.version.split()[0]} ({sys.executable})")

    # RAM & Disk
    tel = _sm.get_telemetry()
    mem_avail = tel.get("mem_avail_mib")
    mem_tot = tel.get("mem_total_mib")
    if mem_tot is None and _sm.is_linux():
        try:
            for line in pathlib.Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
                if line.startswith("MemTotal:"):
                    mem_tot = round(int(line.split()[1]) / 1024.0, 1)
                    break
        except Exception:
            pass
    disk = shutil.disk_usage(str(_sm.ENGINE_DIR))
    free_gb = disk.free / (1024 ** 3)
    print(f"RAM          : avail={mem_avail if mem_avail is not None else 'N/A'} MiB / total={mem_tot if mem_tot is not None else 'N/A'} MiB")
    print(f"Disk free    : {free_gb:.1f} GiB ved {_sm.ENGINE_DIR}")

    # Runtime & Models
    rt = _sm.read_runtime()
    cfg = _sm.read_config()
    srv_bin = pathlib.Path(rt["server_bin"])
    tgt = pathlib.Path(rt["target_model"])
    dft = pathlib.Path(rt["draft_model"])
    print(f"runtime.json : {'OK' if _sm.RUNTIME_FILE.exists() else 'auto-detect'} (backend={rt['backend']}, is_custom_rdna3_soa={rt['is_custom_rdna3_soa']}, ngl={rt['ngl']})")
    print(f"config.json  : profile={cfg['profile']}, ctx={cfg['ctx']}, sandbox_ttl={cfg['sandbox_ttl']}")
    print(f"llama-server : {'OK' if srv_bin.exists() else 'MANGLER'} -> {srv_bin}")
    print(f"Target model : {'OK' if tgt.exists() else 'MANGLER'} -> {tgt.name}" + (f" ({tgt.stat().st_size/(1024**3):.2f} GiB)" if tgt.exists() else ""))
    print(f"Draft model  : {'OK' if dft.exists() else 'MANGLER'} -> {dft.name}" + (f" ({dft.stat().st_size/(1024**3):.2f} GiB)" if dft.exists() else ""))

    # GPU / Vulkan devices (read-only --list-devices)
    if srv_bin.exists():
        try:
            r = subprocess.run([str(srv_bin), "--list-devices"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=15)
            lines = [ln.strip() for ln in (r.stdout or "").splitlines() if "Vulkan" in ln or "CUDA" in ln or "Available devices" in ln or "ROCm" in ln]
            print("GPU devices  : " + (" | ".join(lines) if lines else "ingen GPU-enheder fundet"))
        except Exception as e:
            print(f"GPU devices  : fejl ({e})")

    # Linux GTT ceiling info
    if _sm.is_linux():
        gtt_p = pathlib.Path("/sys/class/drm/card1/device/mem_info_gtt_total")
        if gtt_p.exists():
            try:
                gtt_gib = int(gtt_p.read_text().strip()) / (1024 ** 3)
                print(f"GTT loft     : {gtt_gib:.2f} GiB")
            except Exception:
                pass
        ttm_p = pathlib.Path("/sys/module/ttm/parameters/pages_limit")
        if ttm_p.exists():
            try:
                print(f"ttm.pages    : {ttm_p.read_text().strip()}")
            except Exception:
                pass

    # Sandbox backend check
    if _sm.is_windows():
        d_ok, d_info = _sb.docker_is_available()
        img_ok = _sb.docker_image_exists() if d_ok else False
        print(f"Sandkasse    : Docker ({d_info}) | image '{_sb.DOCKER_SANDBOX_IMAGE}': {'OK' if img_ok else 'MANGLER'}")
        wsl_cfg = pathlib.Path.home() / ".wslconfig"
        print(f".wslconfig   : {'OK' if wsl_cfg.exists() else 'ikke fundet (anbefalet på 16 GB RAM: memory=1024MB)'}")
        if not d_ok:
            print(f"  [!] {_sb.DOCKER_NOT_RUNNING_MSG}")
    elif _sm.is_linux():
        bwrap_ok = shutil.which("bwrap") is not None
        venv_ok = _sb.SANDBOX_VENV_DIR.exists()
        sd_ok = _sb._probe_systemd_memcap()
        print(f"Sandkasse    : bwrap={'OK' if bwrap_ok else 'MANGLER'} | sandbox_venv={'OK' if venv_ok else 'MANGLER'} | systemd {_sb.MAX_CMD_PHYS_HIGH}/{_sb.MAX_CMD_PHYS_MEM} + swap {_sb.MAX_CMD_PHYS_SWAP}={'OK' if sd_ok else 'fallback'}")
        if not bwrap_ok:
            print("  [!] bubblewrap (bwrap) mangler — Sandkasse-mode fejler lukket.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="Muse_Glimmer", description="Muse Glimmer 1.5 lokal engine & Web App")
    sub = parser.add_subparsers(dest="cmd")

    p_start = sub.add_parser("start", help="Start llama-server og lokal web-backend")
    p_start.add_argument("--mode", choices=["code", "free", "base"], default="")
    p_start.add_argument("--workdir", default="")
    p_start.add_argument("--ctx", type=int, default=0)
    p_start.add_argument("--llama-port", type=int, default=8080)
    p_start.add_argument("--web-port", type=int, default=8081)
    p_start.add_argument("--no-browser", action="store_true")

    p_stop = sub.add_parser("stop", help="Stop web-backend og llama-server rent")
    p_stop.add_argument("--quiet", action="store_true")

    sub.add_parser("status", help="Vis kørselsstatus, profil, sandkasse og RAM/GPU")
    sub.add_parser("doctor", help="Kør hardware-, Vulkan/CUDA-, model- og sandkasse-selvtjek")

    args = parser.parse_args(argv)
    if args.cmd == "start":
        return cmd_start(args)
    if args.cmd == "stop":
        return cmd_stop(args)
    if args.cmd == "status":
        return cmd_status(args)
    if args.cmd == "doctor":
        return cmd_doctor(args)
    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
