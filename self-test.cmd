@echo off
setlocal DisableDelayedExpansion
call "%~dp0folomind.cmd" doctor --self-test --json
set "rc=%errorlevel%"
pause
exit /b %rc%
