@echo off
chcp 65001 >nul
echo ========================================
echo   DOI 文献批量下载工具 - 打包脚本
echo ========================================
echo.

:: 检查是否安装了 pyinstaller
pip show pyinstaller >nul 2>&1
if errorlevel 1 (
    echo 正在安装 PyInstaller...
    pip install pyinstaller
)

echo.
echo 开始打包...
echo.

:: 打包为单文件exe
pyinstaller --onefile ^
    --windowed ^
    --name "DOI文献下载工具" ^
    --icon=NONE ^
    --add-data "config.py;." ^
    --hidden-import=lxml ^
    --hidden-import=bs4 ^
    main.py

echo.
echo ========================================
echo   打包完成！
echo   可执行文件在 dist 目录中
echo ========================================
echo.
pause

