"""Cek cepat isi database.  python -m app.cek [EMITEN ...]"""
import sys

from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import Signal

with SessionLocal() as s:
    print(s.execute(select(Signal.status, func.count()).group_by(Signal.status)).all())
    q = select(Signal).order_by(Signal.alert_time.desc()).limit(15)
    if sys.argv[1:]:
        q = q.where(Signal.stock.in_([a.upper() for a in sys.argv[1:]]))
    for x in s.scalars(q):
        day = f"H+{x.max_gain_day + 1}" if x.max_gain_day is not None else "-"
        print(f"{x.alert_time:%d/%m %H:%M} {x.stock:5} {x.signal_name:13} {x.entry_price:>6} "
              f"peak {x.peak_high} {x.max_gain_pct}% {day:5} {x.status}")
