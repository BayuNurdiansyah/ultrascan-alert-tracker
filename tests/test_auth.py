from datetime import datetime

from sqlalchemy.orm import Session

from app import auth
from app.config import settings
from app.db import init_db, make_engine


def test_password_member_ganti_tiap_bulan_dan_login(monkeypatch):
    eng = make_engine("sqlite:///:memory:")
    init_db(eng)
    with Session(eng) as s:
        p1, m1 = auth.member_password(s, datetime(2026, 12, 20, tzinfo=auth.WIB))
        assert auth.member_password(s, datetime(2026, 12, 31, tzinfo=auth.WIB))[0] == p1
        p2, m2 = auth.member_password(s, datetime(2027, 1, 1, tzinfo=auth.WIB))
        assert m1 == "2026-12" and m2 == "2027-01" and p1 != p2
        now_pw, _ = auth.member_password(s)          # bulan berjalan
        assert auth.check_login(s, "member", now_pw) == "member"
        assert auth.check_login(s, "member", now_pw + "x") is None


def test_login_admin(monkeypatch):
    monkeypatch.setattr(settings, "admin_password", "rahasia-panjang")
    eng = make_engine("sqlite:///:memory:")
    init_db(eng)
    with Session(eng) as s:
        assert auth.check_login(s, "Admin", "rahasia-panjang") == "admin"
        assert auth.check_login(s, "admin", "salah") is None


def test_admin_tanpa_password_tidak_bisa_login(monkeypatch):
    monkeypatch.setattr(settings, "admin_password", "")
    eng = make_engine("sqlite:///:memory:")
    init_db(eng)
    with Session(eng) as s:
        assert auth.check_login(s, "admin", "") is None
