# Builds dist\TidyAI.exe (one portable file).
# With -Fast builds dist\TidyAI-fast\ instead: a folder that starts much sooner.
param([switch]$Fast)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { $python = "python" }

& $python scripts\make_icon.py
if ($LASTEXITCODE -ne 0) { throw "Icon generation failed" }

$env:TIDYAI_ONEDIR = if ($Fast) { "1" } else { "0" }
& $python -m PyInstaller scripts\tidyai.spec --noconfirm --clean
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }
Remove-Item Env:TIDYAI_ONEDIR

$exe = Join-Path $root $(if ($Fast) { "dist\TidyAI-fast\TidyAI.exe" } else { "dist\TidyAI.exe" })
if (-not (Test-Path $exe)) { throw "TidyAI.exe was not produced" }
Write-Host ("Built {0} ({1:N1} MB)" -f $exe, ((Get-Item $exe).Length / 1MB))
