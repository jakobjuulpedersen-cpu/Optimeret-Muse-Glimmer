param([Parameter(ValueFromRemainingArguments = $true)][string[]]$ArgsRest)
$ErrorActionPreference = "Stop"
$InstallRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$VenvPy = Join-Path $InstallRoot "app\.venv\Scripts\python.exe"
$CliPy  = Join-Path $InstallRoot "app\cli.py"
if (-not (Test-Path $VenvPy)) {
    throw "Mangler Python-venv i $VenvPy. Koer install.ps1 igen."
}
& $VenvPy $CliPy @ArgsRest
exit $LASTEXITCODE
