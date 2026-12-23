@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 拾光相册助手 · 启动器

where py >nul 2>&1
if %errorlevel%==0 (
    set "PYCMD=py -3"
    goto :run
)
where python >nul 2>&1
if %errorlevel%==0 (
    set "PYCMD=python"
    goto :run
)

echo 未检测到 Python 3 环境。
where winget >nul 2>&1
if %errorlevel%==0 (
    echo 正在尝试通过 Windows winget 自动安装 Python 3.12...
    winget install -e --id Python.Python.3.12 --accept-source-agreements --accept-package-agreements
    echo 安装完成后请重新双击本脚本启动。
    pause
    exit /b 0
)
echo 请先前往 https://www.python.org/downloads/ 安装 Python 3.11 以上版本（勾选 Add Python to PATH），再重新双击启动。
pause
exit /b 1

:run
echo 正在启动拾光相册助手（首次启动会自动安装离线依赖，请保持窗口打开）...
%PYCMD% launch.py
if errorlevel 1 (
    echo.
    echo 启动遇到错误，请查看上方提示信息。
    pause
)
