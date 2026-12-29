@echo off
setlocal DisableDelayedExpansion
if /i "%~1"=="--help" goto :help
if "%~1"=="/?" goto :help
if not "%~1"=="" goto :invalid

pushd "%~dp0System" || (
  echo The System folder must be next to start.cmd. 1>&2
  pause
  exit /b 1
)

where node >nul 2>nul
if errorlevel 1 (
  echo Node.js 22.13 or later is required. See README.md. 1>&2
  goto :failed
)
if not defined DOTGER_RELEASE_DIR if not exist "artifacts\bin\windows-amd64\dotger-control.exe" (
  echo Run npm.cmd ci and npm.cmd run build from System. See README.md. 1>&2
  goto :failed
)
node scripts\start.mjs
set "dotgerExitCode=%errorlevel%"
if not "%dotgerExitCode%"=="0" pause
goto :finish

:failed
set "dotgerExitCode=1"
pause

:finish
popd
exit /b %dotgerExitCode%

:invalid
echo Use start.cmd for the Windows console. 1>&2
exit /b 2

:help
echo start.cmd       Open the Windows development console.
exit /b 0
