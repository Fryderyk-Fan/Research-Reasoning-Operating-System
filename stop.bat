@echo off
REM ResearchOS 一键停止（双击运行；加参数 --with-db 连数据库一起停）
cd /d "%~dp0"
bash scripts/dev_down.sh %*
pause
