@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "activate="
if defined CONDA_EXE for %%I in ("%CONDA_EXE%") do set "activate=%%~dpI..\condabin\conda.bat"
if not exist "%activate%" for %%I in (conda.bat) do set "activate=%%~$PATH:I"
if not defined activate for %%D in ("%USERPROFILE%" "%ProgramData%") do (
    for %%E in (anaconda3 miniconda3 miniforge3) do (
        if not defined activate if exist "%%~D\%%E\condabin\conda.bat" set "activate=%%~D\%%E\condabin\conda.bat"
    )
)
if not defined activate (
    echo Conda not found. Install Conda and set up the py3.11 environment first.
    goto failed
)
call "%activate%" activate py3.11 || goto failed
"%CONDA_PREFIX%\python.exe" -u scripts\flowinone_host.py %*
if errorlevel 1 goto failed
popd
exit /b 0

:failed
popd
pause
exit /b 1
