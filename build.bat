@echo off
cd /d "%~dp0"
echo === SadForge Build ===

echo Installing dependencies...
python -m pip install -r requirements.txt pyinstaller
if errorlevel 1 goto failed

echo Building SadForge.exe...
python -m PyInstaller --noconfirm SadForge.spec
if errorlevel 1 goto failed

echo.
echo Build successful! Executable is at dist\SadForge.exe
pause
exit /b 0

:failed
echo.
echo Build failed. Check the output above.
pause
exit /b 1
