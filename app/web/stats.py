"""Angka-angka dashboard. Semua dihitung dari tabel signals, sesuai filter yang dipilih."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Channel, Signal

WIB = ZoneInfo("Asia/Jakarta")
HARI = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat"]
JAM = list(range(9, 16))


@dataclass
class Filter:
    period: str = "semua"          # semua | hari-ini | kemarin | 7 | 30 | custom
    start: date | None = None
    end: date | None = None
    status: str = ""               # "" | WIN | LOSE | TRACKING | WAITING_ENTRY
    stock: str = ""
    signal: str = ""
    sort: str = "waktu"            # waktu | floating | gain
    order: str = "desc"
    page: int = 1

    def range(self, today: date) -> tuple[date | None, date | None]:
        if self.period == "hari-ini":
            return today, today
        if self.period == "kemarin":
            d = today - timedelta(days=1)
            while d.weekday() >= 5:
                d -= timedelta(days=1)
            return d, d
        if self.period in ("7", "30"):
            return today - timedelta(days=int(self.period) - 1), today
        if self.period == "custom":
            return self.start, self.end
        return None, None


def local(t: datetime) -> datetime:
    return (t if t.tzinfo else t.replace(tzinfo=WIB)).astimezone(WIB)


def query_signals(s: Session, channel: Channel, f: Filter, visible_before: datetime | None = None,
                  today: date | None = None) -> list[Signal]:
    """visible_before: untuk pengunjung umum, sinyal baru tampil setelah delay."""
    q = select(Signal).where(Signal.channel_id == channel.id)
    if visible_before is not None:
        q = q.where(Signal.alert_time <= visible_before)
    if f.status:
        q = q.where(Signal.status == f.status)
    if f.stock:
        q = q.where(Signal.stock == f.stock.upper().strip())
    if f.signal:
        q = q.where(Signal.signal_name == f.signal)
    rows = list(s.scalars(q))
    start, end = f.range(today or datetime.now(WIB).date())
    if start:
        rows = [r for r in rows if start <= local(r.alert_time).date() <= (end or start)]
    return rows


def sort_rows(rows: list[Signal], f: Filter) -> list[Signal]:
    rev = f.order != "asc"
    if f.sort == "floating":
        return sorted(rows, key=lambda r: (r.floating_pct is not None, r.floating_pct or 0), reverse=rev)
    if f.sort == "gain":
        return sorted(rows, key=lambda r: (r.max_gain_pct is not None, r.max_gain_pct or 0), reverse=rev)
    return sorted(rows, key=lambda r: (r.alert_time, r.level), reverse=rev)


@dataclass
class Summary:
    total: int = 0
    tracking: int = 0
    win: int = 0
    lose: int = 0
    waiting: int = 0
    win_rate: float | None = None
    avg_gain: float | None = None
    spark_total: list[int] = field(default_factory=list)
    spark_win: list[int] = field(default_factory=list)
    spark_winrate: list[float] = field(default_factory=list)
    spark_tracking: list[int] = field(default_factory=list)
    spark_gain: list[float] = field(default_factory=list)


def summary(rows: list[Signal], today: date, days: int = 14) -> Summary:
    c = Counter(r.status for r in rows)
    sm = Summary(total=len(rows), tracking=c["TRACKING"], win=c["WIN"], lose=c["LOSE"], waiting=c["WAITING_ENTRY"])
    closed = sm.win + sm.lose
    sm.win_rate = round(sm.win / closed * 100, 1) if closed else None
    gains = [r.max_gain_pct for r in rows if r.max_gain_pct is not None]
    sm.avg_gain = round(sum(gains) / len(gains), 2) if gains else None

    # sparkline 14 hari bursa terakhir
    d, dates = today, []
    while len(dates) < days:
        if d.weekday() < 5:
            dates.append(d)
        d -= timedelta(days=1)
    dates.reverse()
    by_day = defaultdict(list)
    for r in rows:
        by_day[local(r.alert_time).date()].append(r)
    for d in dates:
        rs = by_day.get(d, [])
        w = sum(1 for r in rs if r.status == "WIN")
        lo = sum(1 for r in rs if r.status == "LOSE")
        sm.spark_total.append(len(rs))
        sm.spark_win.append(w)
        sm.spark_tracking.append(sum(1 for r in rs if r.status == "TRACKING"))
        g = [r.max_gain_pct for r in rs if r.max_gain_pct is not None]
        sm.spark_gain.append(round(sum(g) / len(g), 2) if g else 0.0)
        sm.spark_winrate.append(round(w / (w + lo) * 100, 1) if w + lo else 100.0 if w else 0.0)
    return sm


@dataclass
class Analysis:
    per_hour: list[int]
    top_hours: list[tuple[str, int]]
    hit_h1: int
    hit_h1_pct: float | None
    hour_winrate: list[dict]
    repeats: list[dict]
    per_day: list[int]
    top_day: str | None
    day_win: list[int]
    day_lose: list[int]
    per_signal: list[dict]


def analysis(rows: list[Signal]) -> Analysis:
    rows = [r for r in rows if r.level == 1 or r.status != "WAITING_ENTRY"]
    per_hour = [0] * len(JAM)
    win_h, tot_h = [0] * len(JAM), [0] * len(JAM)
    per_day, day_win, day_lose = [0] * 5, [0] * 5, [0] * 5
    for r in rows:
        t = local(r.alert_time)
        if 9 <= t.hour <= 15:
            i = t.hour - 9
            per_hour[i] += 1
            if r.status in ("WIN", "LOSE"):
                tot_h[i] += 1
                win_h[i] += r.status == "WIN"
        if t.weekday() < 5:
            per_day[t.weekday()] += 1
            day_win[t.weekday()] += r.status == "WIN"
            day_lose[t.weekday()] += r.status == "LOSE"

    ranked = sorted(((f"{JAM[i]:02d}:00", n) for i, n in enumerate(per_hour) if n), key=lambda x: -x[1])[:3]
    hit = sum(1 for r in rows if r.tp_hit_day == 0)
    counted = [r for r in rows if r.peak_high is not None]
    hour_wr = [{"jam": f"{JAM[i]:02d}:00", "win": win_h[i], "total": tot_h[i],
                "pct": round(win_h[i] / tot_h[i] * 100) if tot_h[i] else None} for i in range(len(JAM))]

    rep = defaultdict(list)
    for r in rows:
        rep[(r.stock, local(r.alert_time).date())].append(local(r.alert_time).strftime("%H:%M"))
    repeats = sorted(({"stock": k[0], "date": k[1], "times": sorted(set(v)), "n": len(set(v))}
                      for k, v in rep.items() if len(set(v)) > 1), key=lambda x: (x["date"], x["n"]), reverse=True)

    sig = defaultdict(lambda: {"total": 0, "win": 0, "lose": 0, "gains": []})
    for r in rows:
        g = sig[r.signal_name]
        g["total"] += 1
        g["win"] += r.status == "WIN"
        g["lose"] += r.status == "LOSE"
        if r.max_gain_pct is not None:
            g["gains"].append(r.max_gain_pct)
    per_signal = sorted(({"name": k, "total": v["total"], "win": v["win"], "lose": v["lose"],
                          "winrate": round(v["win"] / (v["win"] + v["lose"]) * 100, 1) if v["win"] + v["lose"] else None,
                          "avg_gain": round(sum(v["gains"]) / len(v["gains"]), 2) if v["gains"] else None}
                         for k, v in sig.items()), key=lambda x: -x["total"])

    return Analysis(per_hour, ranked, hit, round(hit / len(counted) * 100, 1) if counted else None, hour_wr,
                    repeats[:30], per_day, HARI[per_day.index(max(per_day))] if any(per_day) else None,
                    day_win, day_lose, per_signal)
