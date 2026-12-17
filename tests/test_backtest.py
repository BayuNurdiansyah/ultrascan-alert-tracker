import json
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import backtest as bt
from app.db import init_db, make_engine
from app.indicators import Candle
from app.models import Channel, Signal, SignalDay
from app.parser import WIB


def daily(closes, start=date(2026, 6, 1), vol=1000):
    out, d = [], start
    for c in closes:
        while d.weekday() >= 5:
            d += timedelta(days=1)
        out.append(Candle(datetime.combine(d, datetime.min.time(), tzinfo=WIB), c, c + 1, c - 1, c, vol))
        d += timedelta(days=1)
    return out


def test_kondisi_harian_hanya_sebelum_alert():
    c = daily([100 + i for i in range(80)])
    alert_day = c[70].time.date()
    f = bt.features(c, 175, datetime.combine(alert_day, datetime.min.time(), tzinfo=WIB).replace(hour=10))
    assert f["tren"] == "naik" and f["ma20"] == "atas" and f["jam"] == "10"
    # candle hari alert (170) tidak ikut: MA20 dari 20 candle sebelumnya = 150..169
    assert f["nilai"]["ma20"] == pytest.approx(159.5)
    assert bt.features(c[:50], 150, c[49].time + timedelta(days=1)) is None    # kurang dari 60 candle


@pytest.fixture
def s():
    eng = make_engine("sqlite:///:memory:")
    init_db(eng)
    with Session(eng) as session:
        yield session


def _sig(s, name, status, entry=100, tp_day=None, lows=(), feat=None, t=None):
    ch = s.scalar(select(Channel).where(Channel.slug == "bot-1"))
    fam = name.rsplit(" ", 1)[0] if name[-1].isdigit() else name
    t = t or datetime(2026, 11, 3, 9, 30, tzinfo=WIB) + timedelta(minutes=s.query(Signal).count())
    sig = Signal(channel_id=ch.id, group_key=f"x{s.query(Signal).count()}", signal_name=name, signal_family=fam,
                 stock="TEST", entry_price=entry, tp_price=102, alert_time=t, status=status,
                 tp_hit_day=tp_day, max_gain_pct=3.0 if status == "WIN" else -1.0,
                 bt_features=json.dumps(feat or {"ma20": "bawah", "tren": "naik", "mfi": "<30", "macd": "negatif"}))
    for i, lo in enumerate(lows):
        sig.days.append(SignalDay(day_index=i, trade_date=date(2026, 11, 3) + timedelta(days=i), high=lo + 3,
                                  low=lo, close=lo + 1))
    s.add(sig)
    return sig


def test_hasil_turun_dulu_hanya_sampai_hari_tp(s):
    w = _sig(s, "ARB HUNTER 1", "WIN", tp_day=2, lows=[98, 95, 99, 80])
    lo = _sig(s, "ARB HUNTER 1", "LOSE", lows=[97, 90, 93])
    s.commit()
    assert bt.outcome(w) == {"win": True, "hari": 3, "dd": -5.0, "gain": 3.0}      # 80 sesudah TP diabaikan
    assert bt.outcome(lo)["dd"] == -10.0 and bt.outcome(lo)["hari"] is None
    t = _sig(s, "ARB HUNTER 1", "TRACKING")
    assert bt.outcome(t) is None


def test_statistik_dan_hold():
    os = [{"win": True, "hari": h, "dd": d, "gain": 3} for h, d in [(1, -1), (3, -4), (4, -6), (2, -2)]] + \
         [{"win": False, "hari": None, "dd": -9, "gain": -2}]
    st = bt.stats(os)
    assert (st.n, st.win, st.winrate) == (5, 4, 80.0)
    assert st.hari_median == 2.5 and st.hold_pct == 50.0 and st.h1_pct == 25.0
    assert st.dd_median == -3.0 and st.dd_lose == -9 and not st.cukup


def test_pola_turun_ke_level_umum_kalau_sampel_kurang(s):
    cond = {"ma20": "bawah", "tren": "naik", "mfi": "<30", "macd": "negatif"}
    for i in range(5):        # 5 alert persis sama: belum cukup
        _sig(s, "ARB HUNTER 2", "WIN", tp_day=1, lows=[99, 99], feat=cond)
    for i in range(12):       # 12 alert lain dengan posisi MA20 sama, MFI beda
        _sig(s, "ARB HUNTER 2", "LOSE" if i % 3 else "WIN", tp_day=None if i % 3 else 0, lows=[97],
             feat=cond | {"mfi": "30-50"})
    s.commit()
    m = bt.match(bt.dataset(s), "ARB HUNTER 2", "ARB HUNTER", cond)
    assert m["dasar"] == "jenis sinyal dan posisi MA20 yang sama" and m["n"] == 17 and m["cukup"]
    assert m["winrate"] == round(9 / 17 * 100, 1)
    # alert sesudah waktu analisa tidak boleh ikut (tidak mengintip masa depan)
    m2 = bt.match(bt.dataset(s), "ARB HUNTER 2", "ARB HUNTER", cond, before=datetime(2026, 11, 1, tzinfo=WIB))
    assert m2["n"] == 0 and not m2["cukup"]


def test_breakdown_per_kondisi(s):
    _sig(s, "SCALP 1", "WIN", tp_day=0, lows=[99], feat={"ma20": "atas", "tren": "naik"})
    _sig(s, "SCALP 1", "LOSE", lows=[95], feat={"ma20": "bawah", "tren": "naik"})
    _sig(s, "SCALP 1", "WIN", tp_day=0, lows=[99], feat={"ma20": "bawah", "tren": "turun"})
    s.commit()
    b = bt.breakdown(bt.dataset(s), "ma20")
    assert [(x["key"], x["n"], x["winrate"]) for x in b] == [("atas", 1, 100.0), ("bawah", 2, 50.0)]


def test_hitung_kondisi_yang_belum_ada(s):
    sig = _sig(s, "SCALP 1", "WIN", tp_day=0, lows=[99])
    sig.bt_features = None
    sig.alert_time = daily([1] * 90)[85].time.replace(hour=10)
    s.commit()
    calls = []

    def fetch(stock, start, end):
        calls.append(stock)
        return daily([100 + (i % 7) for i in range(90)])

    assert bt.compute_missing(s, fetch=fetch) == (1, 0) and calls == ["TEST"]
    assert json.loads(sig.bt_features)["tren"] in ("naik", "turun")
    assert bt.compute_missing(s, fetch=fetch) == (0, 0)          # tidak diunduh ulang
