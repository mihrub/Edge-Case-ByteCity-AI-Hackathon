# Night Watch runner (Windows PowerShell).
#
#   .\run.ps1                 install deps if needed, then start the server on port 8000
#   .\run.ps1 serve -Port 9000
#   .\run.ps1 serve -NoLLM    start without Gemini (offline rule parser only)
#   .\run.ps1 test            run the offline test suite
#   .\run.ps1 replay          replay Night 0 against a running server
#   .\run.ps1 setup           install dependencies and create .env
#
# If scripts are blocked: powershell -ExecutionPolicy Bypass -File .\run.ps1
param(
    [ValidateSet("serve", "test", "replay", "setup")]
    [string]$Command = "serve",
    [int]$Port = 8000,
    [switch]$NoLLM
)

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

$python = Get-Command python -ErrorAction SilentlyContinue
if ($null -eq $python) { $python = Get-Command py -ErrorAction SilentlyContinue }
if ($null -eq $python) { Write-Error "Python 3.12+ not found on PATH."; exit 1 }

# Everything runs inside the project's virtual environment (.venv), created on first use.
$venvPy = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPy)) {
    Write-Host "Creating virtual environment in .venv ..."
    & $python.Source -m venv .venv
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    & $venvPy -m pip install --upgrade pip
}
$py = $venvPy

function Install-Deps {
    & $py -c "import fastapi, uvicorn, httpx, dotenv, pytest, pytest_asyncio" 2>$null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Installing dependencies..."
        & $py -m pip install -r requirements.txt
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }
}

function New-EnvFile {
    if (-not (Test-Path ".env")) {
        Copy-Item ".env.example" ".env"
        Write-Host "Created .env from .env.example. Put your key in LLM_API_KEY (optional: the offline parser works without it)."
    }
}

switch ($Command) {
    "setup" {
        Install-Deps
        New-EnvFile
        Write-Host "Setup done."
    }
    "test" {
        Install-Deps
        & $py -m pytest -q
        exit $LASTEXITCODE
    }
    "replay" {
        Install-Deps
        & $py scripts/replay_night0.py --base-url "http://127.0.0.1:$Port"
        exit $LASTEXITCODE
    }
    "serve" {
        Install-Deps
        New-EnvFile
        if ($NoLLM) {
            $env:LLM_API_KEY = ""
            Write-Host "LLM disabled: rules compile with the offline parser only."
        }
        Write-Host "Night Watch on http://127.0.0.1:$Port  (health: /health, Ctrl+C to stop)"
        & $py -m uvicorn app.main:app --host 127.0.0.1 --port $Port --workers 1
    }
}
