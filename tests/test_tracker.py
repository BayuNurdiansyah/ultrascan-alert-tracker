from datetime import date, datetime, timedelta

from app.parser import WIB
from app.tracker import Bar, tick_size, tp_price, track

ALERT = datetime(2026, 12, 15, 9, 46, tzinfo=WIB)


def intraday(rows):
    """rows: (jam, menit, high, low, close)"""
    return [Bar(datetime(2026, 12, 15, h, m, tzinfo=WIB), hi, lo, c) for h, m, hi, lo, c in rows]


def daily(rows, start=date(2026, 12, 16)):
    return [Bar(start + timedelta(days=i), hi, lo, c) for i, (hi, lo, c) in enumerate(rows)]


def test_fraksi_dan_tp():
    assert tick_size(133) == 1 and tick_size(320) == 2 and tick_size(2360) == 10 and tick_size(6125) == 25
    assert tp_price(133, 1.5) == 135      # 134.995 -> 135
    assert tp_price(2360, 1.5) == 2400    # 2395.4 -> 2400 (fraksi 10)
    assert tp_price(298, 1.5) == 304      # 302.47 -> 304 (fraksi 2)


def test_h0_hanya_setelah_jam_alert():
    bars = intraday([(9, 0, 150, 140, 145), (9, 46, 134, 132, 133), (10, 30, 136, 133, 135)])
    r = track(133, ALERT, 1.5, bars, [])
    assert r.h0_high == 136              # 150 sebelum alert diabaikan
    assert r.status == "WIN" and r.tp_hit_day == 0


def test_win_di_h3_dan_drawdown():
    r = track(100, ALERT, 1.5, intraday([(10, 0, 100, 98, 99)]),
              daily([(100, 95, 96), (99, 94, 98), (104, 99, 103)]))
    assert r.status == "WIN" and r.tp_hit_day == 3
    assert r.max_gain_pct == 4.0 and r.max_gain_day == 3
    assert r.max_drawdown_pct == -6.0
    assert r.floating_pct == 3.0


def test_lose_hanya_setelah_h30():
    flat = [(101, 95, 98)] * 29
    r29 = track(100, ALERT, 1.5, [], daily(flat))
    assert r29.status == "TRACKING"     # belum 30 hari, belum LOSE walau sempat turun
    r30 = track(100, ALERT, 1.5, [], daily(flat + [(101, 97, 99)]))
    assert r30.status == "LOSE" and r30.days_tracked == 30


def test_bow_menunggu_entry():
    # Buy 3 di 80, harga belum pernah turun ke 80
    r = track(80, ALERT, 1.5, intraday([(10, 0, 100, 90, 95)]), daily([(98, 85, 90)]), wait_entry=True)
    assert r.status == "WAITING_ENTRY" and r.peak_high is None


def test_bow_entry_di_hari_kedua_lalu_win():
    r = track(90, ALERT, 1.5, intraday([(10, 0, 100, 95, 96)]),
              daily([(96, 92, 93), (93, 89, 91), (95, 90, 94)]), wait_entry=True)
    assert r.entry_time == date(2026, 12, 17)
    assert r.status == "WIN"
    assert r.days[0].day_index == 0 and r.days[0].trade_date == date(2026, 12, 17)


def test_alert_malam_hari_berikutnya_jadi_h1():
    malam = datetime(2026, 12, 1, 21, 5, tzinfo=WIB)
    r = track(155, malam, 1.5, [], daily([(162, 150, 160), (165, 158, 163)], start=date(2026, 12, 2)))
    assert r.days[0].day_index == 0 and r.days[0].trade_date == date(2026, 12, 2)
    assert r.max_gain_day == 1   # tampil H+2


def test_bow_kadaluarsa():
    r = track(80, ALERT, 1.5, [], daily([(98, 85, 90)] * 5), wait_entry=True, entry_wait_days=5)
    assert r.status == "EXPIRED"


def test_tp_tersimpan_tidak_dibulatkan_ulang():
    # 418 -> TP 426. Dari persen 1,9139% bisa jadi 426,0000001 lalu dibulatkan ke 428 (bug lama)
    r = track(418, ALERT, None, [], daily([(426, 418, 420)]), tp=426)
    assert r.status == "WIN" and r.tp_price == 426


def test_candle_5_menit_yang_memuat_jam_alert_ikut_dihitung():
    # Data lama hanya punya candle 5 menit: close-only akan membuang kenaikan asli setelah alert
    alert = datetime(2026, 12, 15, 9, 26, tzinfo=WIB)
    bars = intraday([(9, 20, 430, 425, 426), (9, 25, 424, 421, 422), (9, 30, 423, 420, 421)])
    r = track(424, alert, 1.5, bars, [])
    assert r.h0_high == 424          # candle 09:25 memuat 09:26, candle 09:20 tetap diabaikan


def test_candle_1_menit_saham_sepi_tetap_dianggap_1_menit():
    alert = datetime(2026, 12, 15, 9, 0, 25, tzinfo=WIB)
    bars = intraday([(9, 0, 100, 94, 96), (9, 7, 96, 95, 95)])    # jarak 7 menit, bukan kelipatan 5
    assert track(95, alert, 1.5, bars, []).h0_high == 96


def test_contoh_client_detik_setelah_alert():
    # Alert 09:00:25 di 95. High 100 di 09:00:11 terjadi sebelum alert, tidak dihitung.
    alert = datetime(2026, 12, 15, 9, 0, 25, tzinfo=WIB)
    bars = intraday([(9, 0, 100, 94, 96), (9, 1, 96, 95, 95)])   # TP 95 = 97
    r = track(95, alert, 1.5, bars, [])
    assert r.h0_high == 96 and r.status == "TRACKING"     # 100 sebelum alert tidak membuat WIN
    # Candle yang mulai tepat di jam alert dihitung penuh
    r2 = track(95, datetime(2026, 12, 15, 9, 1, tzinfo=WIB), 1.5, bars, [])
    assert r2.h0_high == 96
    # Kalau sesudah alert benar-benar naik ke TP, langsung WIN
    r3 = track(95, alert, 1.5, intraday([(9, 0, 100, 94, 97)]), [])
    assert r3.status == "WIN" and r3.tp_hit_day == 0
