@echo off
REM ResearchOS 一键启动（双击运行；需要 Git Bash 在 PATH 中）
cd /d "%~dp0"
where bash >nul 2>nul
if %errorlevel% neq 0 (
    echo [ResearchOS] 未找到 bash。请安装 Git for Windows，或在 Git Bash 中运行：
    echo     bash scripts/dev_up.sh
    pause
    exit /b 1
)
bash scripts/dev_up.sh %*
pause
