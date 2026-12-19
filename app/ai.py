"""Analisa AI per sinyal, mengikuti juknis tiap jenis sinyal.

Alur:
1. Ambil candle (OHLCV) sesuai timeframe jenis sinyal: SCALP 15m, ARB HUNTER 2h, BSJP 30m, lainnya 1d.
2. Hitung indikator di kode: MA20/MA60, MFI, MACD, volume, saran SL (MA20 lalu MA60). Hanya candle
   yang sudah selesai sebelum jam alert yang dipakai, jadi analisa menggambarkan kondisi saat alert muncul.
3. AI (OpenAI/Gemini) menulis penjelasan dari angka-angka itu plus statistik sinyal sejenis.
   Tanpa API key atau saat AI gagal, dipakai teks berbasis aturan supaya member tetap dapat analisa.

Perintah:
  python -m app.ai jalan           analisa semua sinyal baru yang belum dianalisa
  python -m app.ai sinyal 123      analisa ulang satu sinyal
  python -m app.ai ulang           ulang analisa yang masih berbasis aturan (mis. sebelum API key diisi)
  python -m app.ai tes             cek koneksi ke penyedia AI (tanpa menyimpan apa pun)
"""
from __future__ import annotations

import json
import logging
import re
import sys
import time
from datetime import datetime, timedelta

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.indicators import INTERVAL_MINUTES, Candle, Snapshot, closed_before, resample, snapshot
from app.models import Signal, SignalProfile
from app.parser import WIB
from app.service import profile_for

log = logging.getLogger("ai")

LOOKBACK_DAYS = {"15m": 12, "30m": 20, "1h": 35, "2h": 50, "1d": 150}
INTRADAY_LIMIT_DAYS = 58          # Yahoo hanya menyimpan candle intraday sekitar 60 hari
PENDING_WINDOW = timedelta(days=3)
BATCH_PAUSE = 8.0                 # detik jeda antar analisa beruntun (Gemini gratis membatasi per menit)
YAHOO_DELAY = timedelta(minutes=20)
DEFAULT_MODEL = {"openai": "gpt-5.4-mini", "gemini": "auto"}
_GEMINI_FALLBACK = "gemini-flash-latest"
_gemini_cache: dict[str, str] = {}


def resolve_gemini_model(api_key: str, http: httpx.Client) -> str:
    """Pilih model Gemini Flash stabil terbaru yang tersedia untuk API key ini (sekali per proses)."""
    if api_key in _gemini_cache:
        return _gemini_cache[api_key]
    best, best_v = _GEMINI_FALLBACK, (-1,)
    try:
        r = http.get("https://generativelanguage.googleapis.com/v1beta/models", params={"pageSize": 1000},
                     headers={"x-goog-api-key": api_key})
        r.raise_for_status()
        for m in r.json().get("models", []):
            mt = re.fullmatch(r"models/gemini-(\d+(?:\.\d+)?)-flash", m.get("name", ""))
            if mt and "generateContent" in m.get("supportedGenerationMethods", []):
                v = tuple(int(x) for x in mt.group(1).split("."))
                if v > best_v:
                    best, best_v = m["name"].removeprefix("models/"), v
    except (httpx.HTTPError, ValueError) as e:
        log.warning("Daftar model Gemini gagal diambil (%s), pakai %s", e, _GEMINI_FALLBACK)
    _gemini_cache[api_key] = best
    return best


def _wib(t: datetime) -> datetime:
    """SQLite mengembalikan waktu tanpa zona (tersimpan sebagai WIB); PostgreSQL dengan zona."""
    return (t if t.tzinfo else t.replace(tzinfo=WIB)).astimezone(WIB)


class DataKurang(Exception):
    pass


# ---------- data harga ----------
def fetch_candles(stock: str, timeframe: str, cutoff: datetime) -> list[Candle]:
    """Candle OHLCV dari Yahoo yang sudah selesai sebelum cutoff."""
    import yfinance as yf

    now = datetime.now(WIB)
    if timeframe != "1d" and (now - cutoff).days > INTRADAY_LIMIT_DAYS:
        raise DataKurang("candle intraday untuk tanggal ini sudah tidak tersedia di Yahoo")
    yf_interval = {"15m": "15m", "30m": "30m", "1h": "60m", "2h": "60m", "1d": "1d"}[timeframe]
    start = (cutoff - timedelta(days=LOOKBACK_DAYS[timeframe])).date()
    if timeframe != "1d":
        start = max(start, (now - timedelta(days=INTRADAY_LIMIT_DAYS)).date())
    df = yf.download(f"{stock}.JK", start=start, end=cutoff.date() + timedelta(days=1), interval=yf_interval,
                     progress=False, auto_adjust=False, prepost=False)
    if df is None or df.empty:
        return []
    if hasattr(df.columns, "levels"):
        df = df.droplevel(1, axis=1)
    out = []
    for ts, row in df.iterrows():
        if row.isna()[["Open", "High", "Low", "Close"]].any():
            continue
        t = ts.to_pydatetime()
        t = t.astimezone(WIB) if t.tzinfo else t.replace(tzinfo=WIB)
        out.append(Candle(t, float(row["Open"]), float(row["High"]), float(row["Low"]), float(row["Close"]),
                          float(row["Volume"] or 0)))
    if timeframe == "2h":
        out = resample(out, 120)
    return closed_before(out, cutoff, timeframe)


# ---------- statistik sinyal sejenis ----------
def history_stats(s: Session, sig: Signal) -> dict:
    same = list(s.scalars(select(Signal).where(Signal.signal_name == sig.signal_name, Signal.level == 1,
                                                Signal.alert_time < sig.alert_time)))
    w = sum(1 for r in same if r.status == "WIN")
    lo = sum(1 for r in same if r.status == "LOSE")
    stock = [r for r in same if r.stock == sig.stock]
    sw = sum(1 for r in stock if r.status == "WIN")
    sl = sum(1 for r in stock if r.status == "LOSE")
    days = [r.tp_hit_day + 1 for r in same if r.status == "WIN" and r.tp_hit_day is not None]
    hour = _wib(sig.alert_time).hour
    jam = [r for r in same if _wib(r.alert_time).hour == hour]
    jw = sum(1 for r in jam if r.status == "WIN")
    jl = sum(1 for r in jam if r.status == "LOSE")
    pct = lambda a, b: round(a / (a + b) * 100) if a + b else None   # noqa: E731
    return {
        "jenis_total": w + lo, "jenis_winrate": pct(w, lo),
        "jenis_median_hari_tp": sorted(days)[len(days) // 2] if days else None,
        "saham_total": sw + sl, "saham_winrate": pct(sw, sl),
        "jam": hour, "jam_total": jw + jl, "jam_winrate": pct(jw, jl),
    }


# ---------- teks ----------
def _rp(v: float | None) -> str:
    return "-" if v is None else f"{v:,.0f}".replace(",", ".")


def describe(snap: Snapshot, entry: int) -> list[str]:
    """Kalimat fakta dari indikator. Dipakai sebagai bahan AI dan sebagai teks cadangan."""
    out = []
    tf = snap.timeframe
    if snap.ma_fast and snap.ma_slow:
        tren = "naik (MA20 di atas MA60)" if snap.ma_fast > snap.ma_slow else "turun (MA20 di bawah MA60)"
        posisi = "di atas kedua MA" if entry > max(snap.ma_fast, snap.ma_slow) else \
            "di bawah kedua MA" if entry < min(snap.ma_fast, snap.ma_slow) else "di antara MA20 dan MA60"
        out.append(f"Tren TF {tf} {tren}; harga alert {_rp(entry)} {posisi} "
                   f"(MA20 {_rp(snap.ma_fast)}, MA60 {_rp(snap.ma_slow)}).")
    elif snap.ma_fast:
        out.append(f"MA20 TF {tf} {_rp(snap.ma_fast)}; MA60 belum bisa dihitung (data kurang).")
    if snap.mfi is not None:
        zona = "jenuh beli" if snap.mfi >= 80 else "jenuh jual" if snap.mfi <= 20 else \
            "aliran dana masuk" if snap.mfi >= 50 else "aliran dana lemah"
        out.append(f"MFI {snap.mfi:.0f} ({zona}).")
    if snap.macd:
        m = snap.macd
        arah = "di atas" if m["hist"] > 0 else "di bawah"
        momentum = "menguat" if m["hist_naik"] else "melemah"
        cross = {"golden": " Baru golden cross.", "dead": " Baru dead cross."}.get(m["cross"] or "", "")
        out.append(f"MACD {arah} signal line, momentum {momentum}.{cross}")
    if snap.vol_ratio is not None:
        out.append(f"Volume candle terakhir {snap.vol_ratio:.1f}x rata-rata 20 candle.")
    return out


def pattern_text(pola: dict | None) -> str | None:
    if not pola:
        return None
    if not pola["cukup"]:
        return f"Pola historis: baru {pola['n']} alert serupa yang selesai, data belum cukup untuk disimpulkan."
    t = (f"Pola historis ({pola['dasar']}, {pola['n']} alert): {pola['winrate']:.0f}% rebound ke target"
         .replace(".", ","))
    if pola["hari_median"] is not None:
        t += f", median H+{pola['hari_median']:g}".replace(".", ",")
    if pola["hold_pct"]:
        t += f", {pola['hold_pct']:.0f}% butuh hold 3 hari atau lebih"
    if pola["dd_median"] is not None:
        t += f", biasanya turun dulu sampai {pola['dd_median']:.1f}% sebelum naik".replace(".", ",")
    return t + "."


def rule_text(snap: Snapshot, sig: Signal, prof: SignalProfile, stats: dict, pola: dict | None = None) -> str:
    lines = describe(snap, sig.entry_price)
    lines.append(f"Target {_rp(sig.tp_price)} (+{(sig.tp_price / sig.entry_price - 1) * 100:.1f}%).")
    if snap.sl_saran:
        lines.append(f"Stop loss di {snap.sl_dasar} sekitar {_rp(snap.sl_saran)} "
                     f"({(snap.sl_saran / sig.entry_price - 1) * 100:.1f}%).")
    else:
        lines.append("MA20 dan MA60 berada di atas harga alert, jadi belum ada level stop loss dari MA. Pakai batas rugi pribadi.")
    pt = pattern_text(pola)
    if pt:
        lines.append(pt)
    elif stats["jenis_winrate"] is not None:
        lines.append(f"Riwayat {sig.signal_name}: win rate {stats['jenis_winrate']}% dari {stats['jenis_total']} sinyal.")
    if prof.notes:
        lines.append(f"Juknis: {prof.notes}")
    return "\n".join(lines)


SYSTEM = (
    "Kamu analis teknikal saham Indonesia untuk komunitas trading. Tulis dalam Bahasa Indonesia yang lugas, "
    "tanpa basa-basi dan tanpa hype. Gunakan HANYA angka yang diberikan; jangan mengarang harga, indikator, "
    "berita, atau data bandar. Kamu tidak punya data bid offer, running trade, dan bandarmology."
)


def build_prompt(sig: Signal, prof: SignalProfile, snap: Snapshot, stats: dict, levels: list[Signal],
                 pola: dict | None = None, basis: str = "saat alert", now: datetime | None = None) -> str:
    t = _wib(sig.alert_time)
    data = {
        "saham": sig.stock, "jenis_sinyal": sig.signal_name, "jam_alert_wib": t.strftime("%d/%m/%Y %H:%M"),
        "harga_alert": [{"level": r.level, "harga": r.entry_price, "target": r.tp_price,
                         "target_pct": round((r.tp_price / r.entry_price - 1) * 100, 2)} for r in levels],
        "timeframe": snap.timeframe, "jumlah_candle": snap.candles,
        "ma20": snap.ma_fast and round(snap.ma_fast, 1), "ma60": snap.ma_slow and round(snap.ma_slow, 1),
        "mfi14": snap.mfi and round(snap.mfi, 1),
        "macd": snap.macd and {k: (round(v, 3) if isinstance(v, float) else v) for k, v in snap.macd.items()},
        "volume_vs_rata2_20": snap.vol_ratio and round(snap.vol_ratio, 2),
        "stop_loss_saran": snap.sl_saran, "stop_loss_dasar": snap.sl_dasar,
        "stop_loss_pct": snap.sl_saran and round((snap.sl_saran / levels[0].entry_price - 1) * 100, 2),
        "statistik_historis": stats,
        "pola_backtest": pola,
        "basis_indikator": basis,
    }
    if basis == "kondisi terkini":
        data["posisi_sekarang"] = {"status": sig.status, "hari_ke": (sig.days_tracked or 0) + 1,
                                   "harga_terakhir": sig.last_price, "floating_pct": sig.floating_pct,
                                   "max_gain_pct": sig.max_gain_pct, "turun_terdalam_pct": sig.max_drawdown_pct,
                                   "tanggal_analisa": (now or datetime.now(WIB)).strftime("%d/%m/%Y")}
    extra = ("Alert ini sudah lama dan target belum tersentuh. Indikator memakai candle harian TERKINI. "
             "Fokus pada keputusan sekarang untuk yang masih memegang: hold, tunggu di level tertentu, atau cut "
             "di stop loss. Baris Entry ganti jadi 'Posisi:'.\n") if basis == "kondisi terkini" else ""
    return (
        extra + f"Juknis jenis sinyal ini: {prof.notes or '-'}\n"
        f"Data (dihitung sistem, pasti benar):\n{json.dumps(data, ensure_ascii=False)}\n\n"
        "Persentase sudah dihitung (target_pct, stop_loss_pct); jangan hitung ulang.\n"
        "Tulis analisa maksimal 150 kata dengan baris berikut, masing-masing 1-2 kalimat:\n"
        "Kondisi: (tren MA, MFI, MACD, volume di TF tersebut)\n"
        "Entry: (sesuai juknis, mis. batas haka atau jam terbaik; untuk beli bertahap sebut levelnya)\n"
        "Target: (pakai target yang diberikan)\n"
        "Stop loss: (pakai stop_loss_saran; jika kosong, jelaskan MA di atas harga dan sarankan batas rugi pribadi)\n"
        "Pola: (dari pola_backtest: persen rebound ke target, median hari sampai target, persen yang perlu hold "
        "3 hari atau lebih, dan turun terdalam sebelum naik. Sebut dasarnya. Jika cukup=false, katakan datanya belum "
        "cukup dan jangan menarik kesimpulan. Jika pola_backtest kosong, tulis data pola belum tersedia)\n"
        "Catatan: (risiko utama + pengingat cek bid offer dan running trade; ini peluang historis, bukan kepastian)\n"
        "Tanpa markdown, tanpa simbol bintang."
    )


# ---------- penyedia AI ----------
def _sleep(sec: float) -> None:
    time.sleep(sec)


def _retry_after(r: httpx.Response) -> float:
    """Detik tunggu yang diminta server saat 429 (header Retry-After atau retryDelay Gemini)."""
    try:
        if r.headers.get("retry-after"):
            return float(r.headers["retry-after"])
        for d in r.json().get("error", {}).get("details", []):
            if "retryDelay" in d:
                return float(str(d["retryDelay"]).rstrip("s"))
    except (ValueError, TypeError):
        pass
    return 20.0


def call_ai(system: str, prompt: str, provider: str | None = None, api_key: str | None = None,
            model: str | None = None, client: httpx.Client | None = None) -> str:
    provider = (provider or settings.ai_provider or "").lower()
    api_key = api_key if api_key is not None else settings.ai_api_key
    model = model or settings.ai_model or DEFAULT_MODEL.get(provider, "")
    if not api_key or provider not in DEFAULT_MODEL:
        raise RuntimeError("AI belum diatur (AI_PROVIDER / AI_API_KEY)")
    http = client or httpx.Client(timeout=httpx.Timeout(120, connect=15))
    try:
        if provider == "openai":
            for attempt in range(4):
                r = http.post("https://api.openai.com/v1/chat/completions",
                              headers={"Authorization": f"Bearer {api_key}"},
                              json={"model": model, "max_completion_tokens": 2000,
                                    "messages": [{"role": "system", "content": system},
                                                 {"role": "user", "content": prompt}]})
                if r.status_code == 429 and attempt < 3:
                    _sleep(min(_retry_after(r), 65))
                    continue
                break
            r.raise_for_status()
            text = r.json()["choices"][0]["message"]["content"]
        else:
            if model == "auto":
                model = resolve_gemini_model(api_key, http)
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            body = {"systemInstruction": {"parts": [{"text": system}]},
                    "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": 0.3, "maxOutputTokens": 2048,
                                         "thinkingConfig": {"thinkingLevel": "low"}}}
            r = None
            for attempt in range(5):
                try:
                    r = http.post(url, headers={"x-goog-api-key": api_key}, json=body)
                except httpx.TimeoutException:
                    if attempt == 4:
                        raise
                    log.info("Gemini lambat menjawab, mencoba lagi")
                    continue
                if r.status_code == 400 and "thinkingConfig" in body["generationConfig"]:
                    body["generationConfig"].pop("thinkingConfig")   # model tidak mendukung, ulang tanpa
                    continue
                if r.status_code == 429 and attempt < 4:
                    wait = min(_retry_after(r), 65)
                    log.info("Batas permintaan Gemini tercapai, tunggu %.0f detik", wait)
                    _sleep(wait)
                    continue
                break
            r.raise_for_status()
            parts = r.json()["candidates"][0]["content"]["parts"]
            text = "".join(p.get("text", "") for p in parts)
    finally:
        if client is None:
            http.close()
    text = (text or "").replace("**", "").replace("*", "").strip()
    if not text:
        raise RuntimeError("AI mengembalikan jawaban kosong")
    return text


# ---------- simpan ----------
def pattern_for(s: Session, sig: Signal, daily_fn) -> dict | None:
    """Pola historis (backtest) untuk alert ini dari kondisi harian saat alert."""
    from app import backtest as bt
    f = bt.load_features(sig)
    if f is None and sig.bt_features is None:
        t = _wib(sig.alert_time)
        try:
            daily = daily_fn(sig.stock, (t - bt.LOOKBACK).date(), t.date())
        except Exception as e:
            log.warning("Data harian %s gagal: %s", sig.stock, e)
            return None
        f = bt.features(daily, sig.entry_price, t)
        sig.bt_features = json.dumps(f) if f else "{}"
    if not f:
        return None
    m = bt.match(bt.dataset(s), sig.signal_name, sig.signal_family, f, before=sig.alert_time)
    return {"kondisi": {k: f.get(k) for k in ("ma20", "tren", "mfi", "macd", "vol")}, **m}


def analyze_group(s: Session, sig: Signal, candles_fn=fetch_candles, ai_fn=call_ai, daily_fn=None,
                  now_fn=lambda: datetime.now(WIB)) -> str:
    """Analisa satu alert. BOW (3 level) dianalisa sekali dan hasilnya dipakai untuk semua level."""
    levels = sorted(s.scalars(select(Signal).where(Signal.group_key == sig.group_key)), key=lambda r: r.level)
    first = levels[0]
    prof = profile_for(s, first.signal_family, first.signal_name)
    tf = prof.timeframe if prof.timeframe in INTERVAL_MINUTES else "1d"
    cutoff = _wib(first.alert_time)
    basis = "saat alert"
    if now_fn() - cutoff > PENDING_WINDOW:
        # Alert lama yang masih dipantau: analisa kondisi terkini di candle harian, untuk bantu keputusan hold/cut
        tf, cutoff, basis = "1d", now_fn(), "kondisi terkini"
    candles = candles_fn(first.stock, tf, cutoff)
    if len(candles) < 2:
        raise DataKurang(f"data candle {tf} {first.stock} belum tersedia")
    lowest = min(r.entry_price for r in levels)
    snap = snapshot(candles, lowest, tf, prof.ma_fast or 20, prof.ma_slow or 60)
    stats = history_stats(s, first)
    if daily_fn is None:
        from app.backtest import fetch_daily as daily_fn
    pola = pattern_for(s, first, daily_fn)
    source = "ai"
    try:
        text = ai_fn(SYSTEM, build_prompt(first, prof, snap, stats, levels, pola, basis, now_fn())).replace("**", "").replace("*", "").strip()
        if not text:
            raise RuntimeError("jawaban kosong")
    except Exception as e:                       # AI gagal: tetap simpan teks berbasis aturan
        log.warning("AI gagal untuk %s %s: %s", first.stock, first.signal_name, e)
        text, source = rule_text(snap, first, prof, stats, pola), "aturan"
    data = json.dumps({"sumber": source, "indikator": snap.to_dict(), "statistik": stats, "pola": pola, "basis": basis},
                      ensure_ascii=False)
    now = datetime.now(WIB)
    for r in levels:
        r.ai_analysis, r.ai_data, r.ai_at = text, data, now
    s.commit()
    return source


def pending(s: Session, now: datetime | None = None) -> list[Signal]:
    """Alert baru (3 hari terakhir), ditambah alert lama yang masih tracking (posisi masih terbuka)."""
    from sqlalchemy import and_, or_
    now = now or datetime.now(WIB)
    rows = s.scalars(select(Signal).where(
        Signal.ai_at.is_(None), Signal.level == 1, Signal.alert_time <= now - YAHOO_DELAY,
        or_(and_(Signal.source != "migrasi", Signal.alert_time >= now - PENDING_WINDOW),
            Signal.status == "TRACKING")).order_by(Signal.alert_time.desc()))
    return list(rows)[:30]


def analyze_pending(session_factory=None, **kw) -> int:
    from app.db import SessionLocal
    n = 0
    with (session_factory or SessionLocal)() as s:
        for i, sig in enumerate(pending(s)):
            if i:
                _sleep(BATCH_PAUSE)
            try:
                analyze_group(s, sig, **kw)
                n += 1
            except DataKurang as e:
                log.info("Lewati %s %s: %s", sig.stock, sig.signal_name, e)
            except Exception:
                s.rollback()
                log.exception("Analisa %s %s gagal, dicoba lagi di jadwal berikutnya", sig.stock, sig.signal_name)
    return n


def ai_data(sig: Signal) -> dict | None:
    try:
        return json.loads(sig.ai_data) if sig.ai_data else None
    except ValueError:
        return None


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    from app.db import SessionLocal, init_db
    init_db()
    cmd, *args = sys.argv[1:] or ["help"]
    if cmd == "jalan":
        print(f"{analyze_pending()} sinyal dianalisa")
    elif cmd == "sinyal" and args:
        with SessionLocal() as s:
            sig = s.get(Signal, int(args[0]))
            if not sig:
                sys.exit("Sinyal tidak ditemukan")
            print(f"Sumber: {analyze_group(s, sig)}\n\n{sig.ai_analysis}")
    elif cmd == "ulang":
        # Ulang analisa yang dibuat berbasis aturan (mis. sebelum API key diisi)
        with SessionLocal() as s:
            rows = [r for r in s.scalars(select(Signal).where(Signal.ai_data.is_not(None), Signal.level == 1))
                    if (ai_data(r) or {}).get("sumber") == "aturan"]
            ok = 0
            for i, r in enumerate(rows):
                if i:
                    _sleep(BATCH_PAUSE)
                try:
                    ok += analyze_group(s, r) == "ai"
                except Exception as e:
                    print(f"Lewati {r.stock} {r.signal_name}: {e}")
            print(f"{ok} dari {len(rows)} analisa berbasis aturan diganti analisa AI")
    elif cmd == "tes":
        prov = (settings.ai_provider or "").lower()
        if prov == "gemini" and not settings.ai_model and settings.ai_api_key:
            with httpx.Client(timeout=30) as h:
                print(f"Model Gemini: {resolve_gemini_model(settings.ai_api_key, h)}")
        else:
            print(f"Model: {settings.ai_model or DEFAULT_MODEL.get(prov, '-')} ({prov})")
        print("Jawaban:", call_ai("Jawab singkat.", "Balas dengan satu kata: siap"))
    else:
        print(__doc__)
