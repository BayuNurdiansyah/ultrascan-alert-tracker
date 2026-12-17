from datetime import datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.web.main as web
from app.db import init_db
from app.models import Channel
from app.parser import WIB, parse_message
from app.service import ingest


def _client(monkeypatch, role="umum"):
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    init_db(eng)
    SL = sessionmaker(bind=eng, expire_on_commit=False)
    monkeypatch.setattr(web, "SessionLocal", SL)
    monkeypatch.setattr(web, "role_of", lambda r: role)
    with SL() as s:
        ch = s.scalar(select(Channel).where(Channel.slug == "bot-1"))
        now = datetime.now(WIB)
        for stock, t in [("LAMA", now - timedelta(hours=5)), ("BARU", now - timedelta(minutes=10))]:
            [p] = parse_message(f"Signal Name: #SCALP 1\nStock: {stock}\nSignal Price: 100", t)
            ingest(s, ch, p)
        s.commit()
    return TestClient(web.app)


def test_umum_hanya_lihat_sinyal_setelah_delay(monkeypatch):
    c = _client(monkeypatch, "umum")
    html = c.get("/channel/bot-1").text
    assert "LAMA" in html and "BARU" not in html
    assert c.get("/sinyal/2").status_code == 404


def test_admin_lihat_semua_dan_csv(monkeypatch):
    c = _client(monkeypatch, "admin")
    html = c.get("/channel/bot-1").text
    assert "LAMA" in html and "BARU" in html
    csv = c.get("/channel/bot-1/csv")
    assert csv.status_code == 200 and "BARU" in csv.text
    assert c.get("/sinyal/1").status_code == 200


def test_filter_dan_halaman_kosong(monkeypatch):
    c = _client(monkeypatch, "admin")
    assert "Tidak ada sinyal" in c.get("/channel/bot-1?stock=ZZZZ").text
    assert c.get("/channel/bot-1?period=7&sort=gain&order=asc").status_code == 200
    assert c.get("/channel/scantra").status_code == 404
