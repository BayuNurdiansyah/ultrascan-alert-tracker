"""Screener publik (EOD): pindai saham setiap hari setelah bursa tutup.

Kategori:
  breakout   Saham siap breakout: harga dekat atau baru menembus high 20 hari, volume naik
  pullback   Pullback ke MA20 dalam tren naik
  volume     Volume di atas rata-rata 20 hari
  golden     Golden cross MA20 memotong ke atas MA60
  oversold   Oversold yang mulai naik: MFI sempat rendah lalu berbalik naik

Kriteria disimpan di tabel settings dan bisa diubah admin.

  python -m app.screener jalan          pindai sekarang
  python -m app.screener lihat          tampilkan hasil terakhir
"""
from __future__ import annotations

import json
import logging
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.indicators import Candle, mfi, sma
from app.models import Setting, Signal
from app.parser import WIB

log = logging.getLogger("screener")

KEY_CRITERIA, KEY_UNIVERSE, KEY_RESULT = "screener:kriteria", "screener:saham", "screener:hasil"

CATEGORIES = {
    "breakout": "Siap breakout",
    "pullback": "Pullback ke MA20",
    "volume": "Volume di atas rata-rata",
    "golden": "Golden cross MA20/MA60",
    "oversold": "Oversold mulai naik",
}

DEFAULT_CRITERIA = {
    "min_harga": 50,                 # harga terakhir minimal (Rp)
    "min_nilai_juta": 500,           # rata-rata nilai transaksi 20 hari minimal (juta Rp)
    "maks_hasil": 50,                # maksimal saham per kategori
    "breakout": {"aktif": True, "jarak_pct": 3.0, "vol_x": 1.2, "periode": 20},
    "pullback": {"aktif": True, "jarak_pct": 2.0},
    "volume": {"aktif": True, "vol_x": 2.0, "harus_naik": True},
    "golden": {"aktif": True, "dalam_hari": 3},
    "oversold": {"aktif": True, "mfi_bawah": 20, "dalam_hari": 5, "mfi_maks": 50},
}


# ---------- pengaturan ----------
def _get(s: Session, key: str, default):
    row = s.get(Setting, key)
    if not row:
        return default
    try:
        return json.loads(row.value)
    except ValueError:
        return default


def _put(s: Session, key: str, value) -> None:
    row = s.get(Setting, key)
    text = json.dumps(value, ensure_ascii=False)
    if row:
        row.value = text
    else:
        s.add(Setting(key=key, value=text))


def criteria(s: Session) -> dict:
    saved = _get(s, KEY_CRITERIA, {})
    out = json.loads(json.dumps(DEFAULT_CRITERIA))
    for k, v in saved.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k].update(v)
        elif k in out:
            out[k] = v
    return out


def save_criteria(s: Session, c: dict) -> None:
    _put(s, KEY_CRITERIA, c)
    s.commit()


def parse_codes(text: str) -> list[str]:
    """Ambil semua kode saham 4 huruf dari teks bebas (tempelan dari Excel, CSV, atau ketik)."""
    return sorted(set(re.findall(r"\b([A-Z]{4})\b", (text or "").upper())))


def universe(s: Session) -> list[str]:
    """Daftar saham yang dipindai: daftar dari admin + semua saham yang pernah muncul di alert."""
    extra = set(_get(s, KEY_UNIVERSE, []))
    from_alerts = {r for (r,) in s.execute(select(Signal.stock).distinct())}
    return sorted(extra | from_alerts)


def save_universe(s: Session, codes: list[str]) -> None:
    _put(s, KEY_UNIVERSE, sorted(set(codes)))
    s.commit()


def last_result(s: Session) -> dict | None:
    return _get(s, KEY_RESULT, None)


# ---------- logika per saham ----------
@dataclass
class Hit:
    stock: str
    close: float
    change_pct: float
    value_m: float          # rata-rata nilai transaksi 20 hari, miliar Rp
    detail: str
    score: float            # untuk urutan

    def to_dict(self) -> dict:
        return {"stock": self.stock, "close": round(self.close), "chg": round(self.change_pct, 2),
                "nilai": round(self.value_m, 2), "detail": self.detail}


def _rp(v: float) -> str:
    return f"{v:,.0f}".replace(",", ".")


def _d(v: float, nd: int = 1) -> str:
    return f"{v:.{nd}f}".replace(".", ",")


def _ma_series(closes: list[float], n: int) -> list[float | None]:
    return [sum(closes[i - n + 1:i + 1]) / n if i >= n - 1 else None for i in range(len(closes))]


def evaluate(stock: str, c: list[Candle], cr: dict) -> dict[str, Hit]:
    """Cek satu saham terhadap semua kategori. c = candle harian urut, candle terakhir = hari ini."""
    if len(c) < 61:
        return {}
    closes = [x.close for x in c]
    vols = [x.volume for x in c]
    last, prev = c[-1], c[-2]
    if last.volume <= 0 or last.close < cr["min_harga"]:
        return {}
    avg_val = sum(x.close * x.volume for x in c[-20:]) / 20
    if avg_val < cr["min_nilai_juta"] * 1e6:
        return {}
    chg = (last.close / prev.close - 1) * 100
    val_m = avg_val / 1e9
    ma20, ma60 = _ma_series(closes, 20), _ma_series(closes, 60)
    avg_vol = sma(vols[:-1], 20)
    vol_x = last.volume / avg_vol if avg_vol else 0
    hits: dict[str, Hit] = {}

    b = cr["breakout"]
    if b["aktif"]:
        n = int(b.get("periode", 20))
        hi = max(x.high for x in c[-n - 1:-1])
        dist = (last.close / hi - 1) * 100
        if dist >= -b["jarak_pct"] and vol_x >= b["vol_x"] and last.close > ma20[-1]:
            label = f"tembus high {n} hari {_rp(hi)}" if dist > 0 else f"{_d(abs(dist))}% di bawah high {n} hari {_rp(hi)}"
            hits["breakout"] = Hit(stock, last.close, chg, val_m, f"{label}, volume {_d(vol_x)}x", vol_x - abs(dist))

    p = cr["pullback"]
    if p["aktif"] and ma20[-1] and ma60[-1] and ma20[-6]:
        dist = (last.close / ma20[-1] - 1) * 100
        if ma20[-1] > ma60[-1] and ma20[-1] > ma20[-6] and last.close > ma60[-1] and abs(dist) <= p["jarak_pct"] \
                and max(closes[-10:-1]) > ma20[-1] * 1.02:
            hits["pullback"] = Hit(stock, last.close, chg, val_m,
                                   f"{'+' if dist >= 0 else '-'}{_d(abs(dist))}% dari MA20 {_rp(ma20[-1])}, tren MA20 di atas MA60", -abs(dist))

    v = cr["volume"]
    if v["aktif"] and vol_x >= v["vol_x"] and (not v.get("harus_naik") or last.close > prev.close):
        hits["volume"] = Hit(stock, last.close, chg, val_m, f"volume {_d(vol_x)}x rata-rata 20 hari", vol_x)

    g = cr["golden"]
    if g["aktif"]:
        k = int(g["dalam_hari"])
        for i in range(len(c) - 1, len(c) - 1 - k, -1):
            if ma20[i] and ma60[i] and ma20[i - 1] and ma60[i - 1] and ma20[i - 1] <= ma60[i - 1] and ma20[i] > ma60[i]:
                ago = len(c) - 1 - i
                hits["golden"] = Hit(stock, last.close, chg, val_m,
                                     "golden cross hari ini" if ago == 0 else f"golden cross {ago} hari lalu", -ago)
                break

    o = cr["oversold"]
    if o["aktif"]:
        k = int(o["dalam_hari"])
        mfis = [mfi(c[:i + 1]) for i in range(len(c) - k - 1, len(c))]
        if None not in mfis:
            low = min(mfis[:-1])
            now, before = mfis[-1], mfis[-2]
            if low <= o["mfi_bawah"] and now > before and now <= o["mfi_maks"] and last.close > prev.close:
                hits["oversold"] = Hit(stock, last.close, chg, val_m,
                                       f"MFI naik dari {low:.0f} ke {now:.0f}", now - low)
    return hits


# ---------- data ----------
def fetch_batch(codes: list[str]) -> dict[str, list[Candle]]:
    """Candle harian 9 bulan terakhir untuk banyak saham sekaligus dari Yahoo."""
    import yfinance as yf
    tickers = [f"{c}.JK" for c in codes]
    df = yf.download(tickers, period="9mo", interval="1d", group_by="ticker", auto_adjust=False,
                     progress=False, threads=True)
    out: dict[str, list[Candle]] = {}
    if df is None or df.empty:
        return out
    for code, t in zip(codes, tickers):
        try:
            sub = df[t] if len(tickers) > 1 else df
        except KeyError:
            continue
        rows = []
        for ts, row in sub.iterrows():
            if row.isna()[["Open", "High", "Low", "Close"]].any():
                continue
            d = ts.to_pydatetime()
            d = d.astimezone(WIB) if d.tzinfo else d.replace(tzinfo=WIB)
            rows.append(Candle(d, float(row["Open"]), float(row["High"]), float(row["Low"]), float(row["Close"]),
                               float(row["Volume"] or 0)))
        if rows:
            out[code] = rows
    return out


def run(s: Session, fetch=fetch_batch, chunk: int = 80, pause: float = 1.0, now: datetime | None = None) -> dict:
    now = now or datetime.now(WIB)
    cr = criteria(s)
    codes = universe(s)
    results: dict[str, list[Hit]] = {k: [] for k in CATEGORIES}
    scanned, last_day = 0, None
    for i in range(0, len(codes), chunk):
        part = codes[i:i + chunk]
        try:
            data = fetch(part)
        except Exception as e:
            log.warning("Gagal ambil data %s..%s: %s", part[0], part[-1], e)
            continue
        for code, candles in data.items():
            scanned += 1
            day = candles[-1].time.date()
            last_day = max(last_day, day) if last_day else day
            for cat, hit in evaluate(code, candles, cr).items():
                results[cat].append((day, hit))
        if pause and i + chunk < len(codes):
            time.sleep(pause)
    # hanya saham yang candle terakhirnya = hari bursa terbaru (saham suspend tidak ikut)
    out = {cat: [h.to_dict() for d, h in sorted(rows, key=lambda x: -x[1].score)
                 if d == last_day][:int(cr["maks_hasil"])]
           for cat, rows in results.items()}
    result = {"tanggal": last_day.isoformat() if last_day else None, "dibuat": now.isoformat(timespec="minutes"),
              "dipindai": scanned, "total_saham": len(codes), "hasil": out}
    _put(s, KEY_RESULT, result)
    s.commit()
    return result


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    from app.db import SessionLocal, init_db
    init_db()
    cmd = (sys.argv[1:] or ["help"])[0]
    with SessionLocal() as s:
        if cmd == "jalan":
            r = run(s)
            print(f"Data {r['tanggal']}: {r['dipindai']} dari {r['total_saham']} saham dipindai")
            for k, label in CATEGORIES.items():
                print(f"  {label}: {len(r['hasil'][k])}")
        elif cmd == "lihat":
            r = last_result(s)
            if not r:
                sys.exit("Belum ada hasil. Jalankan: python -m app.screener jalan")
            for k, label in CATEGORIES.items():
                print(f"\n{label} ({len(r['hasil'][k])})")
                for h in r["hasil"][k][:15]:
                    print(f"  {h['stock']:5} {h['close']:>7} {h['chg']:+6.2f}%  {h['detail']}")
        else:
            print(__doc__)
