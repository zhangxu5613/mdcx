#!/bin/sh
set -eu
umask 077
export PYTHONPATH=/app HOME=/tmp
exec python -u /app/monitor/service.py
