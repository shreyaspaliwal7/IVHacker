<#
.SYNOPSIS
    One-click Windows launcher for IVHacker (FastAPI backend + Tauri desktop overlay / web dashboard).
.PARAMETER WebOnly
    Skip Tauri desktop launch and run the Vite web dashboard instead.
#>
param(
    [switch]$WebOnly
)

$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$BackendDir = Join-Path $RootDir "backend"
$FrontendDir = Join-Path $RootDir "frontend"
$VenvPython = Join-Path $BackendDir ".venv\Scripts\python.exe"
$VenvActivate = Join-Path $BackendDir ".venv\Scripts\Activate.ps1"

Write-Host "=== IVHacker Launcher ===" -ForegroundColor Cyan

# 1. Ensure Python virtual environment exists
if (-not (Test-Path $VenvPython)) {
    Write-Host "[1/4] Creating Python virtual environment in /backend/.venv..." -ForegroundColor Yellow
    Push-Location $BackendDir
    python -m venv .venv
    & $VenvPython -m pip install --upgrade pip
    & $VenvPython -m pip install -r requirements.txt
    Pop-Location
} else {
    Write-Host "[1/4] Activating /backend/.venv..." -ForegroundColor Green
    . $VenvActivate
}

# 2. Ensure frontend dependencies are installed
if (-not (Test-Path (Join-Path $FrontendDir "node_modules"))) {
    Write-Host "[2/4] Installing frontend npm dependencies..." -ForegroundColor Yellow
    Push-Location $FrontendDir
    npm install
    Pop-Location
} else {
    Write-Host "[2/4] Frontend dependencies ready." -ForegroundColor Green
}

# 3. Start FastAPI backend on port 8000
Write-Host "[3/4] Starting FastAPI backend on http://127.0.0.1:8000 ..." -ForegroundColor Cyan
$BackendProc = Start-Process `
    -FilePath $VenvPython `
    -ArgumentList "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", "8000", "--reload" `
    -WorkingDirectory $BackendDir `
    -PassThru `
    -NoNewWindow

try {
    $Ready = $false
    for ($i = 0; $i -lt 30; $i++) {
        try {
            $Health = Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/health" -TimeoutSec 2
            if ($Health.status -eq "ok") {
                $Ready = $true
                break
            }
        } catch {
            Start-Sleep -Milliseconds 500
        }
    }

    if (-not $Ready) {
        Write-Warning "FastAPI did not respond on /api/health within 15s; continuing launch anyway."
    } else {
        Write-Host "FastAPI online at http://127.0.0.1:8000" -ForegroundColor Green
    }

    # 4. Launch Tauri desktop app (or Vite web dashboard if -WebOnly / Rust missing)
    $HasCargo = [bool](Get-Command cargo -ErrorAction SilentlyContinue)
    Push-Location $FrontendDir
    if (-not $WebOnly -and $HasCargo) {
        Write-Host "[4/4] Launching Tauri v2 stealth desktop overlay..." -ForegroundColor Cyan
        npm run tauri dev
    } else {
        if (-not $WebOnly -and -not $HasCargo) {
            Write-Warning "Rust/Cargo not found on PATH. Falling back to browser dashboard (http://localhost:5173). Install Rust via https://rustup.rs/ for 'npm run tauri dev'."
        } else {
            Write-Host "[4/4] Launching browser dashboard at http://localhost:5173 ..." -ForegroundColor Cyan
        }
        npm run dev
    }
    Pop-Location
} finally {
    if ($BackendProc -and -not $BackendProc.HasExited) {
        Write-Host "Stopping FastAPI backend (PID $($BackendProc.Id))..." -ForegroundColor Yellow
        Stop-Process -Id $BackendProc.Id -Force -ErrorAction SilentlyContinue
    }
}
