@echo off
chcp 65001 >nul
cd /d "%~dp0"
python -m pip install -r requirements.txt
cscript //nologo Tao-shortcut.vbs quiet
echo.
echo Cai dat xong. Bam dup shortcut "GPM Bot" trong thu muc nay de mo tool.
pause
