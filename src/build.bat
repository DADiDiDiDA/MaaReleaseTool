@echo off
chcp 65001 >nul
cd /d "%~dp0"

set PY=C:\Users\Administrator\AppData\Local\Programs\Python\Python315\python.exe
if not exist "%PY%" (
  echo [!] 未找到 Python315，尝试使用 py 启动器
  set PY=py
)

echo === 清理旧产物 ===
if exist build rmdir /s /q build
if exist dist rmdir /s /q dist
if exist MaaReleaseTool.spec del /q MaaReleaseTool.spec

echo === 开始打包（onedir 目录分发）===
"%PY%" -m PyInstaller --noconfirm --clean --windowed --noupx --uac-admin ^
  --contents-directory _internal ^
  --name MaaReleaseTool ^
  --icon app.ico ^
  --add-data "app.ico;." ^
  --add-data "tick_dark.png;." ^
  --add-data "tick_light.png;." ^
  --add-data "spin_up_dark.png;." ^
  --add-data "spin_down_dark.png;." ^
  --add-data "spin_up_light.png;." ^
  --add-data "spin_down_light.png;." ^
  main.py
if errorlevel 1 (
  echo [!] 打包失败
  pause
  exit /b 1
)

echo === 复制 exe 与 _internal 到上级目录 ===
if exist "..\_internal" rmdir /s /q "..\_internal"
copy /y "dist\MaaReleaseTool\MaaReleaseTool.exe" "..\MaaReleaseTool.exe" >nul
xcopy /e /i /y "dist\MaaReleaseTool\_internal" "..\_internal" >nul
if errorlevel 1 (
  echo [!] 复制 _internal 失败
  pause
  exit /b 1
)

echo.
echo 完成：%~dp0..\MaaReleaseTool.exe（与 _internal\ 同目录）
pause
