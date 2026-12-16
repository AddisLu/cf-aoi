#!/usr/bin/env bash
# 啟動多模組一鍵取像
cd "$(dirname "$(readlink -f "$0")")"
exec .venv/bin/python six_cam_trigger.py "$@"
