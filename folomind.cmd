@echo off
setlocal DisableDelayedExpansion
if not exist "%~dp0.venv\Scripts\python.exe" (
  echo Missing .venv. See INSTALL.md for Python 3.12 setup.
  exit /b 1
)
set "PYTHONHOME="
set "PYTHONPATH=%~dp0src"
set "FREENOTES_SOURCE="
"%~dp0.venv\Scripts\python.exe" -sBP -X utf8 -m freenotes_reader %*
exit /b %errorlevel%
