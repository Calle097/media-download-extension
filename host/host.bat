@echo off
rem Chrome runs this to start the helper. stdout is Chrome's message channel,
rem so nothing in this file may print anything.
python "%~dp0host.py" %*
