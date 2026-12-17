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


def test_login_member_dan_admin_input_sinyal(monkeypatch):
    import re
    from app.config import settings
    from app import auth
    c = _client(monkeypatch, "umum")
    monkeypatch.setattr(web, "role_of", lambda r: r.session.get("role", "umum"))
    monkeypatch.setattr(settings, "admin_password", "admin-rahasia")
    tok = lambda html: re.search(r'name="csrf" value="([^"]+)"', html).group(1)
    page = c.get("/login").text
    # tanpa csrf ditolak
    assert c.post("/login", data={"username": "admin", "password": "admin-rahasia"}, follow_redirects=False).status_code == 400
    r = c.post("/login", data={"username": "admin", "password": "salah", "csrf": tok(page)}, follow_redirects=False)
    assert r.headers["location"].startswith("/login")
    r = c.post("/login", data={"username": "admin", "password": "admin-rahasia", "csrf": tok(page), "next": "/admin"},
               follow_redirects=False)
    assert r.headers["location"] == "/admin"
    adm = c.get("/admin").text
    assert "Input sinyal manual" in adm
    r = c.post("/admin/sinyal/baru", data={"csrf": tok(adm), "channel_id": 2, "signal_name": "BOW", "stock": "uniq",
                                          "price1": "100", "price2": "90", "price3": "80"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/sinyal/")
    with web.SessionLocal() as s:
        from app.models import Signal
        rows = list(s.scalars(select(Signal).where(Signal.stock == "UNIQ")))
        assert sorted(x.entry_price for x in rows) == [80, 90, 100]
        pw, _ = auth.member_password(s)
    # keluar lalu masuk sebagai member: halaman admin dialihkan ke login
    c.post("/logout", data={"csrf": tok(c.get("/admin").text)})
    page = c.get("/login").text
    c.post("/login", data={"username": "member", "password": pw, "csrf": tok(page)})
    assert c.get("/admin", follow_redirects=False).headers["location"].startswith("/login")
    assert "BARU" in c.get("/channel/bot-1").text   # member tanpa delay


def test_redirect_next_luar_ditolak(monkeypatch):
    import re
    from app.config import settings
    c = _client(monkeypatch, "umum")
    monkeypatch.setattr(web, "role_of", lambda r: r.session.get("role", "umum"))
    monkeypatch.setattr(settings, "admin_password", "x1")
    page = c.get("/login").text
    tok = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
    r = c.post("/login", data={"username": "admin", "password": "x1", "csrf": tok, "next": "//evil.com"},
               follow_redirects=False)
    assert r.headers["location"] == "/"
