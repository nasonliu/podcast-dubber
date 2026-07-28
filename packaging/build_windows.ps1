# Build the Podcast Dubber Windows desktop app.
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File packaging\build_windows.ps1
$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

if (-not (Test-Path ".venv")) {
    python -m venv .venv
}
$Py = Join-Path $RepoRoot ".venv\Scripts\python.exe"

& $Py -m pip install --upgrade pip setuptools wheel
& $Py -m pip install -e ".[desktop,dev]" pyinstaller pillow
& $Py packaging\ensure_deps.py
& $Py -m pytest
& $Py packaging\make_icon.py
& $Py -m PyInstaller packaging\podcast-dubber.spec --noconfirm --clean

Write-Host ""
Write-Host "Build complete: $RepoRoot\dist\PodcastDubber\PodcastDubber.exe"
