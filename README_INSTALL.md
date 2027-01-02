# Muse Glimmer 1.5 (30B) — Installationsguide (Windows & Linux)

Alt i denne pakke hentes udelukkende fra officielle kilder: **Docker Hub / winget** (Docker Desktop + `python:3.12-slim`), **Astral `uv` / PyPI**, **`ggml-org/llama.cpp`** GitHub Releases og **Hugging Face**.

---

## Systemkrav
- **OS:** Windows 10/11 (64-bit) eller Linux (x86_64)
- **RAM:** Minimum **16 GB** (32 GB giver ekstra plads til `IQ3_XXS` og større kontekst)
- **GPU:** AMD Radeon **780M** / Intel / Vulkan iGPU/GPU (eller NVIDIA CUDA)
- **Diskplads:** **~25 GB ledig** under installation (rydder op til **~10,5 GB** efter requant)

---

## Hurtig start — Windows (PowerShell)

1. Udpak `muse-glimmer-portable.zip` til en fast mappe, fx `C:\AI\Muse_Glimmer\`.
2. Åbn **PowerShell** i den udpakkede mappe (eller dobbeltklik **`install-windows.bat`**) og kør:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
```

*(Har du fået en patchet Radeon 780M Windows `llama-server.exe`-zip fra GitHub Actions/Release, kan du tilføje `-CustomLlamaUrl "https://.../muse-glimmer-llama-vk-soa-win-x64.zip"` for fuld Tile-16 SoA-hastighed!)*

> **Ved første Docker Desktop-installation:** Windows vil bede om Administrator/UAC-godkendelse og evt. kræve en **genstart**. Genstart PC'en, start **Docker Desktop** én gang, og kør derefter den samme kommando igen — `install.ps1` er **idempotent** og springer alle færdige trin over.

Efter installation: åbn et nyt PowerShell-vindue og kør:

```powershell
Muse_Glimmer start
```

---

## Vigtigt specifikt til Ryzen 780M + 16 GB RAM på Windows

1. **Docker Desktop & `.wslconfig` (`memory=1024MB`):**
   - Som standard kan WSL2/Docker på Windows reservere 50 % (8 GB!) af system-RAM'en.
   - `install.ps1` opretter derfor automatisk `%USERPROFILE%\.wslconfig` (med timestamp-backup af evt. eksisterende fil) med `memory=1024MB`, `processors=2` og `swap=0`, så Docker kun har et minimalt aftryk mens den 30B store model kører.
   - Sandkasse-containere kører med `--rm --read-only --cap-drop=ALL --security-opt=no-new-privileges --pids-limit=128 --memory=768m --memory-swap=768m --network=none` (**0 idle container-RAM** og **0 adgang til `C:\Users`**).

2. **Hvis `doctor` / Windows WDDM giver Radeon 780M for lidt GPU-hukommelse:**
   - På 16 GB bærbare med Windows begrænser visse OEM-BIOS'er Radeon 780M's faste UMA-buffer (fx 512 MB eller 2 GB).
   - Hvis `install.ps1` ser under `~10 600 MiB` tilgængelig Vulkan-hukommelse, sætter den automatisk sikker startprofil til **`base`** (~9,0 GiB, uden DFlash-2 drafter), så programmet virker med det samme.
   - Sådan hæver du GPU-hukommelsen for at låse **`code` (dm=11 + DFlash-2)** op:
     - **AMD Adrenalin Software (nemmest):** *Performance → Tuning → Memory / Variable Graphics Memory (VGM)* (hvis understøttet af din laptop), **eller**
     - **Laptop BIOS/UEFI:** Find *UMA Frame Buffer Size* / *Dedicated GPU Memory* (typisk under *Advanced → Graphics*), og prøv fx **4 GB** eller **8 GB** (undgå >8–10 GB på 16 GB RAM så Windows selv har luft).
     - Kør derefter `Muse_Glimmer doctor` for at tjekke den nye Vulkan-grænse.

---

## Linux (1-kommando)

```bash
chmod +x ./install.sh && ./install.sh
```

På Linux bruges **`bubblewrap` (`bwrap`)** + isoleret `app/sandbox_venv` + `systemd-run --user` (`MemoryHigh=1024M`, `MemoryMax=1536M`, `MemorySwapMax=256M`) i stedet for Docker.

---

## Daglig brug

| Kommando | Funktion |
| :--- | :--- |
| `Muse_Glimmer start` | Starter lokal `llama-server` + Web-UI på `127.0.0.1` og åbner browseren |
| `Muse_Glimmer start --mode base` | Kør uden DFlash-2 drafter (sparer ~2 GiB RAM) |
| `Muse_Glimmer start --ctx 8192` | Midlertidigt kontekstloft (`4096 / 8192 / 16384 / 32768`; `65536` i `base`) |
| `Muse_Glimmer status` | Viser kørselsstatus, profil, sandkasse og RAM/GPU |
| `Muse_Glimmer doctor` | Komplet selvtjek af OS, RAM, Vulkan/CUDA, modeller, Docker/`bwrap` og `.wslconfig` |
| `Muse_Glimmer stop` | Lukker web-app og `llama-server` rent ned |

### Fase 11 i v1.3.0

- **Sandkasse → Indstillinger → Kontrol** starter på Hurtig. Grundig genåbner dokumenter og kontrollerer bl.a. genkendelige CSV/JSON-opsummeringer. Ekspert er et tilvalg, hvor samme lokale model gennemgår svar og kontrolresultater i et separat kald.
- Arbejdspanelet viser værktøjskald, fremdrift, kontrolresultater og DFlash-statistik. Du kan tilføje en instruktion undervejs, forberede en fortsættelse efter en afbrydelse og godkende erfaringer til automatisk brug i 90 dage.
- Værktøjer til projekter, logdiagnose, enheder og frekvensanalyse aktiveres efter opgaven. En flerfilsrettelse rulles tilbage ved skrive- eller lintfejl. SISO-rapporter sammenligner beregninger i sandkassen. Appen starter ikke MATLAB på værten.
- Op til tre snapshots af promptens fælles begyndelse gemmes lokalt ved højst 32K kontekst. RAM-cachen er 512 MiB til og med 16K og 0 MiB derover. Windows bruger Docker med 768 MiB. Linux bruger bwrap med systemd-grænser på 1024/1536 MiB og 256 MiB swap, når brugerens systemd understøtter det.

### Hukommelsesoptimering & Pause/Dvale (v1.2.0)
- Installerne kører automatisk `tools/requant_dflash_conv_q8.py` (F16 → Q8_0 på DFlash-2 `conv_proj` + `selector_hidden`, SHA-256-verificeret, 0 % tab på target-kvalitet) og starter med `-b 512`, `--ctx-checkpoints 1` (100 % prefix-cache, maks ~325 MiB Host-RAM mod op til 3,69 GiB) og `-otd selector_*=CPU` — samlet **`-834 MiB` GPU/GTT** (`32K` bruger mindre end den gamle `16K`-baseline).
- **Automatisk dvale (`--sleep-idle-seconds 300`)** frigør `~9,7 GiB` GPU/GTT (`+8,6 GiB` fri RAM) efter 5 min inaktivitet og vækkes kun ved ny besked eller klik på **Væk model** (`GET /props` `is_sleeping`-guard). Knappen **Pause / Frigør RAM** stopper modellen øjeblikkeligt og bevarer chats og sandkasse.

### Arbejdsmiljøer i Web-UI'et
- **Chat:** Ren samtale uden værktøjer.
- **Sandkasse (standard):** Isoleret **Docker-airlock** (Windows) / **Bubblewrap** (Linux) med forudinstalleret **NumPy, SciPy (MATLAB `.mat`), h5py, pandas, openpyxl, pypdf, pdfplumber, python-docx, python-pptx, matplotlib, pillow, PyYAML, tabulate og `g++` (C++20)**. Netværk er slået **fra** som standard (`--network=none`). Fejler lukket hvis Docker Desktop / `bwrap` ikke kører.
  - Upload vilkårlige filer via drag-and-drop eller **Upload**-knappen → `/workspace/uploads/`.
  - Resultater fra `/workspace/outputs/` vises som **Download-kort** + **ZIP alt** i højre sidepanel.
- **Host PC (opt-in):** Skriveoperationer og shell-kommandoer blokerer altid ved **Godkend / Afvis**-kort med eksakt diff/kommando.

## Skills og hukommelse

- Brug `/skill navn [opgave]` i Sandkasse. De fire medfølgende skills kopieres ved første start og monteres skrivebeskyttet på `/opt/skills` i både Linux og Docker.
- `/save-skill navn [fokus]` læser `scripts/*.py`, `tests/test_skill.py` og eventuelt `SKILL.md` fra den aktuelle sandkasse. Angiv fokus, hvis der ikke er en SKILL.md. En ren sandkasse kører pytest uden netværk. Gennemgå indhold og godkend eller afvis i Skills. Godkendelse gør indholdet tilgængeligt på tværs af chats.
- `/remember tekst` gemmer en søgbar lokal note. Administrér noter i Hukommelse. Fastgjorte noter indgår automatisk i alle chats med op til 200 tokens i alt. Sandkassens model kan søge i alle noter med `memory_search`.
- Smart fortolkning er som udgangspunkt slået fra. Brug `/spec opgave` til én opgave eller `/literal opgave` for at springe fortolkningen over. Auto-verifikation kan bede om højst to rettelser.
- `delegate_subtask` bruger samme model sekventielt. Delopgaven har højst fire læse- eller søgetrin, ingen rekursion og højst 600 tokens i resuméet.
