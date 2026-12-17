from datetime import date, datetime, timedelta

import pytest
from sqlalchemy.orm import Session

from app import screener as sc
from app.db import init_db, make_engine
from app.indicators import Candle
from app.parser import WIB

CR = sc.DEFAULT_CRITERIA


def mk(rows, start=date(2026, 6, 1)):
    """rows: (open, high, low, close, volume)"""
    out, d = [], start
    for o, h, lo, c, v in rows:
        while d.weekday() >= 5:
            d += timedelta(days=1)
        out.append(Candle(datetime.combine(d, datetime.min.time(), tzinfo=WIB), o, h, lo, c, v))
        d += timedelta(days=1)
    return out


def flat(n, price=1000, vol=1_000_000, step=0.0):
    return [(price + i * step, price + i * step + 5, price + i * step - 5, price + i * step, vol) for i in range(n)]


def test_saham_sepi_dan_murah_dilewati():
    sepi = mk(flat(80, price=1000, vol=1000))          # nilai transaksi ~1 juta/hari
    assert sc.evaluate("SEPI", sepi, CR) == {}
    murah = mk(flat(80, price=40, vol=10**9))
    assert sc.evaluate("GOCA", murah, CR) == {}


def test_breakout_dekat_high_dengan_volume():
    rows = flat(79, price=1000, step=2)                  # naik pelan, high terakhir ~1163
    last_close = rows[-1][3] + 3
    rows.append((last_close - 5, last_close + 2, last_close - 6, last_close, 3_000_000))
    h = sc.evaluate("UPUP", mk(rows), CR)
    assert "breakout" in h and "volume 3,0x" in h["breakout"].detail
    assert "volume" in h                                  # 3x rata-rata dan naik


def test_volume_turun_tidak_masuk_kalau_harus_naik():
    rows = flat(79)
    rows.append((1000, 1001, 980, 985, 5_000_000))
    assert "volume" not in sc.evaluate("DROP", mk(rows), CR)


def test_golden_cross_baru_terjadi():
    rows = [(p, p + 5, p - 5, p, 1_000_000) for p in [1200 - i * 4 for i in range(70)]]   # turun: MA20 < MA60
    rows += [(p, p + 5, p - 5, p, 1_000_000) for p in [930 + i * 25 for i in range(30)]]  # naik tajam
    c = mk(rows)
    hits = [sc.evaluate("GOLD", c[:k], CR).get("golden") for k in range(60, len(c) + 1)]
    first = next(i for i, x in enumerate(hits) if x)
    assert "hari ini" in hits[first].detail
    assert hits[first + 3] is None                       # lewat 3 hari sudah tidak masuk


def test_pullback_ke_ma20_dalam_tren_naik():
    rows = [(p, p + 5, p - 5, p, 1_000_000) for p in [1000 + i * 6 for i in range(75)]]  # tren naik
    top = rows[-1][3]
    for p in [top - 20, top - 45, top - 60]:            # turun mendekati MA20 (~ top - 60)
        rows.append((p + 5, p + 8, p - 3, p, 900_000))
    h = sc.evaluate("PULL", mk(rows), CR)
    assert "pullback" in h and "dari MA20" in h["pullback"].detail


def test_oversold_berbalik():
    rows = flat(60)
    for i in range(6):                                   # turun beruntun: MFI jatuh
        p = 1000 - (i + 1) * 30
        rows.append((p + 10, p + 12, p - 5, p, 1_200_000))
    p = rows[-1][3] + 25
    rows.append((p - 20, p + 3, p - 22, p, 1_500_000))   # hari ini naik
    h = sc.evaluate("OVER", mk(rows), CR)
    assert "oversold" in h and h["oversold"].detail.startswith("MFI naik dari")


def test_kode_dari_teks_tempelan():
    assert sc.parse_codes("BBRI, bbca\nTLKM;goto  ABCDE X1 BBRI") == ["BBCA", "BBRI", "GOTO", "TLKM"]


@pytest.fixture
def s():
    eng = make_engine("sqlite:///:memory:")
    init_db(eng)
    with Session(eng) as session:
        yield session


def test_jalan_simpan_hasil_dan_kriteria(s):
    sc.save_universe(s, ["UPUP", "SUSP"])
    rows = flat(79, price=1000, step=2)
    rows.append((rows[-1][3], rows[-1][3] + 6, rows[-1][3] - 2, rows[-1][3] + 3, 3_000_000))
    fresh = mk(rows)
    stale = mk(rows)[:-3]                                # saham suspend: candle terakhir lebih lama
    r = sc.run(s, fetch=lambda codes: {"UPUP": fresh, "SUSP": stale}, pause=0)
    assert r["tanggal"] == fresh[-1].time.date().isoformat() and r["dipindai"] == 2
    assert [h["stock"] for h in r["hasil"]["breakout"]] == ["UPUP"]
    assert sc.last_result(s)["hasil"]["breakout"][0]["stock"] == "UPUP"
    cr = sc.criteria(s)
    cr["breakout"]["aktif"] = False
    sc.save_criteria(s, cr)
    r = sc.run(s, fetch=lambda codes: {"UPUP": fresh}, pause=0)
    assert r["hasil"]["breakout"] == [] and sc.criteria(s)["volume"]["vol_x"] == 2.0
