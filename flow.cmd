@echo off
setlocal
python -X utf8 "%~dp0scripts\flow_control.py" %*
exit /b %errorlevel%
