@echo off
setlocal
pushd "%~dp0" || exit /b 1
if exist ".venv\Scripts\python.exe" set "PATH=%CD%\.venv\Scripts;%PATH%"
python daily_pipeline.py
if errorlevel 1 goto failed
start "" "dashboard.html"
popd
exit /b 0
:failed
echo Update failed. Check the error above.
popd
pause
exit /b 1
