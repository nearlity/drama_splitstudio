@echo off
set PATH=%LOCALAPPDATA%\Microsoft\WinGet\Packages\Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe\ffmpeg-9.1-full_build\bin;%PATH%
cd /d E:\白模管线调研\splitstudio\backend
echo SplitStudio 片库服务启动中... (Ctrl+C 停止)
echo 访问地址: http://本机IP:8000
"C:\Users\nearl\AppData\Local\Programs\Python\Python310\python.exe" -m uvicorn main:app --host 0.0.0.0 --port 8000
