@echo off
REM Build a standalone Windows executable in dist\AudiobookshelfShokz.exe
setlocal

where pyinstaller >nul 2>&1
if errorlevel 1 (
    echo PyInstaller is not installed. Run:  pip install pyinstaller
    exit /b 1
)

pyinstaller --noconfirm --clean ^
    --name AudiobookshelfShokz ^
    --onefile ^
    --windowed ^
    --hidden-import requests ^
    main.py

if errorlevel 1 (
    echo Build failed.
    exit /b 1
)

echo.
echo Done: dist\AudiobookshelfShokz.exe
echo Put ffmpeg.exe next to it, or use Tools ^> Download ffmpeg in the app.
endlocal
