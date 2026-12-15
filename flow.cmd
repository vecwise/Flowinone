@echo off
setlocal
set "flow_python=python"
if defined CONDA_PREFIX if exist "%CONDA_PREFIX%\python.exe" set "flow_python=%CONDA_PREFIX%\python.exe"
"%flow_python%" -X utf8 "%~dp0scripts\flow_control.py" %*
exit /b %errorlevel%
