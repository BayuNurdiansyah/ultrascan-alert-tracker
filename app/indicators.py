"""Indikator teknikal untuk analisa AI. Semua dihitung di kode (bukan oleh AI) supaya angkanya pasti benar.

Dipakai: MA20 dan MA60 (SMA close), MFI 14, MACD 12/26/9, volume terakhir dibanding rata-rata 20 candle.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

from app.tracker import tick_size


@dataclass
class Candle:
    time: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float


INTERVAL_MINUTES = {"15m": 15, "30m": 30, "1h": 60, "2h": 120, "1d": 1440}


def resample(candles: list[Candle], minutes: int, session_start: int = 9 * 60) -> list[Candle]:
    """Gabungkan candle intraday jadi candle lebih besar (mis. 1 jam -> 2 jam), dihitung dari jam 09:00 tiap hari."""
    out: list[Candle] = []
    key_prev = None
    for c in candles:
        m = c.time.hour * 60 + c.time.minute
        key = (c.time.date(), (m - session_start) // minutes)
        if key != key_prev:
            start = datetime.combine(c.time.date(), datetime.min.time(), tzinfo=c.time.tzinfo) \
                + timedelta(minutes=session_start + key[1] * minutes)
            out.append(Candle(start, c.open, c.high, c.low, c.close, c.volume))
            key_prev = key
        else:
            b = out[-1]
            b.high, b.low, b.close, b.volume = max(b.high, c.high), min(b.low, c.low), c.close, b.volume + c.volume
    return out


def closed_before(candles: list[Candle], cutoff: datetime, interval: str) -> list[Candle]:
    """Hanya candle yang sudah selesai sebelum jam alert (tidak mengintip data sesudahnya)."""
    if interval == "1d":
        return [c for c in candles if c.time.date() < cutoff.date()
                or (c.time.date() == cutoff.date() and cutoff.hour >= 16)]
    width = timedelta(minutes=INTERVAL_MINUTES[interval])
    return [c for c in candles if c.time + width <= cutoff]


def sma(values: list[float], n: int) -> float | None:
    return sum(values[-n:]) / n if len(values) >= n else None


def ema_series(values: list[float], n: int) -> list[float]:
    if len(values) < n:
        return []
    k = 2 / (n + 1)
    out = [sum(values[:n]) / n]
    for v in values[n:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


def mfi(candles: list[Candle], n: int = 14) -> float | None:
    if len(candles) < n + 1:
        return None
    pos = neg = 0.0
    window = candles[-(n + 1):]
    for prev, cur in zip(window, window[1:]):
        tp_prev = (prev.high + prev.low + prev.close) / 3
        tp_cur = (cur.high + cur.low + cur.close) / 3
        flow = tp_cur * cur.volume
        if tp_cur > tp_prev:
            pos += flow
        elif tp_cur < tp_prev:
            neg += flow
    if neg == 0:
        return 100.0 if pos > 0 else 50.0
    return 100 - 100 / (1 + pos / neg)


def macd(closes: list[float], fast: int = 12, slow: int = 26, sig: int = 9) -> dict | None:
    if len(closes) < slow + sig:
        return None
    ef, es = ema_series(closes, fast), ema_series(closes, slow)
    line = [a - b for a, b in zip(ef[slow - fast:], es)]
    signal = ema_series(line, sig)
    line = line[sig - 1:]
    hist = [a - b for a, b in zip(line, signal)]
    cross = None
    for i in range(len(hist) - 1, max(len(hist) - 4, 0), -1):   # silang dalam 3 candle terakhir
        if hist[i - 1] <= 0 < hist[i]:
            cross = "golden"
            break
        if hist[i - 1] >= 0 > hist[i]:
            cross = "dead"
            break
    return {"line": line[-1], "signal": signal[-1], "hist": hist[-1],
            "hist_naik": len(hist) > 1 and hist[-1] > hist[-2], "cross": cross}


def floor_tick(price: float) -> int:
    p = int(price)
    t = tick_size(p)
    return p - p % t


@dataclass
class Snapshot:
    timeframe: str
    candles: int
    last_close: float
    ma_fast: float | None
    ma_slow: float | None
    mfi: float | None
    macd: dict | None
    vol_ratio: float | None
    sl_saran: int | None
    sl_dasar: str | None

    def to_dict(self) -> dict:
        return asdict(self)


def snapshot(candles: list[Candle], entry: int, timeframe: str, ma_fast: int = 20, ma_slow: int = 60) -> Snapshot:
    closes = [c.close for c in candles]
    mf, ms = sma(closes, ma_fast), sma(closes, ma_slow)
    vols = [c.volume for c in candles]
    avg_vol = sma(vols[:-1], 20) if len(vols) > 20 else None
    vol_ratio = vols[-1] / avg_vol if avg_vol else None
    # Juknis: SL di MA20, kalau MA20 sudah di atas harga masuk pakai MA60
    sl, base = None, None
    for val, name in ((mf, f"MA{ma_fast}"), (ms, f"MA{ma_slow}")):
        if val is not None and val < entry:
            sl, base = floor_tick(val), name
            break
    return Snapshot(timeframe, len(candles), closes[-1] if closes else 0, mf, ms, mfi(candles), macd(closes),
                    vol_ratio, sl, base)
