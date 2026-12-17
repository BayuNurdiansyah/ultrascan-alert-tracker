import csv
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import init_db, make_engine
from app.importer import import_csv
from app.models import Channel, Signal
from app.parser import WIB, parse_message
from app.prices import FakeSource
from app.service import ingest, refresh_signal
from app.tracker import Bar


@pytest.fixture
def s():
    eng = make_engine("sqlite:///:memory:")
    init_db(eng)
    with Session(eng) as session:
        yield session


def ch(s, slug):
    return s.scalar(select(Channel).where(Channel.slug == slug))


def days(start, rows):
    out, d = [], start
    for hi, lo, c in rows:
        d += timedelta(days=1)
        while d.weekday() >= 5:
            d += timedelta(days=1)
        out.append(Bar(d, hi, lo, c))
    return out


def test_ingest_formula_dan_duplikat(s):
    msg = "[15/12/2026 09:46:30] Formula-based alert\nName: ARB HUNTER - SCANTRA\nNew: /PICO:133\nhttps://datasaham.id/fba/553636"
    [p] = parse_message(msg, datetime.now(WIB))
    [sig] = ingest(s, ch(s, "bot-1"), p)
    assert sig.tp_price == 135 and sig.status == "TRACKING"
    assert ingest(s, ch(s, "bot-1"), p) == []


def test_ingest_bow_tiga_level(s):
    [p] = parse_message("Singnal Name: #BOW\nStock: UNIQ\nBuy 1 : 100\nBuy 2 : 90\nBuy 3 : 80",
                        datetime(2026, 12, 15, 10, tzinfo=WIB))
    rows = ingest(s, ch(s, "bot-2"), p)
    assert [(r.level, r.entry_price, r.status) for r in rows] == [
        (1, 100, "WAITING_ENTRY"), (2, 90, "WAITING_ENTRY"), (3, 80, "WAITING_ENTRY")]
    assert len({r.group_key for r in rows}) == 1


def test_refresh_win_tetap_dipantau_sampai_h30(s):
    [p] = parse_message("Signal Name: #BSJP\nStock: DEWI\nSignal Price: 298", datetime(2026, 11, 2, 18, tzinfo=WIB))
    [sig] = ingest(s, ch(s, "bot-2"), p)
    bars = days(date(2026, 11, 2), [(300, 295, 298), (306, 297, 304)] + [(310, 300, 305)] * 28)
    src = FakeSource(daily={"DEWI": bars})
    refresh_signal(s, sig, src, now=datetime(2026, 11, 5, 17, tzinfo=WIB))
    assert sig.status == "WIN" and sig.tp_hit_day == 1 and sig.closed_at is None  # alert malam: tampil H+2
    refresh_signal(s, sig, src, now=datetime(2026, 12, 20, 17, tzinfo=WIB))
    assert sig.days_tracked == 29 and sig.closed_at is not None and sig.peak_high == 310


def test_lose_tidak_diputuskan_saat_bursa_masih_buka(s):
    [p] = parse_message("Signal Name: #BSJP\nStock: KOTA\nSignal Price: 100", datetime(2026, 11, 2, 18, tzinfo=WIB))
    [sig] = ingest(s, ch(s, "bot-2"), p)
    bars = days(date(2026, 11, 2), [(101, 95, 99)] * 30)
    src = FakeSource(daily={"KOTA": bars})
    refresh_signal(s, sig, src, now=datetime.combine(bars[-1].time, datetime.min.time(), WIB).replace(hour=11))
    assert sig.status == "TRACKING" and sig.closed_at is None
    refresh_signal(s, sig, src, now=datetime.combine(bars[-1].time, datetime.min.time(), WIB).replace(hour=17))
    assert sig.status == "LOSE"


def test_lose_langsung_kalau_hari_ini_sudah_di_luar_30_hari(s):
    [p] = parse_message("Signal Name: #BSJP\nStock: PTSN\nSignal Price: 280", datetime(2026, 11, 5, 9, 20, tzinfo=WIB))
    [sig] = ingest(s, ch(s, "bot-2"), p)
    bars = days(date(2026, 11, 5), [(282, 270, 275)] * 30)   # 30 hari setelah alert, hari ke-30 = hari ini
    src = FakeSource(daily={"PTSN": bars})
    refresh_signal(s, sig, src, now=datetime.combine(bars[-1].time, datetime.min.time(), WIB).replace(hour=11))
    assert sig.status == "LOSE" and sig.closed_at is not None


def test_alert_1601_ada_intraday_sebelum_alert_tidak_lose_dini(s):
    from app.tracker import Bar as B
    alert = datetime(2026, 11, 5, 16, 1, tzinfo=WIB)
    [p] = parse_message("Signal Name: #SCALP 5\nStock: SMIL\nSignal Price: 424", alert)
    [sig] = ingest(s, ch(s, "bot-1"), p)
    bars = days(date(2026, 11, 5), [(426, 420, 422)] * 30)   # 30 hari setelah alert, terakhir = hari ini
    pagi = [B(datetime(2026, 11, 5, 10, 0, tzinfo=WIB), 426, 420, 422),
            B(datetime(2026, 11, 5, 16, 5, tzinfo=WIB), 430, 424, 425)]   # candle sesi penutupan
    src = FakeSource(daily={"SMIL": bars}, intraday={("SMIL", date(2026, 11, 5)): pagi})
    now = datetime.combine(bars[-1].time, datetime.min.time(), WIB)
    refresh_signal(s, sig, src, now=now.replace(hour=14))
    assert sig.status == "TRACKING" and sig.closed_at is None
    refresh_signal(s, sig, src, now=now.replace(hour=17))
    assert sig.status == "LOSE"


def test_import_csv_bersihkan_duplikat_dan_data_rusak(s, tmp_path):
    path = tmp_path / "lama.csv"
    head = ["No", "Tanggal Sinyal", "Jam (WIB)", "Channel", "Kode Saham", "Nama Sinyal", "Harga Entry (Rp)",
            "Max Gain (H1-H30) (%)", "Status", "Catatan"]
    rows = [
        [1, "16/12/2026", "09:47", "Bot 1", "ASLI", "ARB HUNTER 6", "181", "2.21%", "WIN", "URL: https://datasaham.id/fba/553636"],
        [2, "16/12/2026", "09:47", "Bot 1", "ASLI", "ARB HUNTER 6", "181", "2.21%", "WIN", "URL: https://datasaham.id/fba/553636"],
        [3, "06/12/2026", "16:31", "Bot 1", "ADRO", "BUY", "3", "86,900.00%", "WIN", "Telegram Alert (BUY)"],
        [4, "16/12/2026", "08:50", "Bot 2", "ASPR", "BSJP", "270", "5.93%", "WIN", "Manual Alert"],
        [5, "05/11/2026", "11:38", "Bot 3", "SGER", "Swing Trade", "610", "13.11%", "WIN", "Telegram Alert (Swing Trade)"],
    ]
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(head)
        w.writerows(rows)
    rep = import_csv(s, str(path))
    assert (rep.imported, rep.duplicate, len(rep.skipped)) == (3, 1, 1)
    assert s.scalar(select(func.count(Signal.id))) == 3
    swing = s.scalar(select(Signal).where(Signal.stock == "SGER"))
    assert swing.signal_family == "SWING" and swing.source == "migrasi"


def test_hari_alert_dibekukan_setelah_5_hari(s):
    from app.prices import FakeSource
    t = datetime(2026, 12, 15, 9, 46, 30, tzinfo=WIB)
    msg = "[15/12/2026 09:46:30] Formula-based alert\nName: SCALP 1 - SCANTRA\nNew: /PICO:133\nhttps://datasaham.id/fba/546018"
    [sig] = ingest(s, ch(s, "bot-1"), parse_message(msg, t)[0])
    one_min = [Bar(datetime(2026, 12, 15, 9, 46, tzinfo=WIB), 140, 130, 133),
               Bar(datetime(2026, 12, 15, 9, 50, tzinfo=WIB), 134, 132, 134)]
    src = FakeSource(intraday={("PICO", date(2026, 12, 15)): one_min})
    refresh_signal(s, sig, src, now=datetime(2026, 12, 15, 17, 0, tzinfo=WIB))
    assert sig.h0_high == 134 and sig.status == "TRACKING"     # 140 bisa sebelum 09:46:30
    # 7 hari kemudian Yahoo hanya punya candle 5 menit yang menelan 09:45-09:50 (high 140): hasil tidak boleh berubah
    five_min = [Bar(datetime(2026, 12, 15, 9, 45, tzinfo=WIB), 140, 130, 135)]
    src2 = FakeSource(intraday={("PICO", date(2026, 12, 15)): five_min})
    refresh_signal(s, sig, src2, now=datetime(2026, 12, 22, 17, 0, tzinfo=WIB))
    assert sig.h0_high == 134 and sig.status == "TRACKING"
    assert sig.entry_time.replace(tzinfo=None) == t.replace(tzinfo=None)


def test_sinyal_manual_dikirim_ulang_dianggap_duplikat(s):
    bow = "Singnal Name: #BOW\nStock: UNIQ\nBuy 1 : 100\nBuy 2 : 90\nBuy 3 : 80"
    c = ch(s, "bot-2")
    first = ingest(s, c, parse_message(bow, datetime(2026, 12, 17, 23, 50, tzinfo=WIB))[0])
    again = ingest(s, c, parse_message(bow, datetime(2026, 12, 18, 0, 15, tzinfo=WIB))[0])   # lewat tengah malam
    assert len(first) == 3 and again == []
    # hari bursa berikutnya (Senin) dengan harga sama = sinyal baru
    nxt = ingest(s, c, parse_message(bow, datetime(2026, 12, 21, 9, 5, tzinfo=WIB))[0])
    assert len(nxt) == 3
    # harga berbeda di hari yang sama = sinyal baru
    other = ingest(s, c, parse_message(bow.replace("Buy 1 : 100", "Buy 1 : 105"), datetime(2026, 12, 21, 10, 0, tzinfo=WIB))[0])
    assert [x.level for x in other] == [1, 2, 3]          # rencana BOW baru, semua level ikut
