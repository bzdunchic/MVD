#!/bin/sh
# MVD: разбор снапа/лайва + сервер. Проверка синтаксиса и тестов перед запуском (правило №14).
cd "$(dirname "$0")"
python3 -m compileall -q app tools mvd.py || exit 1
python3 -m unittest discover -s tests || echo "WARNING: tests failed"
exec python3 mvd.py "${1:-8788}"
