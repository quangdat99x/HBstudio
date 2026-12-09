@echo off
title Dang nhap Claude Code cho Ho Bao Studio
set "CLAUDE_EXE=%~dp0..\claude-cli\node_modules\@anthropic-ai\claude-code\bin\claude.exe"
if not exist "%CLAUDE_EXE%" (
    echo Khong thay file: %CLAUDE_EXE%
    echo Hay bao lai cho Claude trong app de cai lai CLI.
    pause
    exit /b 1
)
echo ============================================================
echo  Trinh duyet se mo trang dang nhap Claude.
echo  Dang nhap tai khoan Claude dang dung. Neu trang hien ma,
echo  dan ma vao cua so nay roi Enter.
echo  (Hoac bam nut "Dang nhap lai Claude" trong Studio / Creater Vid.)
echo ============================================================
echo.
cd /d "%USERPROFILE%"
"%CLAUDE_EXE%" auth login
echo.
"%CLAUDE_EXE%" auth status
echo.
echo Bam phim bat ky de dong cua so.
pause >nul
