@echo off
chcp 65001 >nul
title 市场动向 - 本地服务器
echo ========================================
echo   市场动向 本地服务器
echo ========================================
echo.
echo 启动中...
echo.
start /b python "%~dp0server.py"
ping -n 3 127.0.0.1 >nul
start http://localhost:8002/
echo.
echo 页面已打开，关闭本窗口将停止服务器。
pause