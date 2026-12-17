from datetime import datetime

from app.models import Channel
from app.parser import WIB
from app.userbot import build_action

NOW = datetime(2026, 12, 15, 9, 46, 40, tzinfo=WIB)
DSI = "[15/12/2026 09:46:30] Formula-based alert\nName: ARB HUNTER - SCANTRA\nNew: /PICO:133\nhttps://datasaham.id/fba/553636"


def test_track_dan_teruskan_dengan_header():
    ch = Channel(slug="bot-1", name="Ultrascan Alert", mode="track", forward_to="-1001", forward_header="Ultrascan Alert")
    act = build_action(ch, DSI, NOW)
    assert act.forward_text.startswith("Ultrascan Alert\n[15/12/2026")
    assert [s.stock for s in act.signals] == ["PICO"]


def test_forward_saja_tidak_disimpan():
    ch = Channel(slug="scantra", name="Scantra", mode="forward", forward_to="-1002", forward_header="Scantra - FULL ACCESS")
    act = build_action(ch, DSI, NOW)
    assert act.forward_text.startswith("Scantra - FULL ACCESS\n") and act.signals == []


def test_channel_manual_tanpa_forward():
    ch = Channel(slug="bot-2", name="Manual", mode="track", forward_to=None)
    act = build_action(ch, "Singnal Name: #BSJP\nStock: DEWI\nSignal Price: 298", NOW)
    assert act.forward_text is None and act.signals[0].stock == "DEWI"


def test_pesan_biasa_tetap_diteruskan_tidak_disimpan():
    ch = Channel(slug="bot-1", name="x", mode="track", forward_to="-1001", forward_header=None)
    act = build_action(ch, "#PREOPENING KOSONG", NOW)
    assert act.forward_text == "#PREOPENING KOSONG" and act.signals == []
