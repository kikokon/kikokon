# PowerShell Launcher fuer Stufe 1 (Lokale PC-Entwicklungsinstanz)
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path

Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host " KIKokon (Lokale PC-Instanz)" -ForegroundColor Cyan
Write-Host "==========================================================" -ForegroundColor Cyan

# 1. Backend starten
Write-Host "`n[1/2] Initialisiere Backend..." -ForegroundColor Yellow
$BackendDir = Join-Path $Root "backend"
Set-Location $BackendDir

if (-not (Test-Path "venv")) {
    Write-Host "Erstelle virtuelles Python-Environment..."
    & python -m venv venv
}

Start-Process powershell -ArgumentList "-NoExit", "-Command", "cd '$BackendDir'; .\venv\Scripts\Activate.ps1; python manage.py migrate --noinput; python manage.py runserver 0.0.0.0:8000"

# 2. Frontend starten
Write-Host "[2/2] Starte Frontend Vite Dev Server..." -ForegroundColor Yellow
$FrontendDir = Join-Path $Root "frontend"
Start-Process powershell -ArgumentList "-NoExit", "-Command", "cd '$FrontendDir'; npm run dev"

Write-Host "`n==========================================================" -ForegroundColor Green
Write-Host " Beide Dienste gestartet!" -ForegroundColor Green
Write-Host " Frontend: http://localhost:3000" -ForegroundColor White
Write-Host " Backend API Docs: http://localhost:8000/api/v1/docs" -ForegroundColor White
Write-Host "==========================================================" -ForegroundColor Green
