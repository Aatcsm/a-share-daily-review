@echo off
chcp 65001 >nul
echo ==========================================
echo   A股每日复盘看板 - 一键更新并启动
echo ==========================================
echo.
echo [1/5] 采集同花顺数据...
python fetch_data.py
if errorlevel 1 goto :err

echo.
echo [2/5] 补充换手率 + 主力资金流向(AKShare)...
python fetch_extra.py
if errorlevel 1 goto :err

echo.
echo [3/5] 补充分时走势数据(AKShare 新浪分时)...
python fetch_intraday.py
if errorlevel 1 goto :err

echo.
echo [4/5] 运行分析引擎...
python analyze.py
if errorlevel 1 goto :err

echo.
echo [5/5] 启动看板...
echo 看板地址: http://127.0.0.1:8765/dashboard.html
echo 按 Ctrl+C 停止服务器
echo.
python -m http.server 8765 --bind 127.0.0.1
goto :end

:err
echo.
echo 运行出错，请检查上方错误信息。
pause

:end
