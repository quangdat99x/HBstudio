@echo off
cd /d "%~dp0"
title Sua PATH va shortcut sau khi chuyen thu muc Tool

echo 1/2  PATH cua ffmpeg...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0sua-path.ps1"
if errorlevel 1 goto loi
echo.
echo 2/2  Shortcut Tool Manager. Taskbar se tat roi hien lai trong vai giay, cua so dang mo khong bi anh huong.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0sua-taskbar.ps1"
if errorlevel 1 goto loi
echo.
echo Xong. Mo lai Tool Manager bang nut tren taskbar.
pause
exit /b 0

:loi
echo.
echo CO LOI - chup man hinh nay gui lai.
pause
exit /b 1
