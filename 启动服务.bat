@echo off
cd /d E:\白模管线调研\splitstudio\backend
echo SplitStudio 片库服务启动中... (Ctrl+C 停止)
echo 访问地址: http://本机IP:8000
"E:\白模管线调研\Human3R验证\venv\Scripts\python.exe" -m uvicorn main:app --host 0.0.0.0 --port 8000
