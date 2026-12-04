@echo off
rem SPDX-License-Identifier: GPL-3.0-or-later
rem Copyright (C) 2026 Sitrell Tech LLC
rem Runs the bench bridge from this folder. Nothing is installed.
setlocal
set "PYTHONPATH=%~dp0;%PYTHONPATH%"
py -3 -m bench_bridge %*
