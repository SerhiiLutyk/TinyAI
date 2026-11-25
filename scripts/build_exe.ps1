# Builds dist\TidyAI.exe (single windowed executable).
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { $python = "python" }

& $python scripts\make_icon.py
if ($LASTEXITCODE -ne 0) { throw "Icon generation failed" }

& $python -m PyInstaller scripts\tidyai.spec --noconfirm --clean
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

$exe = Join-Path $root "dist\TidyAI.exe"
if (-not (Test-Path $exe)) { throw "TidyAI.exe was not produced" }
Write-Host ("Built {0} ({1:N1} MB)" -f $exe, ((Get-Item $exe).Length / 1MB))
