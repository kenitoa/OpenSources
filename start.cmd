@echo off
setlocal DisableDelayedExpansion
if /i "%~1"=="--help" goto :help
if "%~1"=="/?" goto :help
if not "%~1"=="" if /i not "%~1"=="/vm" goto :invalid

pushd "%~dp0System" || (
  echo The System folder must be next to start.cmd. 1>&2
  pause
  exit /b 1
)
if /i "%~1"=="/vm" goto :vm

where node >nul 2>nul
if errorlevel 1 (
  echo Node.js 22.13 or later is required. See System\README.md. 1>&2
  goto :failed
)
if not defined DOTGER_RELEASE_DIR if not exist "artifacts\bin\windows-amd64\dotger-control.exe" (
  echo Run npm.cmd ci and npm.cmd run build from System. See System\README.md. 1>&2
  goto :failed
)
node scripts\start.mjs
set "dotgerExitCode=%errorlevel%"
if not "%dotgerExitCode%"=="0" pause
goto :finish

:vm
call ".\start-vm.cmd"
set "dotgerExitCode=%errorlevel%"
goto :finish

:failed
set "dotgerExitCode=1"
pause

:finish
popd
exit /b %dotgerExitCode%

:invalid
echo Use start.cmd for the Windows console or start.cmd /vm for the prepared VM. 1>&2
exit /b 2

:help
echo start.cmd       Open the Windows development console.
echo start.cmd /vm   Start the prepared Linux development VM.
exit /b 0
