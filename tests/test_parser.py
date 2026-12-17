from datetime import datetime

from app.parser import WIB, parse_message

RECV = datetime(2026, 12, 15, 10, 0, tzinfo=WIB)


def test_formula_arb_tanpa_nomor_pakai_peta_link():
    msg = """Scantra - FULL ACCESS
[15/12/2026 09:46:30] Formula-based alert
Name: ARB HUNTER - SCANTRA
New: /PICO:133
https://datasaham.id/fba/553636"""
    [s] = parse_message(msg, RECV)
    assert s.signal_name == "ARB HUNTER 6"
    assert s.signal_family == "ARB HUNTER"
    assert s.stock == "PICO"
    assert s.entries[0].price == 133
    assert s.alert_time == datetime(2026, 12, 15, 9, 46, 30, tzinfo=WIB)


def test_formula_scalp_dengan_nomor():
    msg = """[14/12/2026 13:30:15] Formula-based alert
Name: SCALP 1 - SCANTRA
New: /PLAN:78
https://datasaham.id/fba/431965"""
    [s] = parse_message(msg, RECV)
    assert (s.signal_name, s.stock, s.entries[0].price) == ("SCALP 1", "PLAN", 78)


def test_formula_link_tidak_dikenal_tetap_nama_asli():
    msg = """[15/12/2026 10:22:30] Formula-based
alert
Name: ARB HUNTER - SCANTRA
New: /NEST:320
https://datasaham.id/fba/546887"""
    [s] = parse_message(msg, RECV)
    assert s.signal_name == "ARB HUNTER"
    assert s.stock == "NEST" and s.entries[0].price == 320


def test_formula_harga_ribuan_dan_banyak_emiten():
    msg = """[16/12/2026 09:49:00] Formula-based alert
Name: SCALP 2 - SCANTRA
New: /RATU:2,360 /BREN:2.880
https://datasaham.id/fba/546020"""
    out = parse_message(msg, RECV)
    assert [(s.stock, s.entries[0].price) for s in out] == [("RATU", 2360), ("BREN", 2880)]


def test_manual_bsjp_salah_ketik():
    msg = """Manual
Singnal Name: #BSJP
Stock: DEWI
Signal Price: 298"""
    [s] = parse_message(msg, RECV)
    assert (s.signal_name, s.signal_family, s.stock, s.entries[0].price) == ("BSJP", "BSJP", "DEWI", 298)
    assert s.alert_time == RECV


def test_manual_bow_bertahap():
    msg = """Singnal Name: #BOW
Stock: UNIQ
Buy 1 : 100
Buy 2 : 90
Buy 3 : 80"""
    [s] = parse_message(msg, RECV)
    assert s.signal_family == "BOW"
    assert [(e.level, e.price) for e in s.entries] == [(1, 100), (2, 90), (3, 80)]


def test_manual_bow_satu_level():
    [s] = parse_message("Signal Name: #BOW\nStock: uniq\nBuy 1 : 100", RECV)
    assert s.stock == "UNIQ" and len(s.entries) == 1


def test_swing_dengan_tp_sl():
    msg = "Signal Name: #Swing Trade\nStock: SGER\nSignal Price: 610\nTP: 635\nSL: 590"
    [s] = parse_message(msg, RECV)
    assert (s.signal_name, s.tp, s.sl) == ("SWING", 635, 590)


def test_bukan_sinyal():
    assert parse_message("#PREOPENING KOSONG", RECV) == []
    assert parse_message("Selamat pagi member", RECV) == []
    assert parse_message("", RECV) == []
