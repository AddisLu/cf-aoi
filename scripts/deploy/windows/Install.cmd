@echo off
rem CF-AOI Control install / update (no admin needed). Double-click this file.
rem Copies control\ to %USERPROFILE%\cf-aoi, keeps appsettings.json / config / logs, checks WebView2, creates the desktop icon.
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Install.ps1" %*
pause
