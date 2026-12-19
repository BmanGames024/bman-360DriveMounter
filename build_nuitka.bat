@echo off
setlocal
cd /d "%~dp0"

echo Checking files...
for %%F in (app.py fatx.py mount_worker.py updater.py logo.ico logo.png winfsp.msi changelog.json find_tcltk.py) do (
    if not exist "%%F" (
        echo.
        echo MISSING: %%F - it must be in the same folder as build_nuitka.bat
        pause
        exit /b 1
    )
)

echo Installing / updating build requirements...
python -m pip install --upgrade nuitka ordered-set zstandard mfusepy
if errorlevel 1 (
    echo.
    echo pip install failed - see the messages above.
    pause
    exit /b 1
)

echo.
echo Finding Tcl/Tk folders...
set "TCL_DIR="
set "TK_DIR="
for /f "usebackq tokens=1,* delims==" %%A in (`python find_tcltk.py`) do (
    if "%%A"=="TCL" set "TCL_DIR=%%B"
    if "%%A"=="TK" set "TK_DIR=%%B"
)

if not defined TCL_DIR goto :no_tk
if not defined TK_DIR goto :no_tk
echo   Tcl: %TCL_DIR%
echo   Tk : %TK_DIR%

echo.
echo Building 360DriveMounter.exe with Nuitka (first build can take several minutes)...
python -m nuitka ^
    --onefile ^
    --assume-yes-for-downloads ^
    --windows-console-mode=disable ^
    --windows-uac-admin ^
    --windows-icon-from-ico=logo.ico ^
    --enable-plugin=tk-inter ^
    --tcl-library-dir="%TCL_DIR%" ^
    --tk-library-dir="%TK_DIR%" ^
    --include-module=mount_worker --include-module=fatx --include-module=updater ^
    --include-module=mfusepy --nofollow-import-to=fuse ^
    --include-data-files=logo.ico=logo.ico ^
    --include-data-files=logo.png=logo.png ^
    --include-data-files=winfsp.msi=winfsp.msi ^
    --include-data-files=changelog.json=changelog.json ^
    --output-dir=dist ^
    --output-filename=360DriveMounter.exe ^
    --remove-output ^
    app.py

if errorlevel 1 (
    echo.
    echo BUILD FAILED - see the messages above.
    pause
    exit /b 1
)

echo.
echo Done: dist\360DriveMounter.exe
pause
exit /b 0

:no_tk
echo.
echo Could not find Tcl/Tk. Your Python seems to be missing tkinter.
echo Test it with:   python -c "import tkinter; tkinter._test()"
echo If that fails, re-run the Python installer, choose Modify, and tick "tcl/tk and IDLE".
pause
exit /b 1
