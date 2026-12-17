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


def test_samaran_tulis_ulang_tanpa_jejak_sumber():
    ch = Channel(slug="bot-1", name="x", mode="track", forward_to="-1001", forward_header=None, forward_style="samaran")
    act = build_action(ch, DSI + "\u200b", NOW)
    f = act.forward_text
    assert "datasaham" not in f and "Formula" not in f and "/PICO" not in f and "SCANTRA" not in f
    assert "\u200b" not in f
    assert "ARB HUNTER 6" in f and "PICO  133" in f and "Target 135 (+1.5%)" in f and "15 Des 09:46 WIB" in f
    assert [s.stock for s in act.signals] == ["PICO"]


def test_samaran_pesan_non_alert_tidak_diteruskan():
    ch = Channel(slug="scantra", name="x", mode="forward", forward_to="-1002", forward_style="samaran")
    act = build_action(ch, "#PREOPENING KOSONG", NOW)
    assert act.forward_text is None and act.signals == []


def test_samaran_forward_only_tidak_disimpan_dan_bow_bertingkat():
    ch = Channel(slug="scantra", name="x", mode="forward", forward_to="-1002", forward_header="SCANTRA", forward_style="samaran")
    act = build_action(ch, "Singnal Name: #BOW\nStock: UNIQ\nBuy 1 : 100\nBuy 2 : 90\nBuy 3 : 80", NOW)
    assert act.signals == []
    assert act.forward_text.startswith("SCANTRA\n") and "Buy 2  90" in act.forward_text


def test_samaran_banyak_emiten_satu_pesan():
    ch = Channel(slug="bot-1", name="x", mode="track", forward_to="-1001", forward_style="samaran")
    act = build_action(ch, DSI.replace("/PICO:133", "/PICO:133, /BUMI:1.250"), NOW)
    assert "PICO  133" in act.forward_text and "BUMI  1.250" in act.forward_text


def test_sumber_dan_tujuan_tidak_boleh_sama(monkeypatch):
    import pytest
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    import app.userbot as ub
    from app.db import init_db
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    init_db(eng)
    SL = sessionmaker(bind=eng)
    monkeypatch.setattr(ub, "SessionLocal", SL)
    monkeypatch.setattr(ub, "init_db", lambda: None)
    monkeypatch.setattr(ub, "show", lambda: None)
    ub.set_channel("bot-1", ["source=-1001"])
    with pytest.raises(SystemExit):
        ub.set_channel("bot-1", ["to=-1001"])
    ub.set_channel("bot-1", ["to=-1002"])
    with SL() as s:
        from app.models import Channel
        ch = s.scalar(select(Channel).where(Channel.slug == "bot-1"))
        assert (ch.source_chat, ch.forward_to) == ("-1001", "-1002")
