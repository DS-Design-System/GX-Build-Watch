@echo off
rem Lanza GX Build Watch
cd /d "%~dp0"
python main.py
if errorlevel 1 pause
