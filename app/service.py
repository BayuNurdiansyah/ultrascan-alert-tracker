"""Penghubung parser, tracker, dan database."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Channel, Signal, SignalDay, SignalProfile
from app.parser import ParsedSignal
from app.prices import PriceSource
from app.tracker import Bar, tp_price, track

WIB = ZoneInfo("Asia/Jakarta")
MARKET_CLOSE = time(16, 15)
FREEZE_AFTER_DAYS = 5


def profile_for(s: Session, family: str, name: str) -> SignalProfile:
    p = s.scalar(select(SignalProfile).where(SignalProfile.family == family, SignalProfile.name == name))
    return p or s.scalar(select(SignalProfile).where(SignalProfile.family == family, SignalProfile.name.is_(None))) \
        or s.scalar(select(SignalProfile).where(SignalProfile.family == "LAINNYA"))


def session_day(t: datetime) -> date:
    """Hari bursa yang dituju sebuah alert: jam 16:00 ke atas atau akhir pekan ikut hari bursa berikutnya."""
    t = (t if t.tzinfo else t.replace(tzinfo=WIB)).astimezone(WIB)
    d = t.date()
    if t.hour >= 16 or d.weekday() >= 5:
        d += timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def _manual_duplicate(s: Session, channel: Channel, parsed: ParsedSignal, level: int, price: int) -> bool:
    """Format manual tidak punya jam di teksnya, jadi pesan yang sama dikirim ulang dianggap duplikat
    kalau saham, jenis, level, dan harga sama untuk hari bursa yang sama."""
    day = session_day(parsed.alert_time)
    lo = datetime.combine(day - timedelta(days=4), time(0, 0), WIB)
    hi = datetime.combine(day + timedelta(days=1), time(0, 0), WIB)
    rows = s.scalars(select(Signal.alert_time).where(
        Signal.channel_id == channel.id, Signal.stock == parsed.stock, Signal.signal_name == parsed.signal_name,
        Signal.level == level, Signal.entry_price == price, Signal.alert_time >= lo, Signal.alert_time < hi))
    return any(session_day(t) == day for t in rows)


def ingest(s: Session, channel: Channel, parsed: ParsedSignal, *, source: str = "telegram",
           tg_message_id: int | None = None) -> list[Signal]:
    """Simpan sinyal hasil parser. Duplikat (channel, emiten, signal, jam, level) diabaikan."""
    prof = profile_for(s, parsed.signal_family, parsed.signal_name)
    group_key = f"{channel.slug}:{parsed.stock}:{parsed.signal_name}:{parsed.alert_time:%Y%m%d%H%M%S}"
    created = []
    # Pesan manual yang SEMUA levelnya sudah ada di hari bursa yang sama = kiriman ulang, lewati seluruhnya
    if parsed.source_format == "manual" and parsed.entries and all(
            _manual_duplicate(s, channel, parsed, e.level, e.price) for e in parsed.entries):
        return created
    for e in parsed.entries:
        exists = s.scalar(select(Signal.id).where(
            Signal.channel_id == channel.id, Signal.stock == parsed.stock, Signal.signal_name == parsed.signal_name,
            Signal.alert_time == parsed.alert_time, Signal.level == e.level))
        if exists:
            continue
        sig = Signal(
            channel=channel, group_key=group_key, signal_name=parsed.signal_name,
            signal_family=parsed.signal_family, stock=parsed.stock, level=e.level, entry_price=e.price,
            tp_price=parsed.tp or tp_price(e.price, prof.tp_pct), sl_price=parsed.sl,
            alert_time=parsed.alert_time, url=parsed.url, source=source, tg_message_id=tg_message_id,
            raw_text=(parsed.raw or None) if source == "telegram" else None,
            status="WAITING_ENTRY" if parsed.signal_family == "BOW" else "TRACKING",
        )
        s.add(sig)
        created.append(sig)
    s.flush()
    return created


def refresh_signal(s: Session, sig: Signal, prices: PriceSource, now: datetime | None = None,
                   freeze: bool = True) -> Signal:
    """Hitung ulang satu sinyal dari data harga terbaru."""
    # WIN tetap dipantau sampai H30 supaya peak high dan max gain lengkap
    if sig.closed_at is not None:
        return sig
    now = now or datetime.now(WIB)
    prof = profile_for(s, sig.signal_family, sig.signal_name)
    alert_t = sig.alert_time if sig.alert_time.tzinfo else sig.alert_time.replace(tzinfo=WIB)
    alert_day = alert_t.astimezone(WIB).date()

    # Hari alert dibekukan setelah 5 hari: Yahoo hanya menyimpan candle 1 menit sekitar 7 hari, sesudahnya
    # 5 menit. Hitung ulang dengan candle 5 menit bisa menggeser hasil, jadi pakai ringkasan yang sudah tersimpan.
    day0 = next((d for d in sig.days if d.day_index == 0 and d.trade_date == alert_day), None)
    frozen = freeze and day0 is not None and (now.date() - alert_day).days >= FREEZE_AFTER_DAYS
    if frozen:
        intraday = [Bar(alert_t, day0.high, day0.low, day0.close, day0.open, day0.volume)]
    else:
        intraday = prices.intraday(sig.stock, alert_day)
    daily = [b for b in prices.daily(sig.stock, alert_day, now.date()) if b.time > alert_day]
    market_open_today = bool(daily) and daily[-1].time == now.date() and now.time() < MARKET_CLOSE

    # Sama dengan web lama: hari alert dihitung H1, total 30 hari termasuk hari alert.
    # Alert malam/akhir pekan: hari bursa berikutnya jadi H1, jendelanya ikut bergeser 1 hari.
    follow_days = prof.track_days - 1
    after_close = alert_t.hour * 60 + alert_t.minute >= 16 * 60 or alert_t.weekday() >= 5
    window_bars = follow_days + (1 if after_close else 0)
    # Candle hari ini hanya "belum final" kalau masih di dalam jendela 30 hari
    market_open_today = market_open_today and len(daily) <= window_bars
    r = track(sig.entry_price, alert_t, None, intraday, daily, track_days=follow_days, tp=sig.tp_price,
              wait_entry=sig.signal_family == "BOW", entry_wait_days=prof.entry_wait_days, post_alert=frozen)

    # Hari ini belum tutup: jangan putuskan LOSE/EXPIRED dari candle yang belum final
    if market_open_today and r.status in ("LOSE", "EXPIRED"):
        r.status = "TRACKING" if r.status == "LOSE" else "WAITING_ENTRY"

    sig.status = r.status
    if frozen and sig.entry_time is not None:
        pass                                   # jam entry asli tetap dipakai
    elif isinstance(r.entry_time, datetime):
        sig.entry_time = r.entry_time
    elif isinstance(r.entry_time, date):
        sig.entry_time = datetime.combine(r.entry_time, time(9, 0), WIB)
    for f in ("h0_high", "h1_high", "peak_high", "max_gain_pct", "max_gain_day", "max_drawdown_pct",
              "tp_hit_day", "days_tracked", "last_price", "floating_pct"):
        setattr(sig, f, getattr(r, f))
    finished = r.status in ("LOSE", "EXPIRED") or (r.days_tracked >= follow_days and not market_open_today)
    if finished and sig.closed_at is None:
        sig.closed_at = now.date()

    sig.days.clear()
    s.flush()
    for d in r.days:
        sig.days.append(SignalDay(day_index=d.day_index, trade_date=d.trade_date, high=d.high, low=d.low,
                                  close=d.close, open=d.open, volume=d.volume))
    s.flush()
    return sig
