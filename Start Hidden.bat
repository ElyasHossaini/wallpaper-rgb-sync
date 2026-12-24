@echo off
cd /d "%~dp0"
start "" pythonw wallpaper_rgb_sync.py --hidden %*
