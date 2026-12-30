<#
.SYNOPSIS
  Idempotent 1-kommando-installer til Muse Glimmer 1.5 paa Windows 10/11 (64-bit).
  Alt hentes udelukkende fra officielle kilder (winget/Docker, Astral uv, PyPI,
  ggml-org/llama.cpp GitHub Releases og HuggingFace).
#>
[CmdletBinding()]
param(
    [ValidateSet("iq2_xs", "iq3_xxs")]
    [string]$Model = "iq2_xs",
    [string]$CustomLlamaUrl = "",
    [switch]$SkipDocker,
    [switch]$IsCustomSoa
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$ScriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$InstallDir = $ScriptRoot
$AppDir     = Join-Path $InstallDir "app"
$DataDir    = Join-Path $AppDir "data"
$ModelsDir  = Join-Path $InstallDir "models"
$LlamaDir   = Join-Path $InstallDir "llama"
$DockerDir  = Join-Path $InstallDir "docker"
$ToolsDir   = Join-Path $InstallDir "tools"
$BinDir     = Join-Path $env:LOCALAPPDATA "Muse_Glimmer\bin"

function Write-Step([string]$Msg) {
    Write-Host ""
    Write-Host "==> $Msg" -ForegroundColor Cyan
}

function Write-Ok([string]$Msg) {
    Write-Host "    [OK] $Msg" -ForegroundColor Green
}

function Write-Warn([string]$Msg) {
    Write-Host "    [!] $Msg" -ForegroundColor Yellow
}

function Download-Resumable([string]$Url, [string]$OutPath) {
    $parent = Split-Path -Parent $OutPath
    if (-not (Test-Path $parent)) { New-Item -ItemType Directory -Force -Path $parent | Out-Null }
    $curl = Get-Command "curl.exe" -ErrorAction SilentlyContinue
    if ($curl) {
        & $curl.Source -L -C - --retry 5 --retry-delay 3 --fail --progress-bar -o $OutPath $Url
        if ($LASTEXITCODE -ne 0) {
            throw "Download fejlede fra $Url (curl exit $LASTEXITCODE)"
        }
    } else {
        Write-Host "    Downloader via Invoke-WebRequest: $Url"
        Invoke-WebRequest -Uri $Url -OutFile $OutPath -UseBasicParsing
    }
}

# ==============================================================================
# Trin 1: Hardware-, OS- og diskplads-tjek
# ==============================================================================
Write-Step "Trin 1/7: Tjekker OS, RAM, GPU og ledig diskplads"
if (-not [Environment]::Is64BitOperatingSystem) {
    throw "Muse Glimmer kraever 64-bit Windows 10 eller 11."
}
$os = Get-CimInstance Win32_OperatingSystem
$totalRamGb = [math]::Round(($os.TotalVisibleMemorySize / 1MB), 1)
$freeRamGb  = [math]::Round(($os.FreePhysicalMemory / 1MB), 1)

$driveLetter = (Split-Path -Qualifier $InstallDir).TrimEnd(":")
$driveInfo = Get-PSDrive -Name $driveLetter -ErrorAction SilentlyContinue
$freeDiskGb = if ($driveInfo) { [math]::Round($driveInfo.Free / 1GB, 1) } else { 0 }

$gpus = @(Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name)
$gpuSummary = ($gpus -join "; ")
$hasNvidia = ($gpuSummary -match "NVIDIA")
$hasAmd780m = ($gpuSummary -match "780M|Radeon")
$backend = if ($hasNvidia) { "cuda" } else { "vulkan" }

Write-Host "    OS         : $($os.Caption) ($($os.Version))"
Write-Host "    System RAM : $totalRamGb GB total ($freeRamGb GB fri)"
Write-Host "    GPU        : $gpuSummary -> valgt backend: $backend"
Write-Host "    Disk ledig : $freeDiskGb GB paa drev ${driveLetter}:"

if ($freeDiskGb -lt 25) {
    throw "For lidt ledig diskplads ($freeDiskGb GB). Mindst 25 GB kraever under download og requant (ca. 10,5 GB efter oprydning)."
}
if ($Model -eq "iq3_xxs" -and $totalRamGb -lt 22) {
    Write-Warn "IQ3_XXS anbefales til >= 24 GB RAM. Du har $totalRamGb GB RAM (overvej standard -Model iq2_xs)."
}
Write-Ok "Hardware- og pladstjek bestaaet"

# ==============================================================================
# Trin 2: Officiel Docker Desktop + .wslconfig RAM-beskyttelse + sandkasse-image
# ==============================================================================
Write-Step "Trin 2/7: Opsaetter Docker-sandkasse (airlock)"
if ($SkipDocker) {
    Write-Warn "Springer Docker over pga. -SkipDocker (Sandkasse-mode fejler lukket uden Docker)."
} else {
    $wslCfgPath = Join-Path $env:USERPROFILE ".wslconfig"
    $wslMem = if ($totalRamGb -le 20) { "1024MB" } else { "2048MB" }
    $desiredWsl = "[wsl2]`r`nmemory=$wslMem`r`nprocessors=2`r`nswap=0`r`n"
    $needWslWrite = $true
    if (Test-Path $wslCfgPath) {
        $existingWsl = Get-Content $wslCfgPath -Raw -ErrorAction SilentlyContinue
        if ($existingWsl -match "memory=$wslMem") {
            $needWslWrite = $false
            Write-Ok ".wslconfig allerede sat til memory=$wslMem"
        } else {
            $stamp = Get-Date -Format "yyyyMMdd_HHmmss"
            Copy-Item $wslCfgPath "$wslCfgPath.bak.$stamp" -Force
            Write-Host "    Backup gemt: $wslCfgPath.bak.$stamp"
        }
    }
    if ($needWslWrite) {
        Set-Content -Path $wslCfgPath -Value $desiredWsl -Encoding ASCII
        Write-Ok ".wslconfig oprettet (memory=$wslMem, processors=2, swap=0) saa Docker ikke stjaeler RAM fra 30B-modellen"
    }

    $dockerCmd = Get-Command "docker" -ErrorAction SilentlyContinue
    if (-not $dockerCmd) {
        $winget = Get-Command "winget" -ErrorAction SilentlyContinue
        if (-not $winget) {
            throw "Docker mangler og winget blev ikke fundet. Installer officiel Docker Desktop fra https://www.docker.com/products/docker-desktop/ og koer derefter install.ps1 igen."
        }
        Write-Host "    Installerer officiel Docker Desktop via winget..."
        Write-Warn "Windows kan bede om UAC/Administrator-godkendelse og evt. genstart efter installation."
        & $winget.Source install -e --id Docker.DockerDesktop --accept-source-agreements --accept-package-agreements
        if ($LASTEXITCODE -ne 0) {
            Write-Warn "winget returnerede exit $LASTEXITCODE. Genstart evt. PC'en, start Docker Desktop og koer install.ps1 igen."
        }
        # Refresh PATH for current session if Docker Desktop installed without reboot
        $defDockerBin = Join-Path $env:ProgramFiles "Docker\Docker\resources\bin"
        if (Test-Path $defDockerBin) {
            $env:Path = "$defDockerBin;$env:Path"
        }
        $dockerCmd = Get-Command "docker" -ErrorAction SilentlyContinue
        if (-not $dockerCmd) {
            Write-Warn "Docker Desktop er installeret, men kraever sandsynligvis en genstart af Windows."
            Write-Host "    -> Genstart PC'en, start Docker Desktop én gang, og koer derefter install.ps1 igen (alle faerdige trin springes over)."
            exit 0
        }
    }

    # Check if Docker daemon is running; try launching Docker Desktop if stopped
    $daemonOk = $false
    try {
        $null = & docker info --format "{{.ServerVersion}}" 2>$null
        if ($LASTEXITCODE -eq 0) { $daemonOk = $true }
    } catch {}
    if (-not $daemonOk) {
        $ddExe = Join-Path $env:ProgramFiles "Docker\Docker\Docker Desktop.exe"
        if (Test-Path $ddExe) {
            Write-Host "    Starter Docker Desktop og venter op til 90 sek..."
            Start-Process -FilePath $ddExe | Out-Null
            for ($i = 0; $i -lt 30; $i++) {
                Start-Sleep -Seconds 3
                try {
                    $null = & docker info --format "{{.ServerVersion}}" 2>$null
                    if ($LASTEXITCODE -eq 0) { $daemonOk = $true; break }
                } catch {}
            }
        }
    }

    if (-not $daemonOk) {
        Write-Warn "Docker Desktop koerer ikke endnu. Start Docker Desktop (eller genstart Windows efter foerste WSL2-install) og koer install.ps1 igen."
        exit 0
    }

    $imgExists = $false
    try {
        $null = & docker image inspect muse-glimmer-sandbox:latest 2>$null
        if ($LASTEXITCODE -eq 0) { $imgExists = $true }
    } catch {}
    if ($imgExists) {
        Write-Ok "Docker-image 'muse-glimmer-sandbox:latest' er allerede bygget"
    } else {
        Write-Host "    Bygger isoleret sandkasse-image (python:3.12-slim + g++ + 13 videnskabelige pakker)..."
        $dfPath = Join-Path $DockerDir "Dockerfile.sandbox"
        & docker build -t muse-glimmer-sandbox:latest -f $dfPath $DockerDir
        if ($LASTEXITCODE -ne 0) {
            throw "Docker build fejlede (exit $LASTEXITCODE)."
        }
        Write-Ok "Docker-image 'muse-glimmer-sandbox:latest' klar"
    }
}

# ==============================================================================
# Trin 3: Officiel uv + lokal Python 3.12 venv (psutil + numpy)
# ==============================================================================
Write-Step "Trin 3/7: Opsaetter Python 3.12 & uv (bruger-lokalt)"
$uvCmd = Get-Command "uv" -ErrorAction SilentlyContinue
if (-not $uvCmd) {
    $localUv = Join-Path $env:USERPROFILE ".local\bin\uv.exe"
    if (-not (Test-Path $localUv)) {
        Write-Host "    Installerer officiel Astral uv..."
        Invoke-RestMethod "https://astral.sh/uv/install.ps1" | Invoke-Expression
    }
    $env:Path = "$(Join-Path $env:USERPROFILE '.local\bin');$env:Path"
    $uvCmd = Get-Command "uv" -ErrorAction SilentlyContinue
    if (-not $uvCmd) { throw "Kunne ikke finde uv efter installation." }
}
Write-Ok "uv fundet: $($uvCmd.Source)"

$venvDir = Join-Path $AppDir ".venv"
$venvPy  = Join-Path $venvDir "Scripts\python.exe"
if (-not (Test-Path $venvPy)) {
    & $uvCmd.Source venv --python 3.12 $venvDir
    if ($LASTEXITCODE -ne 0) { throw "uv venv fejlede." }
}
$reqFile = Join-Path $AppDir "requirements.txt"
& $uvCmd.Source pip install --python $venvPy -r $reqFile
if ($LASTEXITCODE -ne 0) { throw "Installation af Python-afhaengigheder fejlede." }
Write-Ok "Python 3.12 venv klar ($venvPy)"

# ==============================================================================
# Trin 4: Officiel llama-server.exe (dynamisk GitHub Releases lookup >= b13806)
#         eller valgfri -CustomLlamaUrl (patchet RDNA3 Tile-16 SoA)
# ==============================================================================
Write-Step "Trin 4/7: Henter llama-server.exe ($backend)"
New-Item -ItemType Directory -Force -Path $LlamaDir | Out-Null
$serverExe = Join-Path $LlamaDir "llama-server.exe"
$useCustomSoa = $false

if (Test-Path $serverExe) {
    Write-Ok "llama-server.exe findes allerede i $LlamaDir"
    $useCustomSoa = [bool]$IsCustomSoa -or ($CustomLlamaUrl -ne "")
} else {
    $zipTmp = Join-Path $LlamaDir "llama_download.zip"
    if ($CustomLlamaUrl -ne "") {
        Write-Host "    Henter brugerdefineret llama-server fra: $CustomLlamaUrl"
        Download-Resumable $CustomLlamaUrl $zipTmp
        Expand-Archive -Path $zipTmp -DestinationPath $LlamaDir -Force
        Remove-Item $zipTmp -Force -ErrorAction SilentlyContinue
        $useCustomSoa = $true
    } else {
        Write-Host "    Slaar nyeste kompatible (>= b13806) officielle ggml-org/llama.cpp release op..."
        $headers = @{ "User-Agent" = "Muse-Glimmer-Installer/1.0" }
        $releases = Invoke-RestMethod -Uri "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=40" -Headers $headers
        $pickedRel = $null
        $pickedAsset = $null
        $cudartAsset = $null
        foreach ($rel in $releases) {
            if ($rel.tag_name -match '^b(\d+)$') {
                $buildNum = [int]$Matches[1]
                if ($buildNum -lt 13806) { continue }
                if ($backend -eq "cuda") {
                    $a = $rel.assets | Where-Object { $_.name -match 'bin-win-cuda-12\..*-x64\.zip$' } | Select-Object -First 1
                    if ($a) {
                        $pickedRel = $rel
                        $pickedAsset = $a
                        $cudartAsset = $rel.assets | Where-Object { $_.name -match '^cudart-llama-bin-win-cuda-12\..*-x64\.zip$' } | Select-Object -First 1
                        break
                    }
                } else {
                    $a = $rel.assets | Where-Object { $_.name -match 'bin-win-vulkan-x64\.zip$' } | Select-Object -First 1
                    if ($a) {
                        $pickedRel = $rel
                        $pickedAsset = $a
                        break
                    }
                }
            }
        }
        if (-not $pickedAsset) {
            throw "Fandt ingen officiel Windows $backend release (>= b13806) fra ggml-org/llama.cpp. Angiv evt. -CustomLlamaUrl."
        }
        Write-Host "    Valgte release $($pickedRel.tag_name): $($pickedAsset.name)"
        Download-Resumable $pickedAsset.browser_download_url $zipTmp
        Expand-Archive -Path $zipTmp -DestinationPath $LlamaDir -Force
        Remove-Item $zipTmp -Force -ErrorAction SilentlyContinue
        if ($cudartAsset) {
            $rtZip = Join-Path $LlamaDir "cudart.zip"
            Write-Host "    Henter CUDA runtime: $($cudartAsset.name)"
            Download-Resumable $cudartAsset.browser_download_url $rtZip
            Expand-Archive -Path $rtZip -DestinationPath $LlamaDir -Force
            Remove-Item $rtZip -Force -ErrorAction SilentlyContinue
        }
    }
    # Flatten if zip contained a nested directory
    if (-not (Test-Path $serverExe)) {
        $found = Get-ChildItem -Path $LlamaDir -Filter "llama-server.exe" -Recurse | Select-Object -First 1
        if ($found) {
            Copy-Item -Path (Join-Path $found.DirectoryName "*") -Destination $LlamaDir -Recurse -Force
        }
    }
    if (-not (Test-Path $serverExe)) {
        throw "llama-server.exe blev ikke fundet efter udpakning i $LlamaDir"
    }
    Write-Ok "llama-server.exe klar ($backend, SoA=$useCustomSoa)"
}

# ==============================================================================
# Trin 5: Officielle HuggingFace-modeller + kirurgisk Q4_K embedding-requant
# ==============================================================================
Write-Step "Trin 5/7: Henter officielle modeller fra HuggingFace & koerer kirurgisk requant"
New-Item -ItemType Directory -Force -Path $ModelsDir | Out-Null

$targetRawName = if ($Model -eq "iq3_xxs") { "Muse-Glimmer-1.5-30B-GSQ-RCO-IQ3_XXS.gguf" } else { "Muse-Glimmer-1.5-30B-GSQ-RCO-IQ2_XS.gguf" }
$targetOutName = if ($Model -eq "iq3_xxs") { "Muse-Glimmer-1.5-30B-GSQ-RCO-IQ3_XXS-embdQ4_K.gguf" } else { "Muse-Glimmer-1.5-30B-GSQ-RCO-IQ2_XS-embdQ4_K.gguf" }
$targetUrl     = "https://huggingface.co/ISTA-DASLab/Muse-Glimmer-1.5-30B-GSQ-RCO-GGUF/resolve/main/$targetRawName"
$targetRawPath = Join-Path $ModelsDir $targetRawName
$targetOutPath = Join-Path $ModelsDir $targetOutName

if (Test-Path $targetOutPath) {
    Write-Ok "Re-kvantiseret target-model findes allerede: $targetOutName"
} else {
    Write-Host "    Henter $targetRawName (genoptagelig download)..."
    Download-Resumable $targetUrl $targetRawPath
    Write-Host "    Koerer SHA-256-verificeret kirurgisk embedding-requant (BF16 -> Q4_K)..."
    $requantPy = Join-Path $ToolsDir "requant_embd.py"
    $ggmlDll   = Join-Path $LlamaDir "ggml-base.dll"
    $repPath   = Join-Path $DataDir "requant_report.json"
    New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
    & $venvPy $requantPy --src $targetRawPath --dst $targetOutPath --libggml $ggmlDll --report $repPath
    if ($LASTEXITCODE -ne 0) {
        throw "requant_embd.py fejlede (exit $LASTEXITCODE). Midlertidig fil beholdt: $targetRawPath"
    }
    Remove-Item $targetRawPath -Force -ErrorAction SilentlyContinue
    Write-Ok "Target-model klar & midlertidig raa fil slettet: $targetOutName"
}

$draftRawName = "Muse-Glimmer-1.5-30B-DFlash-Q2_K_smart.gguf"
$draftMidName = "Muse-Glimmer-1.5-30B-DFlash-Q2_K_smart-b13806.gguf"
$draftOutName = "Muse-Glimmer-1.5-30B-DFlash-Q2_K_smart-convQ8_0.gguf"
$draftUrl     = "https://huggingface.co/spiritbuun/Muse-Glimmer-1.5-30B-DFlash-GGUF/resolve/main/$draftRawName"
$draftRawPath = Join-Path $ModelsDir $draftRawName
$draftMidPath = Join-Path $ModelsDir $draftMidName
$draftOutPath = Join-Path $ModelsDir $draftOutName

if (Test-Path $draftOutPath) {
    Write-Ok "DFlash-2 draft-model findes allerede: $draftOutName"
} else {
    if (-not (Test-Path $draftMidPath)) {
        Write-Host "    Henter DFlash-2 drafter ($draftRawName)..."
        Download-Resumable $draftUrl $draftRawPath
        $needsRename = & $venvPy -c "import sys; b=open(sys.argv[1],'rb').read(2*1024*1024); print('1' if b'selector.hidden_proj.weight' in b else '0')" $draftRawPath
        if ($needsRename.Trim() -eq "1") {
            Write-Host "    Omdoeber DFlash-2 tensor-navne tabsfrit til b13806 (SHA-256-verificeret)..."
            & $venvPy (Join-Path $ToolsDir "rename_dflash2_tensors.py") $draftRawPath $draftMidPath
            if ($LASTEXITCODE -ne 0) { throw "rename_dflash2_tensors.py fejlede." }
            Remove-Item $draftRawPath -Force -ErrorAction SilentlyContinue
        } else {
            Move-Item -Path $draftRawPath -Destination $draftMidPath -Force
        }
    }
    Write-Host "    Re-kvantiserer DFlash-2 conv_proj + selector_hidden (F16 -> Q8_0, -101 MiB GTT, SHA-256-verificeret)..."
    $ggmlDll = Join-Path $LlamaDir "ggml-base.dll"
    $convRep = Join-Path $DataDir "requant_convQ8_0_report.json"
    New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
    & $venvPy (Join-Path $ToolsDir "requant_dflash_conv_q8.py") --src $draftMidPath --dst $draftOutPath --libggml $ggmlDll --report $convRep
    if ($LASTEXITCODE -ne 0) {
        Write-Warn "requant_dflash_conv_q8.py fejlede (exit $LASTEXITCODE) — falder tilbage til $draftMidName"
        $draftOutPath = $draftMidPath
    } else {
        Remove-Item $draftMidPath -Force -ErrorAction SilentlyContinue
    }
    Write-Ok "DFlash-2 drafter klar: $(Split-Path $draftOutPath -Leaf)"
}

# ==============================================================================
# Trin 6: Windows WDDM GPU-hukommelsestjek & sikker default-profil
# ==============================================================================
Write-Step "Trin 6/7: Tjekker rapporteret GPU-hukommelse & vaelger sikker startprofil"
$devOut = ""
try {
    $devOut = (& $serverExe --list-devices 2>&1 | Out-String)
} catch {}
Write-Host ($devOut.Trim())

$maxGpuMiB = 0
if ($devOut -match '(\d+)\s*MiB,\s*(\d+)\s*MiB free') {
    $maxGpuMiB = [int]$Matches[1]
}
$defaultProfile = "code"
$defaultCtx = if ($totalRamGb -le 20) { 8192 } else { 16384 }

if ($totalRamGb -le 20 -and $maxGpuMiB -gt 0 -and $maxGpuMiB -lt 10600) {
    $defaultProfile = "base"
    Write-Warn "Windows WDDM rapporterer kun $maxGpuMiB MiB GPU-hukommelse (under ~10 600 MiB kraevet til code + DFlash-2 convQ8_0)."
    Write-Warn "Saetter sikker startprofil til 'base' (~9,0 GiB). Se README_INSTALL.md for guide til AMD Adrenalin VGM / BIOS UMA."
} else {
    Write-Ok "Valgt startprofil: $defaultProfile, ctx=$defaultCtx"
}

New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
$runtimeObj = [ordered]@{
    server_bin          = $serverExe
    backend             = $backend
    is_custom_rdna3_soa = [bool]$useCustomSoa
    default_profile     = $defaultProfile
    default_ctx         = $defaultCtx
    ngl                 = 99
    target_model        = $targetOutPath
    draft_model         = $draftOutPath
    custom_llama_url    = $CustomLlamaUrl
}
$runtimeObj | ConvertTo-Json -Depth 4 | Set-Content -Path (Join-Path $DataDir "runtime.json") -Encoding UTF8

$cfgPath = Join-Path $DataDir "config.json"
if (-not (Test-Path $cfgPath)) {
    [ordered]@{
        profile     = $defaultProfile
        ctx         = $defaultCtx
        sandbox_ttl = "7d"
    } | ConvertTo-Json -Depth 3 | Set-Content -Path $cfgPath -Encoding UTF8
}

# ==============================================================================
# Trin 7: Opret CLI-wrappers i %LOCALAPPDATA%\Muse_Glimmer\bin & opdater User PATH
# ==============================================================================
Write-Step "Trin 7/7: Installerer Muse_Glimmer CLI i User PATH"
New-Item -ItemType Directory -Force -Path $BinDir | Out-Null

$cmdContent = "@echo off`r`n`"$venvPy`" `"$(Join-Path $AppDir 'cli.py')`" %*`r`nexit /b %ERRORLEVEL%`r`n"
Set-Content -Path (Join-Path $BinDir "Muse_Glimmer.cmd") -Value $cmdContent -Encoding ASCII
Set-Content -Path (Join-Path $BinDir "muse-glimmer.cmd") -Value "@echo off`r`n`"%~dp0Muse_Glimmer.cmd`" %*`r`nexit /b %ERRORLEVEL%`r`n" -Encoding ASCII

$ps1Content = @"
param([Parameter(ValueFromRemainingArguments = `$true)][string[]]`$ArgsRest)
`$ErrorActionPreference = "Stop"
& "$venvPy" "$(Join-Path $AppDir 'cli.py')" @ArgsRest
exit `$LASTEXITCODE
"@
Set-Content -Path (Join-Path $BinDir "Muse_Glimmer.ps1") -Value $ps1Content -Encoding UTF8

$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
if (-not $userPath) { $userPath = "" }
if ($userPath.Split(";") -notcontains $BinDir) {
    $newPath = if ($userPath -eq "") { $BinDir } else { "$userPath;$BinDir" }
    [Environment]::SetEnvironmentVariable("Path", $newPath, "User")
    Write-Ok "Tilfoejede $BinDir til brugerens PATH"
} else {
    Write-Ok "$BinDir er allerede i brugerens PATH"
}

Write-Host ""
Write-Host "Installation faerdig! Aabn et nyt PowerShell-vindue og koer: Muse_Glimmer start" -ForegroundColor Green
Write-Host "(Tip: koer 'Muse_Glimmer doctor' for at se GPU-, Docker- og RAM-status.)" -ForegroundColor Gray
