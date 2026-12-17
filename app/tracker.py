"""Logika tracking H0-H30. Fungsi murni: input harga, output hasil. Tidak menyentuh database/jaringan."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta


def tick_size(price: float) -> int:
    """Fraksi harga BEI."""
    if price < 200:
        return 1
    if price < 500:
        return 2
    if price < 2000:
        return 5
    if price < 5000:
        return 10
    return 25


def tp_price(entry: int, tp_pct: float) -> int:
    """Harga target dibulatkan ke atas sesuai fraksi."""
    raw = entry * (1 + tp_pct / 100)
    t = tick_size(raw)
    return int(math.ceil(raw / t) * t)


@dataclass
class Bar:
    time: datetime | date   # datetime untuk intraday, date untuk harian
    high: int
    low: int
    close: int
    open: int | None = None
    volume: int | None = None


@dataclass
class DayResult:
    day_index: int
    trade_date: date
    high: int
    low: int
    close: int
    open: int | None = None
    volume: int | None = None


@dataclass
class TrackResult:
    status: str                       # WAITING_ENTRY | TRACKING | WIN | LOSE | EXPIRED
    tp_price: int
    entry_time: datetime | date | None = None
    h0_high: int | None = None
    h1_high: int | None = None
    peak_high: int | None = None
    max_gain_pct: float | None = None
    max_gain_day: int | None = None
    max_drawdown_pct: float | None = None
    tp_hit_day: int | None = None
    days_tracked: int = 0
    last_price: int | None = None
    floating_pct: float | None = None
    days: list[DayResult] = field(default_factory=list)


def _pct(a: int, base: int) -> float:
    return round((a - base) / base * 100, 2)


def _bar_minutes(bars: list[Bar]) -> int:
    """Lebar candle intraday: 5 kalau semua candle di kelipatan 5 menit dan jaraknya minimal 5 menit,
    selain itu 1. Saham sepi bisa punya jarak lebih dari 1 menit walau datanya 1 menit."""
    gaps = [int((b.time - a.time).total_seconds() // 60) for a, b in zip(bars, bars[1:])]
    gaps = [g for g in gaps if g > 0]
    if gaps and min(gaps) >= 5 and all(b.time.minute % 5 == 0 for b in bars):
        return 5
    return 1


def track(entry: int, alert_time: datetime, tp_pct: float | None, intraday: list[Bar], daily: list[Bar],
          track_days: int = 30, wait_entry: bool = False, entry_wait_days: int = 5,
          tp: int | None = None, post_alert: bool = False) -> TrackResult:
    """
    entry       : harga sinyal / harga beli level BOW
    intraday    : candle hari alert (urut waktu), boleh kosong kalau data tidak tersedia
    daily       : candle harian SETELAH tanggal alert (urut), H1 = elemen pertama
    wait_entry  : True untuk BOW, sinyal baru mulai saat harga menyentuh entry
    """
    # TP dikirim sebagai harga kalau sudah tersimpan, supaya tidak ada pembulatan ulang dari persen
    tp = tp if tp is not None else tp_price(entry, tp_pct)
    res = TrackResult(status="TRACKING", tp_price=tp)

    # 1. Tentukan titik entry
    # Alert jam 16:00 ke atas / akhir pekan: hari alert tidak dihitung, hari bursa berikutnya = H1
    after_close = alert_time.hour * 60 + alert_time.minute >= 16 * 60 or alert_time.weekday() >= 5
    # Hanya harga SETELAH alert yang dihitung.
    # - Candle 1 menit (alert live, Yahoo menyimpannya ~7 hari): untuk menit yang memuat jam alert, high/low
    #   bisa terjadi sebelum alert, jadi yang dipakai hanya close menit itu (pasti setelah alert).
    # - Candle 5 menit (data lama): close-only akan membuang kenaikan asli sampai 5 menit setelah alert,
    #   jadi candle itu dihitung penuh seperti web lama.
    # post_alert=True: intraday sudah berisi harga setelah alert (ringkasan hari alert yang dibekukan).
    minutes = _bar_minutes(intraday)
    width = timedelta(minutes=minutes)
    after_alert = [] if after_close else (list(intraday) if post_alert else
                                          [b for b in intraday if b.time + width > alert_time])
    if after_alert and not post_alert and minutes < 5 and after_alert[0].time < alert_time:
        b = after_alert[0]
        after_alert[0] = Bar(b.time, b.close, b.close, b.close, b.close, None)
    start_intraday: list[Bar] = after_alert
    start_daily = daily
    day_offset = 0  # hari ke berapa entry terjadi (0 = hari alert)

    if wait_entry:
        hit = next((i for i, b in enumerate(after_alert) if b.low <= entry), None)
        if hit is not None:
            res.entry_time = after_alert[hit].time
            start_intraday = after_alert[hit:]
        else:
            start_intraday = []
            d_hit = next((i for i, b in enumerate(daily) if b.low <= entry), None)
            if d_hit is None or d_hit >= entry_wait_days:
                waited = min(len(daily), entry_wait_days)
                res.status = "EXPIRED" if len(daily) >= entry_wait_days else "WAITING_ENTRY"
                res.days_tracked = waited
                return res
            res.entry_time = daily[d_hit].time
            day_offset = d_hit + 1
            start_daily = daily[d_hit + 1:]
            # hari entry diperlakukan sebagai H0 dengan data harian
            b = daily[d_hit]
            start_intraday = [Bar(b.time, b.high, min(b.low, entry), b.close, b.open, b.volume)]
    else:
        res.entry_time = alert_time
        if after_close and daily:
            b = daily[0]
            start_intraday = [Bar(b.time, b.high, b.low, b.close, b.open, b.volume)]
            start_daily = daily[1:]

    # 2. H0: sisa hari entry
    candidates: list[tuple[int, int, int, int, date]] = []  # (day_idx, high, low, close, date)
    extra: dict[int, tuple[int | None, int | None]] = {}     # day_idx -> (open, volume), hanya untuk tampilan
    if start_intraday:
        h0 = max(b.high for b in start_intraday)
        l0 = min(b.low for b in start_intraday)
        c0 = start_intraday[-1].close
        d0 = start_intraday[0].time.date() if isinstance(start_intraday[0].time, datetime) else start_intraday[0].time
        res.h0_high = h0
        candidates.append((0, h0, l0, c0, d0))
        vols = [b.volume for b in start_intraday]
        extra[0] = (start_intraday[0].open, sum(vols) if vols and None not in vols else None)

    # 3. H1..H30
    for i, b in enumerate(start_daily[:track_days], start=1):
        candidates.append((i, b.high, b.low, b.close, b.time))
        extra[i] = (b.open, b.volume)
    res.days = [DayResult(i, d, h, l, c, *extra.get(i, (None, None))) for i, h, l, c, d in candidates]
    res.days_tracked = len(start_daily[:track_days])
    if not candidates:
        return res

    h1 = next((c for c in candidates if c[0] == 1), None)
    res.h1_high = h1[1] if h1 else None

    best = max(candidates, key=lambda c: (c[1], -c[0]))
    res.peak_high = best[1]
    res.max_gain_pct = _pct(best[1], entry)
    res.max_gain_day = best[0]
    res.max_drawdown_pct = min(0.0, _pct(min(c[2] for c in candidates), entry))
    res.last_price = candidates[-1][3]
    res.floating_pct = _pct(res.last_price, entry)

    hit_tp = next((c for c in candidates if c[1] >= tp), None)
    if hit_tp:
        res.status = "WIN"
        res.tp_hit_day = hit_tp[0]
    elif res.days_tracked >= track_days:
        res.status = "LOSE"
    _ = day_offset
    return res
