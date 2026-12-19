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


def _with_ai(monkeypatch, role):
    import json
    c = _client(monkeypatch, role)
    with web.SessionLocal() as s:
        from app.models import Signal
        sig = s.get(Signal, 1)
        sig.ai_analysis = "Kondisi: tren naik RAHASIA"
        sig.ai_data = json.dumps({"sumber": "ai", "indikator": {
            "timeframe": "15m", "candles": 70, "last_close": 99, "ma_fast": 97.5, "ma_slow": 90.2, "mfi": 64.0,
            "macd": {"line": 1, "signal": 0.5, "hist": 0.5, "hist_naik": True, "cross": "golden"},
            "vol_ratio": 2.4, "sl_saran": 97, "sl_dasar": "MA20"}, "statistik": {}})
        sig.url = "https://datasaham.id/fba/546018"
        s.commit()
    return c


def test_analisa_ai_tampil_untuk_member_terkunci_untuk_umum(monkeypatch):
    html = _with_ai(monkeypatch, "member").get("/sinyal/1").text
    assert "RAHASIA" in html and "Golden cross" in html and "2,4x" in html and "MA20" in html
    assert "datasaham" not in html and "Analisa ulang" not in html
    html = _with_ai(monkeypatch, "umum").get("/sinyal/1").text
    assert "RAHASIA" not in html and "Golden cross" not in html and "Khusus membership" in html and "S84618" in html
    html = _with_ai(monkeypatch, "admin").get("/sinyal/1").text
    assert "Analisa ulang" in html and "datasaham" in html


def test_link_youtube_dikenali():
    from app.web.video import youtube_id
    vid = "dQw4w9WgXcQ"
    for u in [vid, f"https://youtu.be/{vid}?si=abc", f"https://www.youtube.com/watch?v={vid}&t=10",
              f"youtube.com/shorts/{vid}", f"https://m.youtube.com/watch?v={vid}", f"https://www.youtube.com/live/{vid}",
              f"https://www.youtube-nocookie.com/embed/{vid}"]:
        assert youtube_id(u) == vid, u
    for u in ["", "https://vimeo.com/123", "https://youtube.com/watch?v=pendek", "https://evil.com/watch?v=" + vid]:
        assert youtube_id(u) is None, u


def test_video_hanya_diputar_member(monkeypatch):
    c = _client(monkeypatch, "admin")
    from app.web import main as m
    csrf = c.get("/video").text.split('name="csrf" value="')[1].split('"')[0]
    r = c.post("/admin/video/baru", data={"csrf": csrf, "title": "Cara baca alert", "url": "https://youtu.be/dQw4w9WgXcQ",
                                          "description": "Materi 1"}, follow_redirects=False)
    assert r.status_code == 303
    assert "youtube-nocookie.com/embed/dQw4w9WgXcQ" in c.get("/video").text
    bad = c.post("/admin/video/baru", data={"csrf": csrf, "title": "x", "url": "https://vimeo.com/1"})
    assert bad.status_code == 400
    monkeypatch.setattr(m, "role_of", lambda r: "umum")
    html = c.get("/video").text
    assert "Cara baca alert" not in html and "dQw4w9WgXcQ" not in html and "Khusus membership" in html
    assert c.post("/admin/video/1/hapus", data={"csrf": csrf}, follow_redirects=False).headers["location"].startswith("/login")
    monkeypatch.setattr(m, "role_of", lambda r: "member")
    html = c.get("/video?v=1").text
    assert "dQw4w9WgXcQ" in html and "Tambah video" not in html
    assert c.get("/video?v=99").status_code == 404


def test_laporan_pdf_member_saja(monkeypatch):
    c = _client(monkeypatch, "member")
    html = c.get("/laporan").text
    assert "Mingguan" in html and "Bulanan" in html
    today = datetime.now(WIB).date()
    r = c.get(f"/laporan/bot-1/minggu/{today.isoformat()}.pdf")
    assert r.status_code == 200 and r.content[:4] == b"%PDF" and r.headers["content-type"] == "application/pdf"
    assert c.get(f"/laporan/bot-1/bulan/{today:%Y-%m}.pdf").content[:4] == b"%PDF"
    assert c.get("/laporan/bot-1/tahun/2026.pdf").status_code == 404
    assert "Semua waktu" in html
    assert c.get("/laporan/bot-1/semua/all.pdf").content[:4] == b"%PDF"
    assert c.get("/laporan/scantra/bulan/2026-12.pdf").status_code == 404
    import app.web.main as m
    monkeypatch.setattr(m, "role_of", lambda r: "umum")
    assert c.get("/laporan/bot-1/bulan/2026-12.pdf", follow_redirects=False).status_code == 303
    gate = c.get("/laporan").text
    assert "Khusus membership" in gate and "Mingguan" not in gate
    assert "Khusus membership" in c.get("/backtest").text


def test_screener_publik_dan_kelola_admin(monkeypatch):
    c = _client(monkeypatch, "umum")
    html = c.get("/screener").text
    assert "Screener saham" in html and "Kelola screener" not in html
    from app import screener as sc
    with web.SessionLocal() as s:
        sc._put(s, sc.KEY_RESULT, {"tanggal": "2026-12-17", "dibuat": "2026-12-17T17:10", "dipindai": 3,
                                   "total_saham": 3, "hasil": {k: [] for k in sc.CATEGORIES} | {"volume": [
                                       {"stock": "BBRI", "close": 3900, "chg": 2.1, "nilai": 812.5,
                                        "detail": "volume 2,4x rata-rata 20 hari"}]}})
        s.commit()
    html = c.get("/screener?k=volume").text
    assert "BBRI" in html and "Kamis, 17 Desember 2026" in html and "2,4x" in html
    assert c.post("/admin/screener/jalan", data={"csrf": "x"}, follow_redirects=False).status_code == 303
    import app.web.main as m
    monkeypatch.setattr(m, "role_of", lambda r: "admin")
    html = c.get("/screener").text
    assert "Kelola screener" in html
    csrf = html.split('name="csrf" value="')[1].split('"')[0]
    r = c.post("/admin/screener/kriteria", data={"csrf": csrf, "min_harga": "100", "volume.aktif": "1",
                                                  "volume.vol_x": "3,5", "breakout.jarak_pct": "2"})
    assert r.status_code == 200
    with web.SessionLocal() as s:
        cr = sc.criteria(s)
    assert cr["min_harga"] == 100 and cr["volume"]["vol_x"] == 3.5 and cr["volume"]["aktif"]
    assert cr["breakout"]["aktif"] is False and cr["breakout"]["jarak_pct"] == 2
    c.post("/admin/screener/saham", data={"csrf": csrf, "codes": "bbca, TLKM\nGOTO"})
    with web.SessionLocal() as s:
        assert sc._get(s, sc.KEY_UNIVERSE, []) == ["BBCA", "GOTO", "TLKM"]


def test_halaman_aplikasi_dan_unggah_apk(monkeypatch, tmp_path):
    import app.web.main as m
    monkeypatch.setattr(m, "APK_PATH", tmp_path / "app" / "ultrascan.apk")
    c = _client(monkeypatch, "umum")
    html = c.get("/aplikasi").text
    assert "belum tersedia" in html and "Perbarui file APK" not in html
    assert c.get("/aplikasi/ultrascan.apk").status_code == 404
    assert "Aplikasi Android" not in c.get("/channel/bot-1", headers={"user-agent": "x UltrascanApp/1.0"}).text
    monkeypatch.setattr(m, "role_of", lambda r: "admin")
    html = c.get("/aplikasi").text
    csrf = html.split('name="csrf" value="')[1].split('"')[0]
    bad = c.post("/admin/aplikasi", data={"csrf": csrf}, files={"apk": ("x.apk", b"bukan apk", "application/octet-stream")})
    assert "bukan APK" in bad.text
    apk = b"PK" + b"\0" * 200_000
    c.post("/admin/aplikasi", data={"csrf": csrf}, files={"apk": ("ultrascan.apk", apk, "application/octet-stream")})
    monkeypatch.setattr(m, "role_of", lambda r: "umum")
    r = c.get("/aplikasi/ultrascan.apk")
    assert r.status_code == 200 and r.content == apk and "Unduh APK" in c.get("/aplikasi").text


def test_csv_per_sinyal_ikut_aturan_jeda(monkeypatch):
    from datetime import date
    from app.models import Signal, SignalDay
    c = _client(monkeypatch, "umum")
    with web.SessionLocal() as s:
        sig = s.get(Signal, 1)          # LAMA, 5 jam lalu
        sig.days.append(SignalDay(day_index=0, trade_date=date(2026, 12, 17), high=103, low=99, close=101,
                                  open=100, volume=12345))
        s.commit()
    r = c.get("/sinyal/1/csv")
    assert r.status_code == 200 and "H1,17/12/2026,100,103,99,101,12345,3.0,1.0,ya" in r.text
    assert c.get("/sinyal/2/csv").status_code == 404           # BARU masih dalam jeda 2 jam
    html = c.get("/sinyal/1").text
    assert "H1 sampai H30" in html and "Perbarui data" not in html and "12.345" in html


def test_channel_ringkasan_jenis_banner_dan_cari_keluarga(monkeypatch):
    c = _client(monkeypatch, "member")
    html = c.get("/channel/bot-1").text
    assert 'class="mship"' not in html and "Target tercapai per jenis sinyal" in html   # member tidak melihat banner
    assert "feed-row" not in html and "Cari kode emiten" in html
    fam = c.get("/channel/bot-1?signal=fam:SCALP").text
    assert "Hapus semua" in fam
    import app.web.main as m
    monkeypatch.setattr(m, "role_of", lambda r: "admin")
    h = c.get("/admin").text
    csrf = h.split('name="csrf" value="')[1].split('"')[0]
    c.post("/admin/membership", data={"csrf": csrf, "judul": "Join X", "kode": "ABC123", "url": "https://contoh.id/k"})
    monkeypatch.setattr(m, "role_of", lambda r: "umum")
    assert "ABC123" in c.get("/channel/bot-1").text


def test_halaman_membership_dengan_panduan(monkeypatch, tmp_path):
    import app.web.main as m
    monkeypatch.setattr(m, "GUIDE_PATH", tmp_path / "panduan.jpg")
    c = _client(monkeypatch, "umum")
    html = c.get("/membership").text
    assert "S84618" in html and "External Community" in html and "/membership/panduan.jpg" in html
    assert c.get("/membership/panduan.jpg").headers["content-type"] == "image/jpeg"
    assert 'href="/membership"' in c.get("/channel/bot-1").text
