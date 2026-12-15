@echo off
setlocal
pushd "%~dp0" || exit /b 1
python -u scripts\flowinone_host.py %*
set "result=%errorlevel%"
popd
if not "%result%"=="0" pause
exit /b %result%
