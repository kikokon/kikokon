@echo off
TITLE KIKokon - Stufe 1: Lokale PC-Instanz
color 0B
echo ===================================================================
echo   KIKokon (Lokale PC-Entwicklungsinstanz)
echo ===================================================================
echo.

set "ROOT_DIR=%~dp0"
set "BACKEND_DIR=%ROOT_DIR%backend"
set "FRONTEND_DIR=%ROOT_DIR%frontend"
set "PYTHON_EXE=%BACKEND_DIR%\venv\Scripts\python.exe"

REM --- 1. Backend Pruefung & Start ---
echo [1/3] Pruefe Python-Umgebung...
if not exist "%PYTHON_EXE%" (
    echo [INFO] Virtuelle Umgebung wird angelegt...
    if exist "C:\Users\herbe\AppData\Local\Programs\Python\Python312\python.exe" (
        "C:\Users\herbe\AppData\Local\Programs\Python\Python312\python.exe" -m venv "%BACKEND_DIR%\venv"
    ) else (
        python -m venv "%BACKEND_DIR%\venv"
    )
    if not exist "%PYTHON_EXE%" (
        echo [FEHLER] Python 3.12 konnte nicht gefunden werden!
        pause
        exit /b 1
    )
)

echo [2/3] Fuehre Datenbank-Migrationen aus...
cd /d "%BACKEND_DIR%"
"%PYTHON_EXE%" manage.py migrate --noinput
if %ERRORLEVEL% NEQ 0 (
    echo [FEHLER] Django-Migrationen fehlgeschlagen!
    pause
    exit /b 1
)

echo [3/3] Starte Server...
REM Starte Backend in eigenem Fenster
start "KIKokon Backend API [Port 8000]" cmd /k "cd /d ""%BACKEND_DIR%"" && venv\Scripts\python.exe manage.py runserver 0.0.0.0:8000"

REM Starte Frontend Vite Dev Server in eigenem Fenster
start "KIKokon Frontend UI [Port 3000]" cmd /k "cd /d ""%FRONTEND_DIR%"" && npm run dev"

echo.
echo ===================================================================
echo   Beide Server erfolgreich gestartet!
echo   - Web-Oberflaeche: http://localhost:3000
echo   - Backend OpenAPI: http://localhost:8000/api/v1/docs
echo ===================================================================
echo.
echo Oeffne Browser in 3 Sekunden...
timeout /t 3 /nobreak >nul
start http://localhost:3000
