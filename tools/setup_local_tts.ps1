# Set up the local voice-clone environment (IndexTTS2) — optional, separate from the app venv.
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File tools\setup_local_tts.ps1
$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

if (-not (Test-Path "vendor\index-tts")) {
    git clone --depth 1 https://github.com/index-tts/index-tts.git vendor\index-tts
}

if (-not (Test-Path ".venv-tts")) {
    uv venv .venv-tts --python 3.11
}
$Py = Join-Path $Root ".venv-tts\Scripts\python.exe"

uv pip install --python $Py -e vendor\index-tts
uv pip install --python $Py modelscope

& $Py -c "from modelscope import snapshot_download; snapshot_download('IndexTeam/IndexTTS-2', local_dir='models/IndexTTS-2')"

Write-Host ""
Write-Host "Local clone environment ready."
Write-Host "Start the inference server with: .venv-tts\Scripts\python tools\local_tts_server.py"
