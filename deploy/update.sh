#!/usr/bin/env bash
# Tarik kode terbaru lalu restart semua layanan. Jalankan sebagai root:  bash /www/wwwroot/ultrascan/deploy/update.sh
set -euo pipefail
cd /www/wwwroot/ultrascan
sudo -u ultrascan -H git pull --ff-only
sudo -u ultrascan -H bash -c 'VIRTUAL_ENV=.venv ~/.local/bin/uv pip install -q -r requirements.txt'
sudo -u ultrascan -H .venv/bin/python -m pytest -q
systemctl restart ultrascan-web ultrascan-scheduler ultrascan-userbot
systemctl --no-pager --lines=0 status ultrascan-web ultrascan-scheduler ultrascan-userbot
