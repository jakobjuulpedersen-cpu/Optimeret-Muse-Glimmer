#!/usr/bin/env bash
set -euo pipefail

# Idempotent 1-command Linux installer for Muse Glimmer 1.5 (official sources only).
# Supports optional flags: --model iq2_xs|iq3_xxs  --custom-llama-url <url>

MODEL="iq2_xs"
CUSTOM_LLAMA_URL=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --model) MODEL="${2:?missing value}"; shift 2 ;;
    --custom-llama-url) CUSTOM_LLAMA_URL="${2:?missing value}"; shift 2 ;;
    -h|--help)
      echo "Usage: ./install.sh [--model iq2_xs|iq3_xxs] [--custom-llama-url <url>]"
      exit 0
      ;;
    *) echo "Unknown arg: $1" >&2; exit 1 ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="${SCRIPT_DIR}/app"
DATA_DIR="${APP_DIR}/data"
MODELS_DIR="${SCRIPT_DIR}/models"
TOOLS_DIR="${SCRIPT_DIR}/tools"
LLAMA_DIR="${SCRIPT_DIR}/llama"
CUSTOM_DIR="${SCRIPT_DIR}/llama-vk-custom"
BIN_DIR="${HOME}/.local/bin"

mkdir -p "$DATA_DIR" "$MODELS_DIR" "$BIN_DIR"

echo "==> Trin 1/6: Tjekker diskplads og sandkasse (bubblewrap)"
FREE_KB="$(df -Pk "$SCRIPT_DIR" | awk 'NR==2 {print $4}')"
FREE_GB="$((FREE_KB / 1024 / 1024))"
echo "    Ledig disk: ${FREE_GB} GiB"
if [[ "$FREE_GB" -lt 22 ]]; then
  echo "For lidt ledig diskplads (${FREE_GB} GiB < 22 GiB)." >&2
  exit 1
fi
if command -v bwrap >/dev/null 2>&1; then
  echo "    [OK] bubblewrap (bwrap) fundet"
else
  echo "    [!] bubblewrap (bwrap) mangler — installer fx 'sudo dnf install bubblewrap' eller 'sudo apt install bubblewrap' for Sandkasse-mode."
fi

echo "==> Trin 2/6: Opsaetter Astral uv + Python 3.12 venvs"
if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="${HOME}/.local/bin:${PATH}"
fi
VENV_DIR="${APP_DIR}/.venv"
VENV_PY="${VENV_DIR}/bin/python"
if [[ ! -x "$VENV_PY" ]]; then
  uv venv --python 3.12 "$VENV_DIR"
fi
uv pip install --python "$VENV_PY" -r "${APP_DIR}/requirements.txt"

SB_VENV="${APP_DIR}/sandbox_venv"
if [[ ! -x "${SB_VENV}/bin/python" ]]; then
  uv venv --python 3.12 "$SB_VENV"
  uv pip install --python "${SB_VENV}/bin/python" \
    numpy scipy h5py pandas openpyxl pypdf pdfplumber \
    python-docx python-pptx matplotlib pillow pyyaml tabulate
fi
uv pip install --python "${SB_VENV}/bin/python" ruff pytest
echo "    [OK] app/.venv og app/sandbox_venv klar"

echo "==> Trin 3/6: Bygger eller henter llama-server"
SERVER_BIN=""
IS_CUSTOM_SOA="false"
BACKEND="vulkan"
if command -v nvidia-smi >/dev/null 2>&1; then
  BACKEND="cuda"
fi

if [[ -x "${CUSTOM_DIR}/build/bin/llama-server" ]]; then
  SERVER_BIN="${CUSTOM_DIR}/build/bin/llama-server"
  IS_CUSTOM_SOA="true"
  echo "    [OK] Eksisterende RDNA3 SoA build fundet: $SERVER_BIN"
elif [[ -x "${LLAMA_DIR}/llama-server" ]]; then
  SERVER_BIN="${LLAMA_DIR}/llama-server"
  echo "    [OK] Eksisterende llama-server fundet: $SERVER_BIN"
elif [[ -n "$CUSTOM_LLAMA_URL" ]]; then
  mkdir -p "$LLAMA_DIR"
  curl -L -C - --retry 5 --fail -o "${LLAMA_DIR}/llama.tar.gz" "$CUSTOM_LLAMA_URL"
  tar -xf "${LLAMA_DIR}/llama.tar.gz" -C "$LLAMA_DIR"
  rm -f "${LLAMA_DIR}/llama.tar.gz"
  SERVER_BIN="$(find "$LLAMA_DIR" -name llama-server -type f | head -n 1)"
  IS_CUSTOM_SOA="true"
elif [[ "$BACKEND" == "vulkan" ]] && command -v cmake >/dev/null 2>&1 && command -v git >/dev/null 2>&1 && command -v glslc >/dev/null 2>&1; then
  echo "    Bygger lokal llama-vk-custom (b13806 + Tile-16 SoA patch)..."
  git clone --depth 1 --branch b13806 https://github.com/ggml-org/llama.cpp.git "$CUSTOM_DIR"
  git -C "$CUSTOM_DIR" apply "${TOOLS_DIR}/llama_vk_soa_rdna3.patch"
  cmake -S "$CUSTOM_DIR" -B "${CUSTOM_DIR}/build" \
    -DCMAKE_BUILD_TYPE=Release -DGGML_VULKAN=ON -DLLAMA_CURL=OFF \
    -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_SERVER=ON
  cmake --build "${CUSTOM_DIR}/build" --target llama-server -j "$(nproc)"
  SERVER_BIN="${CUSTOM_DIR}/build/bin/llama-server"
  IS_CUSTOM_SOA="true"
else
  echo "    Henter officiel pre-built Linux release fra ggml-org/llama.cpp (>= b13806)..."
  mkdir -p "$LLAMA_DIR"
  ASSET_URL="$("$VENV_PY" - "$BACKEND" <<'PY'
import json, re, sys, urllib.request
backend = sys.argv[1]
req = urllib.request.Request(
    "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=40",
    headers={"User-Agent": "Muse-Glimmer-Installer/1.0"},
)
rels = json.loads(urllib.request.urlopen(req, timeout=20).read().decode("utf-8"))
pat = r"bin-ubuntu-vulkan-x64\.tar\.gz$" if backend == "vulkan" else r"bin-ubuntu-x64\.tar\.gz$"
for rel in rels:
    m = re.match(r"^b(\d+)$", rel.get("tag_name", ""))
    if not m or int(m.group(1)) < 13806:
        continue
    for a in rel.get("assets", []):
        if re.search(pat, a.get("name", "")):
            print(a["browser_download_url"])
            sys.exit(0)
sys.exit(1)
PY
)"
  curl -L -C - --retry 5 --fail -o "${LLAMA_DIR}/llama.tar.gz" "$ASSET_URL"
  tar -xf "${LLAMA_DIR}/llama.tar.gz" -C "$LLAMA_DIR"
  rm -f "${LLAMA_DIR}/llama.tar.gz"
  SERVER_BIN="$(find "$LLAMA_DIR" -name llama-server -type f | head -n 1)"
fi

if [[ -z "$SERVER_BIN" || ! -x "$SERVER_BIN" ]]; then
  echo "Kunne ikke finde eksekverbar llama-server!" >&2
  exit 1
fi
chmod +x "$SERVER_BIN"

echo "==> Trin 4/6: Henter officielle HuggingFace-modeller & koerer kirurgisk requant"
if [[ "$MODEL" == "iq3_xxs" ]]; then
  TGT_RAW="Muse-Glimmer-1.5-30B-GSQ-RCO-IQ3_XXS.gguf"
  TGT_OUT="Muse-Glimmer-1.5-30B-GSQ-RCO-IQ3_XXS-embdQ4_K.gguf"
else
  TGT_RAW="Muse-Glimmer-1.5-30B-GSQ-RCO-IQ2_XS.gguf"
  TGT_OUT="Muse-Glimmer-1.5-30B-GSQ-RCO-IQ2_XS-embdQ4_K.gguf"
fi

if [[ ! -f "${MODELS_DIR}/${TGT_OUT}" ]]; then
  curl -L -C - --retry 5 --fail -o "${MODELS_DIR}/${TGT_RAW}" \
    "https://huggingface.co/ISTA-DASLab/Muse-Glimmer-1.5-30B-GSQ-RCO-GGUF/resolve/main/${TGT_RAW}"
  LIB_DIR="$(dirname "$SERVER_BIN")"
  LIB_GGML="$(find "$LIB_DIR" -maxdepth 2 -name 'libggml-base.so*' | head -n 1 || true)"
  LD_LIBRARY_PATH="${LIB_DIR}:${LD_LIBRARY_PATH:-}" \
    "$VENV_PY" "${TOOLS_DIR}/requant_embd.py" \
      --src "${MODELS_DIR}/${TGT_RAW}" \
      --dst "${MODELS_DIR}/${TGT_OUT}" \
      ${LIB_GGML:+--libggml "$LIB_GGML"} \
      --report "${DATA_DIR}/requant_report.json"
  rm -f "${MODELS_DIR}/${TGT_RAW}"
fi

DFT_RAW="Muse-Glimmer-1.5-30B-DFlash-Q2_K_smart.gguf"
DFT_MID="Muse-Glimmer-1.5-30B-DFlash-Q2_K_smart-b13806.gguf"
DFT_OUT="Muse-Glimmer-1.5-30B-DFlash-Q2_K_smart-convQ8_0.gguf"
if [[ ! -f "${MODELS_DIR}/${DFT_OUT}" ]]; then
  if [[ ! -f "${MODELS_DIR}/${DFT_MID}" ]]; then
    curl -L -C - --retry 5 --fail -o "${MODELS_DIR}/${DFT_RAW}" \
      "https://huggingface.co/spiritbuun/Muse-Glimmer-1.5-30B-DFlash-GGUF/resolve/main/${DFT_RAW}"
    NEEDS_RENAME="$("$VENV_PY" -c "import sys; b=open(sys.argv[1],'rb').read(2*1024*1024); print('1' if b'selector.hidden_proj.weight' in b else '0')" "${MODELS_DIR}/${DFT_RAW}")"
    if [[ "$NEEDS_RENAME" == "1" ]]; then
      "$VENV_PY" "${TOOLS_DIR}/rename_dflash2_tensors.py" "${MODELS_DIR}/${DFT_RAW}" "${MODELS_DIR}/${DFT_MID}"
      rm -f "${MODELS_DIR}/${DFT_RAW}"
    else
      mv "${MODELS_DIR}/${DFT_RAW}" "${MODELS_DIR}/${DFT_MID}"
    fi
  fi
  LIB_DIR="$(dirname "$SERVER_BIN")"
  LIB_GGML="$(find "$LIB_DIR" -maxdepth 2 -name 'libggml-base.so*' | head -n 1 || true)"
  if LD_LIBRARY_PATH="${LIB_DIR}:${LD_LIBRARY_PATH:-}" \
    "$VENV_PY" "${TOOLS_DIR}/requant_dflash_conv_q8.py" \
      --src "${MODELS_DIR}/${DFT_MID}" \
      --dst "${MODELS_DIR}/${DFT_OUT}" \
      ${LIB_GGML:+--libggml "$LIB_GGML"} \
      --report "${DATA_DIR}/requant_convQ8_0_report.json"; then
    rm -f "${MODELS_DIR}/${DFT_MID}"
  else
    echo "Advarsel: requant_dflash_conv_q8.py fejlede — bruger ${DFT_MID}"
    DFT_OUT="$DFT_MID"
  fi
fi

echo "==> Trin 5/6: Skriver runtime.json og config.json"
"$VENV_PY" - "$SERVER_BIN" "$BACKEND" "$IS_CUSTOM_SOA" "${MODELS_DIR}/${TGT_OUT}" "${MODELS_DIR}/${DFT_OUT}" "$DATA_DIR" <<'PY'
import json, pathlib, sys
srv, backend, soa, tgt, dft, ddir = sys.argv[1:]
p = pathlib.Path(ddir)
p.mkdir(parents=True, exist_ok=True)
(p / "runtime.json").write_text(json.dumps({
    "server_bin": srv,
    "backend": backend,
    "is_custom_rdna3_soa": soa == "true",
    "default_profile": "code",
    "default_ctx": 16384,
    "ngl": 99,
    "target_model": tgt,
    "draft_model": dft,
    "custom_llama_url": "",
}, indent=2) + "\n")
cfg_p = p / "config.json"
if not cfg_p.exists():
    cfg_p.write_text(json.dumps({"profile": "code", "ctx": 16384, "sandbox_ttl": "7d"}, indent=2) + "\n")
PY

echo "==> Trin 6/6: Installerer Muse_Glimmer wrapper i ${BIN_DIR}"
cat > "${BIN_DIR}/Muse_Glimmer" <<WRAP
#!/usr/bin/env bash
set -euo pipefail
exec "${VENV_PY}" "${APP_DIR}/cli.py" "\$@"
WRAP
chmod +x "${BIN_DIR}/Muse_Glimmer"
ln -sf "${BIN_DIR}/Muse_Glimmer" "${BIN_DIR}/muse-glimmer"

echo ""
echo "Installation faerdig! Koer: Muse_Glimmer start  (eller tjek systemet med: Muse_Glimmer doctor)"
