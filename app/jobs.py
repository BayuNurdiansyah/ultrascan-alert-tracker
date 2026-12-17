"""Job terjadwal. Jalankan manual: python -m app.jobs refresh"""
from __future__ import annotations

import logging
import sys
import time

from sqlalchemy import select

from app.db import SessionLocal, init_db
from app.models import Signal
from app.prices import PriceSource, YahooSource
from app.service import refresh_signal

log = logging.getLogger("jobs")


class CachedSource:
    """Satu kali ambil per emiten per putaran, supaya tidak membebani Yahoo."""

    def __init__(self, inner: PriceSource):
        self.inner, self._d, self._i = inner, {}, {}

    def daily(self, stock, start, end):
        key = stock
        if key not in self._d or self._d[key][0] > start:
            self._d[key] = (start, self.inner.daily(stock, start, end))
        return [b for b in self._d[key][1] if start <= b.time <= end]

    def intraday(self, stock, day):
        if (stock, day) not in self._i:
            self._i[(stock, day)] = self.inner.intraday(stock, day)
        return self._i[(stock, day)]


def refresh_all(source: PriceSource | None = None, freeze: bool = True) -> int:
    source = CachedSource(source or YahooSource())
    n = 0
    with SessionLocal() as s:
        sigs = s.scalars(select(Signal).where(Signal.closed_at.is_(None)).order_by(Signal.alert_time)).all()
        # kelompokkan per emiten, ambil data dari alert paling awal sekali saja
        for sig in sigs:
            try:
                refresh_signal(s, sig, source, freeze=freeze)
                n += 1
            except Exception as e:  # satu emiten gagal tidak menghentikan yang lain
                log.warning("Gagal refresh %s %s: %s", sig.stock, sig.signal_name, e)
            if n % 50 == 0:
                s.commit()
                time.sleep(1)
        s.commit()
    return n


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    init_db()
    if sys.argv[1:] == ["refresh"]:
        print(f"Diperbarui: {refresh_all()} sinyal")
    elif sys.argv[1:2] == ["recompute"]:
        # Hitung ulang SEMUA sinyal dari awal (dipakai setelah aturan tracking berubah).
        # Hari alert yang sudah dibekukan tetap dipakai; tambahkan --penuh untuk mengambil ulang dari Yahoo.
        from sqlalchemy import update
        with SessionLocal() as s:
            s.execute(update(Signal).values(closed_at=None))
            s.commit()
        print(f"Dihitung ulang: {refresh_all(freeze='--penuh' not in sys.argv)} sinyal")
    elif sys.argv[1:2] == ["terbaru"]:
        # Daftar sinyal terbaru (untuk mencari sinyal tes yang mau dihapus)
        n = int(sys.argv[2]) if len(sys.argv) > 2 else 20
        with SessionLocal() as s:
            for r in s.scalars(select(Signal).order_by(Signal.id.desc()).limit(n)):
                print(f"{r.id:>6}  {r.alert_time:%d/%m %H:%M}  {r.channel.slug:6} {r.stock:5} {r.signal_name:14} "
                      f"@{r.entry_price:<6} {r.source:9} {r.status}")
    elif sys.argv[1:2] == ["hapus"] and sys.argv[2:]:
        # Hapus sinyal berdasarkan ID, beserta histori hariannya
        ids = [int(x) for x in sys.argv[2:]]
        with SessionLocal() as s:
            rows = list(s.scalars(select(Signal).where(Signal.id.in_(ids))))
            for r in rows:
                print(f"Hapus {r.id} {r.stock} {r.signal_name} @{r.entry_price}")
                s.delete(r)
            s.commit()
        print(f"{len(rows)} sinyal dihapus")
    else:
        print("Perintah: python -m app.jobs refresh | recompute [--penuh] | terbaru [N] | hapus ID [ID ...]")
