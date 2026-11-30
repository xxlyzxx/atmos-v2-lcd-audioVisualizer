@echo off
setlocal

where pythonw >nul 2>&1
if %errorlevel%==0 (
    start "" pythonw "%~dp0tray_app.py"
    exit /b 0
)

where pyw >nul 2>&1
if %errorlevel%==0 (
    start "" pyw "%~dp0tray_app.py"
    exit /b 0
)

where python >nul 2>&1
if %errorlevel%==0 (
    for /f "usebackq delims=" %%P in (`python -c "import os,sys; e=sys.executable; w=os.path.join(os.path.dirname(e),'pythonw.exe'); print(w if os.path.exists(w) else e)" 2^>nul`) do (
        if exist "%%~P" (
            start "" "%%~P" "%~dp0tray_app.py"
            exit /b 0
        )
    )
)

if exist "%LOCALAPPDATA%\Programs\Python\Launcher\pyw.exe" (
    start "" "%LOCALAPPDATA%\Programs\Python\Launcher\pyw.exe" "%~dp0tray_app.py"
    exit /b 0
)

for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python*") do (
    if exist "%%~D\pythonw.exe" (
        start "" "%%~D\pythonw.exe" "%~dp0tray_app.py"
        exit /b 0
    )
)

echo Python (pythonw / pyw / python) was not found.
pause
exit /b 1
