#!/bin/sh
set -eu

mkdir -p "${DB_DIR:-/data}"
if [ ! -f "${DB_DIR:-/data}/olympiad_tasks.db" ]; then
    cp /app/olympiad_tasks.db "${DB_DIR:-/data}/olympiad_tasks.db"
fi
exec python /app/aiogram_run.py
