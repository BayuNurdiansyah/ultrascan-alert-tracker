#!/usr/bin/env bash
# Backup database SQLite (aman walau aplikasi sedang jalan), simpan 14 hari terakhir.
# Pasang di aaPanel > Cron > Shell Script, tiap hari jam 20:00.
set -euo pipefail
APP=/www/wwwroot/ultrascan
DEST=/www/backup/ultrascan
mkdir -p "$DEST"
"$APP/.venv/bin/python" - "$APP/data/ultrascan.sqlite3" "$DEST/ultrascan-$(date +%F).sqlite3" <<'PY'
import sqlite3, sys
src, dst = sqlite3.connect(sys.argv[1]), sqlite3.connect(sys.argv[2])
src.backup(dst)
dst.close(); src.close()
PY
find "$DEST" -name 'ultrascan-*.sqlite3' -mtime +14 -delete
echo "Backup selesai: $DEST/ultrascan-$(date +%F).sqlite3"
