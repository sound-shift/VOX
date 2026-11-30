@echo off
REM Build VOX: PyInstaller folder (dist\VOX) + Inno Setup installer (dist\VOX-Setup-x.y.z.exe).
REM Needs: Python 3.10+, ffmpeg.exe (PATH, FFMPEG_EXE or third_party\ffmpeg), Inno Setup 6 or 7 for the installer.
setlocal
cd /d "%~dp0\.."

set "BUILD_VENV=%LOCALAPPDATA%\VoiceOverXeaven\.buildvenv"
set "BPY=%BUILD_VENV%\Scripts\python.exe"

if not exist "%BPY%" (
    echo Creating build environment in %BUILD_VENV% ...
    py -3 -m venv "%BUILD_VENV%" || python -m venv "%BUILD_VENV%" || goto :failed
)
"%BPY%" -m pip install --disable-pip-version-check -q -r requirements.txt pyinstaller || goto :failed

REM ---- ffmpeg to bundle
if not defined FFMPEG_EXE (
    if exist "third_party\ffmpeg\ffmpeg.exe" set "FFMPEG_EXE=%CD%\third_party\ffmpeg\ffmpeg.exe"
)
if not defined FFMPEG_EXE (
    for /f "delims=" %%F in ('where ffmpeg 2^>nul') do if not defined FFMPEG_EXE set "FFMPEG_EXE=%%F"
)
if not defined FFMPEG_EXE (
    echo WARNING: ffmpeg.exe not found - MP3 export and video import will not work in this build.
) else (
    echo Bundling ffmpeg: %FFMPEG_EXE%
)

if not exist build mkdir build
"%BPY%" -c "import app; open(r'build\version.txt', 'w').write(app.__version__)" || goto :failed
set /p VOX_VERSION=<build\version.txt
echo Building VOX %VOX_VERSION% ...

"%BPY%" -m PyInstaller --noconfirm --clean --distpath dist --workpath build packaging\vox.spec || goto :failed

REM ---- check the bundle before packing it (no window is shown)
dist\VOX\VOX.exe --selftest build\selftest.txt
type build\selftest.txt
findstr /c:"SELFTEST PASSED" build\selftest.txt >nul || goto :failed

REM ---- installer
set "ISCC="
for %%N in (6 7) do (
    for %%I in ("%ProgramFiles(x86)%\Inno Setup %%N\ISCC.exe" "%ProgramFiles%\Inno Setup %%N\ISCC.exe" "%LOCALAPPDATA%\Programs\Inno Setup %%N\ISCC.exe") do (
        if exist %%I set "ISCC=%%~I"
    )
)
if not defined ISCC (
    echo.
    echo Inno Setup not found: dist\VOX is ready to run, but no installer was made.
    echo Get it from https://jrsoftware.org/isdl.php and run this script again.
    goto :done
)
"%ISCC%" /Qp /DAppVersion=%VOX_VERSION% packaging\vox.iss || goto :failed
echo.
echo Installer: dist\VOX-Setup-%VOX_VERSION%.exe

:done
endlocal
exit /b 0

:failed
echo.
echo BUILD FAILED
endlocal
exit /b 1
