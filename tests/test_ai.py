import json
from datetime import datetime, timedelta

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import ai
from app.db import init_db, make_engine
from app.indicators import Candle, closed_before, ema_series, macd, mfi, resample, sma, snapshot
from app.models import Channel, Signal
from app.parser import WIB, parse_message
from app.service import ingest


def candles(closes, start=datetime(2026, 12, 1, 9, 0, tzinfo=WIB), minutes=15, vol=1000):
    return [Candle(start + timedelta(minutes=minutes * i), c, c + 1, c - 1, c, vol) for i, c in enumerate(closes)]


# ---------- indikator ----------
def test_sma_ema_dasar():
    assert sma([1, 2, 3, 4], 2) == 3.5 and sma([1], 2) is None
    e = ema_series([1, 2, 3, 4, 5], 3)
    assert e[0] == 2 and e[1] == pytest.approx(3) and e[2] == pytest.approx(4)


def test_mfi_naik_terus_100_turun_terus_0():
    assert mfi(candles(list(range(100, 120)))) == 100.0
    assert mfi(candles(list(range(120, 100, -1)))) == pytest.approx(0.0)


def test_mfi_nilai_referensi():
    # 15 candle: 7 naik, 7 turun dengan volume sama -> rasio dana dari typical price
    cl = [10, 11, 10, 11, 10, 11, 10, 11, 10, 11, 10, 11, 10, 11, 10]
    pos = sum(11 * 1000 for _ in range(7))
    neg = sum(10 * 1000 for _ in range(7))
    assert mfi(candles(cl)) == pytest.approx(100 - 100 / (1 + pos / neg))


def test_macd_golden_cross_saat_harga_berbalik_naik():
    base = [200 - 0.03 * i * i for i in range(40)]           # turun makin cepat: histogram negatif
    assert macd(base)["hist"] < 0 and macd(base)["cross"] is None
    m = macd(base + [base[-1] + 6 * j for j in range(1, 3)])
    assert m["hist"] > 0 and m["cross"] == "golden" and m["hist_naik"]
    assert macd(base + [base[-1] + 6 * j for j in range(1, 6)])["cross"] is None   # silang sudah lebih dari 3 candle
    assert macd(base[:30]) is None


def test_resample_2_jam_dari_1_jam():
    base = datetime(2026, 12, 1, 9, 0, tzinfo=WIB)
    c = [Candle(base + timedelta(hours=i), 100 + i, 110 + i, 90 + i, 105 + i, 10) for i in range(6)]
    r = resample(c, 120)
    assert [x.time.hour for x in r] == [9, 11, 13]
    assert (r[0].open, r[0].high, r[0].low, r[0].close, r[0].volume) == (100, 111, 90, 106, 20)


def test_candle_setelah_alert_tidak_dipakai():
    c = candles([100] * 8)       # 09:00 .. 10:45 (15 menit)
    cut = datetime(2026, 12, 1, 9, 40, tzinfo=WIB)
    assert [x.time.strftime("%H:%M") for x in closed_before(c, cut, "15m")] == ["09:00", "09:15"]
    daily = [Candle(datetime(2026, 12, d, tzinfo=WIB), 1, 1, 1, 1, 1) for d in (1, 2, 3)]
    assert len(closed_before(daily, datetime(2026, 12, 3, 10, 0, tzinfo=WIB), "1d")) == 2
    assert len(closed_before(daily, datetime(2026, 12, 3, 21, 5, tzinfo=WIB), "1d")) == 3   # BSJP malam


def test_sl_juknis_ma20_lalu_ma60():
    closes = list(range(140, 210))                      # MA20 = 199.5, MA60 = 179.5
    up = snapshot(candles(closes), 215, "15m")
    assert (up.sl_dasar, up.sl_saran) == ("MA20", 199)   # dibulatkan ke bawah sesuai fraksi
    mid = snapshot(candles(closes), 190, "15m")          # MA20 di atas harga -> pakai MA60
    assert (mid.sl_dasar, mid.sl_saran) == ("MA60", 179)
    low = snapshot(candles(closes), 170, "15m")
    assert low.sl_saran is None
    big = snapshot(candles([2507.0] * 60), 2600, "1d")    # fraksi 5 di 500-2000, 10 di 2000-5000
    assert big.sl_saran == 2500


# ---------- analisa ----------
@pytest.fixture
def s():
    eng = make_engine("sqlite:///:memory:")
    init_db(eng)
    with Session(eng) as session:
        yield session


def _signal(s, text, t):
    ch = s.scalar(select(Channel).where(Channel.slug == "bot-1"))
    created = []
    for p in parse_message(text, t):
        created += ingest(s, ch, p)
    s.commit()
    return created


ALERT = "[17/12/2026 09:46:30] Formula-based alert\nName: SCALP 1 - SCANTRA\nNew: /PICO:215\nhttps://datasaham.id/fba/546018"


def test_analisa_pakai_ai_dan_timeframe_juknis(s):
    sig = _signal(s, ALERT, datetime(2026, 12, 17, 9, 46, 40, tzinfo=WIB))[0]
    seen = {}

    def fake_candles(stock, tf, cutoff):
        seen.update(stock=stock, tf=tf, cutoff=cutoff)
        return candles(list(range(140, 210)))

    def fake_ai(system, prompt):
        seen["prompt"] = prompt
        return "Kondisi: **tren naik**\nStop loss: 199"

    assert ai.analyze_group(s, sig, candles_fn=fake_candles, ai_fn=fake_ai, daily_fn=lambda *a: []) == "ai"
    assert seen["tf"] == "15m" and seen["cutoff"].strftime("%H:%M") == "09:46"
    assert '"stop_loss_saran": 199' in seen["prompt"] and "Haka max 2 tik" in seen["prompt"]
    assert sig.ai_analysis == "Kondisi: **tren naik**\nStop loss: 199".replace("**", "")
    assert json.loads(sig.ai_data)["indikator"]["timeframe"] == "15m" and sig.ai_at


def test_ai_gagal_tetap_ada_analisa_aturan(s):
    sig = _signal(s, ALERT, datetime(2026, 12, 17, 9, 46, 40, tzinfo=WIB))[0]

    def boom(system, prompt):
        raise RuntimeError("kuota habis")

    src = ai.analyze_group(s, sig, candles_fn=lambda *a: candles(list(range(140, 210))), ai_fn=boom,
                            daily_fn=lambda *a: [])
    assert src == "aturan"
    assert "Stop loss di MA20 sekitar 199" in sig.ai_analysis and "Juknis:" in sig.ai_analysis


def test_bow_dianalisa_sekali_untuk_semua_level(s):
    sigs = _signal(s, "Singnal Name: #BOW\nStock: UNIQ\nBuy 1 : 100\nBuy 2 : 90\nBuy 3 : 80",
                   datetime(2026, 12, 17, 9, 0, tzinfo=WIB))
    calls = []
    ai.analyze_group(s, sigs[0], candles_fn=lambda st, tf, c: calls.append(tf) or candles([95.0] * 70, minutes=1440),
                     ai_fn=lambda a, b: "ok", daily_fn=lambda *a: [])
    assert calls == ["1d"] and all(x.ai_analysis == "ok" for x in sigs)


def test_antrian_pending(s):
    t = datetime(2026, 12, 17, 9, 46, 40, tzinfo=WIB)
    sig = _signal(s, ALERT, t)[0]
    assert ai.pending(s, now=t + timedelta(minutes=10)) == []          # tunggu candle Yahoo
    assert ai.pending(s, now=t + timedelta(minutes=25)) == [sig]
    assert ai.pending(s, now=t + timedelta(days=4)) == [sig]           # lama tapi masih tracking: tetap dianalisa
    sig.status = "WIN"
    s.commit()
    assert ai.pending(s, now=t + timedelta(days=4)) == []              # lama dan sudah selesai: tidak dikejar
    sig.source = "migrasi"
    s.commit()
    assert ai.pending(s, now=t + timedelta(minutes=25)) == []          # data lama tidak dianalisa


def test_data_kurang_tidak_menyimpan(s):
    sig = _signal(s, ALERT, datetime(2026, 12, 17, 9, 46, 40, tzinfo=WIB))[0]
    with pytest.raises(ai.DataKurang):
        ai.analyze_group(s, sig, candles_fn=lambda *a: [], ai_fn=lambda a, b: "x", daily_fn=lambda *a: [])
    assert sig.ai_at is None


def test_panggilan_openai_dan_gemini_bentuk_request():
    seen = []

    def handler(req: httpx.Request):
        seen.append(req)
        if "openai" in str(req.url):
            return httpx.Response(200, json={"choices": [{"message": {"content": "halo"}}]})
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "hai"}]}}]})

    c = httpx.Client(transport=httpx.MockTransport(handler))
    assert ai.call_ai("sys", "p", provider="openai", api_key="k", client=c) == "halo"
    assert seen[0].headers["authorization"] == "Bearer k" and json.loads(seen[0].content)["model"] == "gpt-5.4-mini"
    assert ai.call_ai("sys", "p", provider="gemini", api_key="g", model="gemini-x-flash", client=c) == "hai"
    assert seen[1].headers["x-goog-api-key"] == "g" and "gemini-x-flash:generateContent" in str(seen[1].url)
    with pytest.raises(RuntimeError):
        ai.call_ai("sys", "p", provider="gemini", api_key="")


def test_periode_laporan():
    from datetime import date
    from app.report import month_of, parse_period, week_of
    w = week_of(date(2026, 12, 17))
    assert (w.start, w.end) == (date(2026, 12, 14), date(2026, 12, 20)) and w.label == "14 - 20 Desember 2026"
    m = month_of(date(2026, 2, 10))
    assert (m.start, m.end) == (date(2026, 2, 1), date(2026, 2, 28)) and m.label == "Februari 2026"
    assert parse_period("bulan", "2026-12").end == date(2026, 12, 31)
    assert week_of(date(2026, 12, 30)).label == "28 Desember 2026 - 3 Januari 2027"


def test_pilih_model_gemini_flash_stabil_terbaru():
    ai._gemini_cache.clear()

    def handler(req):
        if req.url.path.endswith("/models"):
            names = ["gemini-2.5-flash", "gemini-3.6-flash", "gemini-3.10-flash", "gemini-3.6-flash-lite",
                     "gemini-4.0-flash-preview-tts", "gemini-3.6-pro"]
            return httpx.Response(200, json={"models": [{"name": f"models/{n}", "supportedGenerationMethods":
                                                          ["generateContent"]} for n in names]})
        assert "gemini-3.10-flash:generateContent" in str(req.url)
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "siap"}]}}]})

    c = httpx.Client(transport=httpx.MockTransport(handler))
    assert ai.call_ai("s", "p", provider="gemini", api_key="k", client=c) == "siap"
    ai._gemini_cache.clear()
    bad = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    assert ai.resolve_gemini_model("k", bad) == "gemini-flash-latest"


def test_alert_lama_masih_tracking_dianalisa_kondisi_terkini(s):
    t = datetime(2026, 11, 20, 9, 46, 40, tzinfo=WIB)
    sig = _signal(s, ALERT.replace("17/12/2026", "20/11/2026"), t)[0]
    sig.source, sig.status = "migrasi", "TRACKING"
    s.commit()
    now = datetime(2026, 12, 19, 10, 0, tzinfo=WIB)
    assert ai.pending(s, now=now) == [sig]
    seen = {}
    ai.analyze_group(s, sig, candles_fn=lambda st, tf, c: seen.update(tf=tf, c=c) or candles(list(range(140, 210)), minutes=1440),
                     ai_fn=lambda a, p: seen.update(p=p) or "Posisi: hold", daily_fn=lambda *a: [], now_fn=lambda: now)
    assert seen["tf"] == "1d" and seen["c"] == now and "kondisi terkini" in seen["p"] and "posisi_sekarang" in seen["p"]
    assert json.loads(sig.ai_data)["basis"] == "kondisi terkini"
    sig.status, sig.ai_at = "WIN", None
    s.commit()
    assert ai.pending(s, now=now) == []                   # sudah selesai, tidak perlu


def test_gemini_ulang_tanpa_thinking_dan_saat_timeout():
    calls = []

    def handler(req):
        body = json.loads(req.content)
        calls.append("thinkingConfig" in body["generationConfig"])
        if len(calls) == 1:
            return httpx.Response(400, json={"error": {"message": "unknown field thinkingConfig"}})
        if len(calls) == 2:
            raise httpx.ReadTimeout("lambat")
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "ok"}]}}]})

    c = httpx.Client(transport=httpx.MockTransport(handler))
    assert ai.call_ai("s", "p", provider="gemini", api_key="k", model="gemini-x-flash", client=c) == "ok"
    assert calls == [True, False, False]


def test_429_tunggu_lalu_ulang(monkeypatch):
    waits, n = [], []
    monkeypatch.setattr(ai, "_sleep", waits.append)

    def handler(req):
        n.append(1)
        if len(n) == 1:
            return httpx.Response(429, json={"error": {"details": [{"retryDelay": "7s"}]}})
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "ok"}]}}]})

    c = httpx.Client(transport=httpx.MockTransport(handler))
    assert ai.call_ai("s", "p", provider="gemini", api_key="k", model="gemini-x-flash", client=c) == "ok"
    assert waits == [7.0]
