"""Backtest pola alert: dari semua alert yang sudah selesai, berapa persen yang rebound ke target,
berapa hari sampai target, dan turun paling dalam berapa persen sebelum naik. Dikelompokkan per jenis
sinyal dan kondisi teknikal saat alert muncul.

Kondisi diambil dari candle HARIAN sebelum alert (MA20, MA60, MFI 14, MACD, volume) supaya data lama
ikut terpakai; candle intraday Yahoo hanya tersedia sekitar 60 hari.

  python -m app.backtest hitung      hitung kondisi untuk alert yang belum punya (termasuk data migrasi)
  python -m app.backtest ringkas     tampilkan ringkasan per jenis sinyal
"""
from __future__ import annotations

import json
import logging
import statistics
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.indicators import Candle, closed_before, snapshot
from app.models import Signal
from app.parser import WIB

log = logging.getLogger("backtest")

MIN_SAMPLE = 15          # di bawah ini dianggap belum cukup data
LOOKBACK = timedelta(days=150)

DIMENSIONS = {
    "ma20": ("Posisi terhadap MA20", {"atas": "Di atas MA20", "bawah": "Di bawah MA20"}),
    "tren": ("Tren MA20 vs MA60", {"naik": "Tren naik", "turun": "Tren turun"}),
    "mfi": ("MFI", {"<30": "MFI < 30", "30-50": "MFI 30-50", "50-70": "MFI 50-70", ">70": "MFI > 70"}),
    "macd": ("MACD", {"positif": "MACD di atas signal", "negatif": "MACD di bawah signal"}),
    "vol": ("Volume", {"tinggi": "Volume >= 1,5x rata-rata", "normal": "Volume normal"}),
    "jam": ("Jam alert", {}),
}


def _wib(t: datetime) -> datetime:
    return (t if t.tzinfo else t.replace(tzinfo=WIB)).astimezone(WIB)


# ---------- kondisi saat alert ----------
def features(daily: list[Candle], entry: int, alert_time: datetime) -> dict | None:
    """Kondisi teknikal harian tepat sebelum alert. None kalau data kurang untuk MA60."""
    candles = closed_before(daily, alert_time, "1d")
    if len(candles) < 60:
        return None
    sn = snapshot(candles, entry, "1d")
    if sn.ma_fast is None or sn.ma_slow is None:
        return None
    f = {
        "ma20": "atas" if entry >= sn.ma_fast else "bawah",
        "tren": "naik" if sn.ma_fast > sn.ma_slow else "turun",
        "mfi": None if sn.mfi is None else "<30" if sn.mfi < 30 else "30-50" if sn.mfi < 50
        else "50-70" if sn.mfi < 70 else ">70",
        "macd": None if not sn.macd else "positif" if sn.macd["hist"] > 0 else "negatif",
        "vol": None if sn.vol_ratio is None else "tinggi" if sn.vol_ratio >= 1.5 else "normal",
        "jam": f"{_wib(alert_time).hour:02d}",
        "nilai": {"ma20": round(sn.ma_fast, 2), "ma60": round(sn.ma_slow, 2),
                  "mfi": sn.mfi and round(sn.mfi, 1), "vol_ratio": sn.vol_ratio and round(sn.vol_ratio, 2)},
    }
    return f


# ---------- hasil tiap alert ----------
def outcome(sig: Signal) -> dict | None:
    """Hasil akhir alert. Hanya alert yang statusnya sudah pasti (WIN atau LOSE)."""
    if sig.status not in ("WIN", "LOSE"):
        return None
    days = sorted(sig.days, key=lambda d: d.day_index)
    if sig.status == "WIN":
        upto = [d for d in days if sig.tp_hit_day is None or d.day_index <= sig.tp_hit_day]
    else:
        upto = days
    lows = [d.low for d in upto]
    dd = round((min(lows) / sig.entry_price - 1) * 100, 2) if lows else sig.max_drawdown_pct
    return {"win": sig.status == "WIN",
            "hari": (sig.tp_hit_day + 1) if sig.status == "WIN" and sig.tp_hit_day is not None else None,
            "dd": min(dd, 0.0) if dd is not None else None,
            "gain": sig.max_gain_pct}


@dataclass
class Stats:
    n: int
    win: int
    winrate: float | None
    hari_median: float | None
    hari_p75: float | None
    hold_pct: float | None      # dari yang rebound, berapa persen butuh 3 hari atau lebih
    h1_pct: float | None        # dari yang rebound, berapa persen kena di hari alert
    dd_median: float | None     # turun terdalam sebelum naik (yang rebound)
    dd_lose: float | None       # turun terdalam untuk yang tidak rebound
    gain_median: float | None

    @property
    def cukup(self) -> bool:
        return self.n >= MIN_SAMPLE

    def to_dict(self) -> dict:
        return {k: getattr(self, k) for k in self.__dataclass_fields__} | {"cukup": self.cukup}


def _q(values: list[float], q: float) -> float | None:
    if not values:
        return None
    v = sorted(values)
    k = (len(v) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(v) - 1)
    return round(v[lo] + (v[hi] - v[lo]) * (k - lo), 2)


def stats(outcomes: list[dict]) -> Stats:
    n = len(outcomes)
    wins = [o for o in outcomes if o["win"]]
    hari = [o["hari"] for o in wins if o["hari"] is not None]
    dd_w = [o["dd"] for o in wins if o["dd"] is not None]
    dd_l = [o["dd"] for o in outcomes if not o["win"] and o["dd"] is not None]
    gains = [o["gain"] for o in outcomes if o["gain"] is not None]
    pct = lambda a, b: round(a / b * 100, 1) if b else None  # noqa: E731
    return Stats(n=n, win=len(wins), winrate=pct(len(wins), n),
                 hari_median=statistics.median(hari) if hari else None, hari_p75=_q(hari, .75),
                 hold_pct=pct(sum(1 for h in hari if h >= 3), len(hari)),
                 h1_pct=pct(sum(1 for h in hari if h == 1), len(hari)),
                 dd_median=_q(dd_w, .5), dd_lose=_q(dd_l, .5), gain_median=_q(gains, .5))


# ---------- data ----------
def dataset(s: Session) -> list[tuple[Signal, dict, dict]]:
    """(sinyal, kondisi, hasil) untuk semua alert level 1 yang sudah selesai dan punya kondisi."""
    out = []
    for sig in s.scalars(select(Signal).where(Signal.level == 1, Signal.status.in_(("WIN", "LOSE")),
                                              Signal.bt_features.is_not(None))):
        f = load_features(sig)
        o = outcome(sig)
        if f and o:
            out.append((sig, f, o))
    return out


def load_features(sig: Signal) -> dict | None:
    if not sig.bt_features:
        return None
    try:
        f = json.loads(sig.bt_features)
    except ValueError:
        return None
    return f or None


def match(rows: list[tuple[Signal, dict, dict]], name: str, family: str, f: dict,
          before: datetime | None = None) -> dict:
    """Cari pola serupa, dari yang paling spesifik ke paling umum, sampai sampelnya cukup."""
    if before is not None:
        rows = [r for r in rows if _wib(r[0].alert_time) < _wib(before)]
    levels = [
        ("jenis sinyal dan kondisi yang sama", lambda r: r[0].signal_name == name and all(
            r[1].get(k) == f.get(k) for k in ("ma20", "tren", "mfi", "macd"))),
        ("jenis sinyal, posisi MA20, tren, dan MFI yang sama", lambda r: r[0].signal_name == name and all(
            r[1].get(k) == f.get(k) for k in ("ma20", "tren", "mfi"))),
        ("jenis sinyal dan posisi MA20 yang sama", lambda r: r[0].signal_name == name
         and r[1].get("ma20") == f.get("ma20")),
        (f"keluarga {family}, posisi MA20 dan tren yang sama", lambda r: r[0].signal_family == family and all(
            r[1].get(k) == f.get(k) for k in ("ma20", "tren"))),
        ("jenis sinyal yang sama", lambda r: r[0].signal_name == name),
    ]
    last = None
    for label, cond in levels:
        st = stats([o for r in rows if cond(r) for o in [r[2]]])
        last = (label, st)
        if st.cukup:
            break
    label, st = last
    return {"dasar": label, **st.to_dict()}


def breakdown(rows: list[tuple[Signal, dict, dict]], dim: str, name: str | None = None) -> list[dict]:
    """Statistik per nilai satu kondisi (mis. per posisi MA20), untuk satu jenis sinyal atau semua."""
    groups: dict[str, list[dict]] = defaultdict(list)
    for sig, f, o in rows:
        if name and sig.signal_name != name:
            continue
        key = f.get(dim)
        if key is not None:
            groups[key].append(o)
    labels = DIMENSIONS[dim][1]
    order = list(labels) if labels else sorted(groups)
    return [{"key": k, "label": labels.get(k, f"Jam {k}:00"), **stats(groups[k]).to_dict()}
            for k in order if k in groups]


def per_signal(rows: list[tuple[Signal, dict, dict]]) -> list[dict]:
    groups: dict[str, list[dict]] = defaultdict(list)
    fam: dict[str, str] = {}
    for sig, _, o in rows:
        groups[sig.signal_name].append(o)
        fam[sig.signal_name] = sig.signal_family
    out = [{"nama": k, "family": fam[k], **stats(v).to_dict()} for k, v in groups.items()]
    return sorted(out, key=lambda x: (x["family"], x["nama"]))


# ---------- hitung kondisi untuk data yang belum punya ----------
def fetch_daily(stock: str, start: date, end: date) -> list[Candle]:
    import yfinance as yf
    df = yf.download(f"{stock}.JK", start=start, end=end + timedelta(days=1), interval="1d",
                     progress=False, auto_adjust=False)
    if df is None or df.empty:
        return []
    if hasattr(df.columns, "levels"):
        df = df.droplevel(1, axis=1)
    out = []
    for ts, row in df.iterrows():
        if row.isna()[["Open", "High", "Low", "Close"]].any():
            continue
        t = ts.to_pydatetime()
        t = t.astimezone(WIB) if t.tzinfo else t.replace(tzinfo=WIB)
        out.append(Candle(t, float(row["Open"]), float(row["High"]), float(row["Low"]), float(row["Close"]),
                          float(row["Volume"] or 0)))
    return out


def compute_missing(s: Session, fetch=fetch_daily, limit: int | None = None) -> tuple[int, int]:
    """Isi kondisi harian untuk semua sinyal yang belum punya. Satu unduhan per emiten."""
    sigs = list(s.scalars(select(Signal).where(Signal.bt_features.is_(None)).order_by(Signal.stock)))
    if limit:
        sigs = sigs[:limit]
    by_stock: dict[str, list[Signal]] = defaultdict(list)
    for sig in sigs:
        by_stock[sig.stock].append(sig)
    ok = skipped = 0
    for stock, rows in by_stock.items():
        times = [_wib(r.alert_time) for r in rows]
        try:
            daily = fetch(stock, (min(times) - LOOKBACK).date(), max(times).date())
        except Exception as e:
            log.warning("Gagal ambil data %s: %s", stock, e)
            continue
        for sig in rows:
            f = features(daily, sig.entry_price, _wib(sig.alert_time))
            # "{}" menandai sudah dicoba tapi data tidak cukup, supaya tidak diunduh ulang terus
            sig.bt_features = json.dumps(f) if f else "{}"
            ok += bool(f)
            skipped += not f
        s.commit()
    return ok, skipped


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    from app.db import SessionLocal, init_db
    init_db()
    cmd = (sys.argv[1:] or ["help"])[0]
    with SessionLocal() as s:
        if cmd == "hitung":
            ok, skip = compute_missing(s)
            print(f"Kondisi dihitung: {ok}, data kurang: {skip}")
        elif cmd == "ringkas":
            rows = dataset(s)
            print(f"{len(rows)} alert selesai dengan kondisi lengkap\n")
            print(f"{'Jenis':16} {'n':>4} {'Win':>6} {'Hari':>5} {'Hold>=3':>8} {'DD':>7}")
            for r in per_signal(rows):
                print(f"{r['nama']:16} {r['n']:>4} {r['winrate'] or 0:>5}% {r['hari_median'] or '-':>5} "
                      f"{r['hold_pct'] or 0:>7}% {r['dd_median'] or 0:>6}%")
        else:
            print(__doc__)
