@echo off
rem Copy this file and log_agent.py to the PC that holds the logs, then set its log folder here.
cd /d "%~dp0"
py -3 log_agent.py --folder "C:/Logs" --files "**/*.log"
pause
