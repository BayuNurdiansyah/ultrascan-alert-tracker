"""Jadwal refresh otomatis.  python -m app.scheduler

- Tiap 15 menit, Senin-Jumat 09:00-16:15 WIB : refresh sinyal aktif
- 16:30 dan 19:00 WIB                          : refresh akhir hari (candle final dari Yahoo)
- 17:10 dan 20:10 WIB Senin-Jumat               : screener publik (data penutupan hari itu)
- 19:30 WIB setiap hari                          : hitung kondisi backtest untuk alert yang belum punya
- Menit 05/20/35/50 tiap jam, setiap hari       : analisa AI sinyal baru (minimal 20 menit setelah alert,
  menunggu candle Yahoo tersedia; alert malam seperti BSJP juga ikut)
Hari libur bursa otomatis aman: Yahoo tidak mengirim candle baru, hasil tidak berubah.
"""
from __future__ import annotations

import logging

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from app.db import init_db
from app.ai import analyze_pending
from app.jobs import refresh_all

log = logging.getLogger("scheduler")
TZ = "Asia/Jakarta"

JOBS = [
    ("intraday", CronTrigger(day_of_week="mon-fri", hour="9-15", minute="*/15", timezone=TZ)),
    ("penutupan", CronTrigger(day_of_week="mon-fri", hour=16, minute="0,15,30", timezone=TZ)),
    ("akhir-hari", CronTrigger(day_of_week="mon-fri", hour=19, minute=0, timezone=TZ)),
]
AI_JOB = ("analisa-ai", CronTrigger(minute="5,20,35,50", timezone=TZ))
BT_JOB = ("backtest", CronTrigger(hour=19, minute=30, timezone=TZ))
SC_JOB = ("screener", CronTrigger(day_of_week="mon-fri", hour="17,20", minute=10, timezone=TZ))


def _run(name: str) -> None:
    try:
        n = refresh_all()
        log.info("[%s] diperbarui %s sinyal", name, n)
    except Exception:
        log.exception("[%s] refresh gagal", name)


def _run_ai() -> None:
    try:
        n = analyze_pending()
        if n:
            log.info("[analisa-ai] %s sinyal dianalisa", n)
    except Exception:
        log.exception("[analisa-ai] gagal")


def _run_bt() -> None:
    from app.backtest import compute_missing
    from app.db import SessionLocal
    try:
        with SessionLocal() as s:
            ok, skip = compute_missing(s)
        log.info("[backtest] kondisi dihitung %s, data kurang %s", ok, skip)
    except Exception:
        log.exception("[backtest] gagal")


def _run_sc() -> None:
    from app import screener as sc
    from app.db import SessionLocal
    try:
        with SessionLocal() as s:
            r = sc.run(s)
        log.info("[screener] data %s, %s saham dipindai", r["tanggal"], r["dipindai"])
    except Exception:
        log.exception("[screener] gagal")


def build() -> BlockingScheduler:
    sched = BlockingScheduler(timezone=TZ)
    for name, trig in JOBS:
        sched.add_job(_run, trig, args=[name], id=name, max_instances=1, coalesce=True, misfire_grace_time=300)
    sched.add_job(_run_ai, AI_JOB[1], id=AI_JOB[0], max_instances=1, coalesce=True, misfire_grace_time=300)
    sched.add_job(_run_bt, BT_JOB[1], id=BT_JOB[0], max_instances=1, coalesce=True, misfire_grace_time=3600)
    sched.add_job(_run_sc, SC_JOB[1], id=SC_JOB[0], max_instances=1, coalesce=True, misfire_grace_time=3600)
    return sched


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    init_db()
    s = build()
    for j in s.get_jobs():
        log.info("Jadwal %s: %s", j.id, j.trigger)
    log.info("Scheduler berjalan. Tekan Ctrl+C untuk berhenti.")
    s.start()
