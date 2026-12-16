@echo off
rem Double-click to install Signal Search on Windows 10/11 (64-bit).
rem Windows will ask once for permission to let phones/tablets on your home network connect.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0windows\install.ps1" -AllowLan %*
echo.
pause
