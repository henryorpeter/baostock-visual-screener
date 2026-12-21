@echo off
chcp 65001 >nul
title KLineRadar A股选股与看盘终端 (Port 8506)
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PORT=8506"
set "PY_EXE=%~dp0.venv\Scripts\python.exe"
set "PYW_EXE=%~dp0.venv\Scripts\pythonw.exe"

rem 1. 自动准备本地 .venv（优先选用 Python 3.13 / 3.12，免手动建环境）
if not exist "%PY_EXE%" (
    echo [首次运行] 未检测到 .venv，正在自动创建 Python 虚拟环境...
    py -3.13 -V >nul 2>&1
    if not errorlevel 1 (
        py -3.13 -m venv .venv
    ) else (
        py -3.12 -V >nul 2>&1
        if not errorlevel 1 (
            py -3.12 -m venv .venv
        ) else (
            py -3 -V >nul 2>&1
            if not errorlevel 1 (
                py -3 -m venv .venv
            ) else (
                python -V >nul 2>&1
                if errorlevel 1 (
                    echo [错误] 未检测到 Python 3，请先安装 Python 3.12 或 3.13 并勾选 Add to PATH：https://www.python.org/downloads/
                    pause
                    exit /b 1
                )
                python -m venv .venv
            )
        )
    )
    if not exist "%PY_EXE%" (
        echo [错误] 创建 .venv 失败，请检查当前目录读写权限后重试。
        pause
        exit /b 1
    )
)

rem 校验依赖版本；已有最新版直接打开；若为本目录旧版 KLineRadar 则自动替换；其他程序占用时明确报错，绝不强杀。
if exist "%PYW_EXE%" (
    start "" "%PYW_EXE%" "%~dp0launcher.py" --port %PORT% --prepare --replace-stale
    exit /b 0
)
echo ====================================================
echo  正在启动 KLineRadar A股选股与看盘终端...
echo  本机访问: http://127.0.0.1:%PORT%
echo ====================================================
"%PY_EXE%" "%~dp0launcher.py" --port %PORT% --prepare --replace-stale
set "KR_EXIT=%ERRORLEVEL%"
if not "%KR_EXIT%"=="0" pause
exit /b %KR_EXIT%
