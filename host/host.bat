@echo off
rem Chrome runs this to start the helper. stdout is Chrome's message channel,
rem so nothing in this file may print anything.
rem Never look for programs in the current folder, and run Python isolated (-I):
rem no PYTHON* variables, no user site-packages, no imports from this folder.
set NoDefaultCurrentDirectoryInExePath=1
python -I "%~dp0host.py" %*
