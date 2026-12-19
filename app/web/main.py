"""Dashboard web.  uvicorn app.web.main:app --port 8000"""
from __future__ import annotations

import csv
import io
import json
import logging
import math
import secrets
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlencode

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup
from sqlalchemy import select
from starlette.middleware.sessions import SessionMiddleware

from app import auth
from app.config import settings
from app.db import SessionLocal, init_db
from app.models import Channel, Signal, SignalProfile, Video
from app.parser import ParsedEntry, ParsedSignal, _clean_signal_name, family_of, parse_message
from app.service import ingest
from app.tracker import tp_price
from app.web.video import youtube_id
from app.web.stats import WIB, Filter, analysis, local, query_signals, sort_rows, summary

log = logging.getLogger("web")

BASE = Path(__file__).parent
app = FastAPI(title="Ultrascan", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(SessionMiddleware, secret_key=settings.secret_key, same_site="lax", max_age=60 * 60 * 24 * 30)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
tpl = Jinja2Templates(directory=BASE / "templates")
PAGE_SIZE = 15
STATUS_LABEL = {"WIN": "Win", "LOSE": "Lose", "TRACKING": "Tracking", "WAITING_ENTRY": "Tunggu entry",
                "EXPIRED": "Kadaluarsa"}


@app.on_event("startup")
def _startup():
    init_db()


# ---------- helper template ----------
@lru_cache(maxsize=128)
def _icon_svg(name: str) -> str:
    raw = (BASE / "static" / "icons" / f"{name}.svg").read_text()
    return raw[raw.index("<svg"):]


def icon(name: str, cls: str = "i") -> Markup:
    return Markup(_icon_svg(name).replace('class="lucide', f'class="{cls} lucide', 1).replace("\n", " "))


def rp(v) -> str:
    return "-" if v is None else f"{v:,.0f}".replace(",", ".")


def pct(v, sign: bool = True, nd: int = 2) -> str:
    if v is None:
        return "-"
    s = f"{v:+.{nd}f}" if sign else f"{v:.{nd}f}"
    return s.replace(".", ",") + "%"


def hplus(day_idx) -> str:
    return "-" if day_idx is None else f"H+{day_idx + 1}"


def status_text(r: Signal) -> str:
    if r.status == "TRACKING":
        return f"Tracking H{(r.days_tracked or 0) + 1}"
    return STATUS_LABEL.get(r.status, r.status)


def spark_points(r: Signal, w: float = 96, h: float = 30) -> dict | None:
    hs = [d.high for d in r.days]
    if len(hs) < 2:   # butuh minimal 2 hari supaya garisnya bermakna
        return None
    lo, hi = min(min(hs), r.entry_price), max(max(hs), r.tp_price)
    rg = (hi - lo) or 1

    def y(v):
        return round(h - 2 - (v - lo) / rg * (h - 4), 1)
    step = w / max(len(hs) - 1, 1)
    pts = " ".join(f"{round(i * step, 1)},{y(v)}" for i, v in enumerate(hs))
    return {"pts": pts, "tp": y(r.tp_price), "entry": y(r.entry_price), "w": w, "h": h}


def qs(f: Filter, **kw) -> str:
    d = {"period": f.period, "start": f.start.isoformat() if f.start else "", "end": f.end.isoformat() if f.end else "",
         "status": f.status, "stock": f.stock, "signal": f.signal, "sort": f.sort, "order": f.order, "page": f.page}
    d.update(kw)
    if "page" not in kw:
        d["page"] = 1
    clean = {k: v for k, v in d.items() if v not in ("", None)
             and not (k == "period" and v == "semua") and not (k == "page" and v == 1)
             and not (k == "sort" and v == "waktu") and not (k == "order" and v == "desc")}
    return "?" + urlencode(clean) if clean else "?"


tpl.env.globals.update(timedelta_days=lambda n: timedelta(days=n), icon=icon, rp=rp, pct=pct, hplus=hplus, local=local, qs=qs, status_text=status_text,
                       spark_points=spark_points)


# ---------- sesi, role, csrf ----------
def role_of(request: Request) -> str:
    if settings.dev_role:
        return settings.dev_role
    return request.session.get("role", "umum")


def csrf_token(request: Request) -> str:
    tok = request.session.get("csrf")
    if not tok:
        tok = request.session["csrf"] = secrets.token_urlsafe(24)
    return tok


def check_csrf(request: Request, token: str) -> None:
    if not token or not secrets.compare_digest(token, request.session.get("csrf", "")):
        raise HTTPException(400, "Sesi formulir kedaluwarsa. Muat ulang halaman lalu coba lagi.")


def require_admin(request: Request) -> None:
    if role_of(request) != "admin":
        raise HTTPException(403, "Halaman ini khusus admin.")


def flash(request: Request, msg: str, kind: str = "ok") -> None:
    request.session["flash"] = {"msg": msg, "kind": kind}


MEMBERSHIP_KEY = "membership"
MEMBERSHIP_DEFAULT = {"judul": "Join External Community Stockbit", "kode": "S84618",
                      "url": "https://stockbit.com/community/S84618"}


def membership(s) -> dict:
    from app.models import Setting
    row = s.get(Setting, MEMBERSHIP_KEY)
    data = dict(MEMBERSHIP_DEFAULT)
    if row:
        try:
            data.update({k: v for k, v in json.loads(row.value).items() if k in data})
        except ValueError:
            pass
    return data


def render(request: Request, name: str, **ctx):
    with SessionLocal() as s:
        channels = list(s.scalars(select(Channel).where(Channel.mode == "track").order_by(Channel.id)))
        ctx.setdefault("mship", membership(s))
    ctx.setdefault("ch", None)
    return tpl.TemplateResponse(request, name, dict(
        role=role_of(request), channels=channels, csrf=csrf_token(request),
        flash=request.session.pop("flash", None), path=request.url.path,
        in_app="UltrascanApp" in request.headers.get("user-agent", ""), **ctx))


def _filter(request: Request) -> Filter:
    q = request.query_params

    def d(v):
        try:
            return date.fromisoformat(v) if v else None
        except ValueError:
            return None
    try:
        page = max(1, int(q.get("page", 1) or 1))
    except ValueError:
        page = 1
    return Filter(period=q.get("period", "semua"), start=d(q.get("start")), end=d(q.get("end")),
                  status=q.get("status", ""), stock=q.get("stock", "").upper().strip(), signal=q.get("signal", ""),
                  sort=q.get("sort", "waktu"), order=q.get("order", "desc"), page=page)


def _rows(s, ch, f, role, now):
    visible = None if role in ("admin", "member") else now - timedelta(minutes=ch.public_delay_minutes)
    return query_signals(s, ch, f, visible_before=visible, today=now.date())


# ---------- login ----------
@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    nxt = request.query_params.get("next", "/")
    return render(request, "login.html", next=nxt if nxt.startswith("/") else "/")


@app.post("/login")
def login_submit(request: Request, username: str = Form(""), password: str = Form(""), csrf: str = Form(""),
                 next: str = Form("/")):
    check_csrf(request, csrf)
    nxt = next if next.startswith("/") and not next.startswith("//") else "/"
    with SessionLocal() as s:
        role = auth.check_login(s, username, password)
    if not role:
        flash(request, "Username atau password salah. Password member berganti setiap bulan, minta yang terbaru ke admin.", "err")
        return RedirectResponse(f"/login?next={nxt}", status_code=303)
    request.session.clear()
    request.session["role"] = role
    flash(request, "Masuk sebagai admin." if role == "admin" else "Masuk sebagai member. Alert tampil tanpa delay.")
    return RedirectResponse(nxt, status_code=303)


@app.post("/logout")
def logout(request: Request, csrf: str = Form("")):
    check_csrf(request, csrf)
    request.session.clear()
    return RedirectResponse("/", status_code=303)


# ---------- halaman publik/member ----------
@app.get("/", include_in_schema=False)
def home():
    return RedirectResponse("/channel/bot-1")


@app.get("/channel/{slug}", response_class=HTMLResponse)
def channel_page(request: Request, slug: str):
    role = role_of(request)
    now = datetime.now(WIB)
    f = _filter(request)
    with SessionLocal() as s:
        ch = s.scalar(select(Channel).where(Channel.slug == slug, Channel.mode == "track"))
        if not ch:
            raise HTTPException(404)
        all_rows = _rows(s, ch, Filter(), role, now)
        rows = sort_rows(_rows(s, ch, f, role, now), f)
        sm = summary(rows, now.date())
        an = analysis(rows)
        an_all = an if rows == all_rows else analysis(all_rows)
        latest = []
        pages = max(1, math.ceil(len(rows) / PAGE_SIZE))
        page = min(f.page, pages)
        page_rows = rows[(page - 1) * PAGE_SIZE: page * PAGE_SIZE]
        for r in latest + page_rows:
            _ = list(r.days)  # muat histori sebelum sesi ditutup
        charts = {
            "jam": [f"{h:02d}" for h in range(9, 16)], "perHour": an.per_hour,
            "hari": ["Sen", "Sel", "Rab", "Kam", "Jum"], "perDay": an.per_day, "dayWin": an.day_win,
            "dayLose": an.day_lose, "hit": an.hit_h1_pct,
            "spark": {"total": sm.spark_total, "win": sm.spark_win, "tracking": sm.spark_tracking,
                      "winrate": sm.spark_winrate, "gain": sm.spark_gain},
        }
        return render(request, "channel.html", ch=ch, f=f, rows=page_rows, total_rows=len(rows), page=page,
                      pages=pages, sm=sm, an=an, an_all=an_all, latest=latest, signal_names=sorted({r.signal_name for r in all_rows}),
                      charts=Markup(json.dumps(charts)), now=now)


@app.get("/channel/{slug}/csv")
def channel_csv(request: Request, slug: str):
    role = role_of(request)
    now = datetime.now(WIB)
    f = _filter(request)
    with SessionLocal() as s:
        ch = s.scalar(select(Channel).where(Channel.slug == slug, Channel.mode == "track"))
        if not ch:
            raise HTTPException(404)
        rows = sort_rows(_rows(s, ch, f, role, now), f)
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["Tanggal", "Jam (WIB)", "Kode Saham", "Nama Sinyal", "Level", "Harga Sinyal", "Target (TP)",
                    "High H1", "Peak High", "Max Gain (%)", "Max Gain Hari Ke", "Turun Terdalam (%)",
                    "Floating (%)", "Hari Terlacak", "Status"])
        for r in rows:
            t = local(r.alert_time)
            w.writerow([t.strftime("%d/%m/%Y"), t.strftime("%H:%M"), r.stock, r.signal_name, r.level, r.entry_price,
                        r.tp_price, r.h0_high or "", r.peak_high or "",
                        "" if r.max_gain_pct is None else r.max_gain_pct,
                        "" if r.max_gain_day is None else hplus(r.max_gain_day),
                        "" if r.max_drawdown_pct is None else r.max_drawdown_pct,
                        "" if r.floating_pct is None else r.floating_pct, (r.days_tracked or 0) + 1, r.status])
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv", headers={
        "Content-Disposition": f'attachment; filename="ultrascan-{slug}-{now:%Y%m%d-%H%M}.csv"'})


def _visible_signal(s, sid: int, role: str, now: datetime) -> Signal:
    sig = s.get(Signal, sid)
    if not sig:
        raise HTTPException(404)
    if role not in ("admin", "member") and \
            local(sig.alert_time) > now - timedelta(minutes=sig.channel.public_delay_minutes):
        raise HTTPException(404)
    return sig


@app.get("/sinyal/{sid}/csv")
def signal_csv(request: Request, sid: int):
    """Histori H1-H30 satu sinyal (seperti tombol Download CSV H30 di web lama)."""
    with SessionLocal() as s:
        sig = _visible_signal(s, sid, role_of(request), datetime.now(WIB))
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["Saham", sig.stock, "Jenis", sig.signal_name, "Waktu alert", local(sig.alert_time).strftime("%d/%m/%Y %H:%M"),
                    "Harga sinyal", sig.entry_price, "Target", sig.tp_price, "Status", status_text(sig)])
        w.writerow([])
        w.writerow(["Hari", "Tanggal", "Open", "High", "Low", "Close", "Volume", "High vs harga sinyal (%)",
                    "Close vs harga sinyal (%)", "Kena target"])
        for d in sorted(sig.days, key=lambda x: x.day_index):
            w.writerow([f"H{d.day_index + 1}", d.trade_date.strftime("%d/%m/%Y"), d.open if d.open is not None else "",
                        d.high, d.low, d.close, d.volume if d.volume is not None else "",
                        round((d.high / sig.entry_price - 1) * 100, 2), round((d.close / sig.entry_price - 1) * 100, 2),
                        "ya" if d.high >= sig.tp_price else ""])
        name = f"{sig.stock}-{sig.signal_name.replace(' ', '')}-{local(sig.alert_time):%Y%m%d-%H%M}.csv"
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.post("/admin/sinyal/{sid}/perbarui")
def admin_signal_refresh(request: Request, sid: int, csrf: str = Form("")):
    require_admin(request)
    check_csrf(request, csrf)
    from app.prices import YahooSource
    from app.service import refresh_signal
    with SessionLocal() as s:
        sig = s.get(Signal, sid)
        if not sig:
            raise HTTPException(404)
        try:
            sig.closed_at = None
            refresh_signal(s, sig, YahooSource())
            s.commit()
            flash(request, "Data bursa sinyal ini diperbarui.")
        except Exception:
            s.rollback()
            log.exception("perbarui sinyal gagal")
            flash(request, "Gagal mengambil data dari Yahoo. Coba lagi beberapa menit lagi.", "err")
    return RedirectResponse(f"/sinyal/{sid}", status_code=303)


@app.get("/sinyal/{sid}", response_class=HTMLResponse)
def signal_page(request: Request, sid: int):
    role = role_of(request)
    now = datetime.now(WIB)
    with SessionLocal() as s:
        sig = _visible_signal(s, sid, role, now)
        ch = sig.channel
        days = list(sig.days)
        same_stock = sorted(s.scalars(select(Signal).where(Signal.stock == sig.stock, Signal.channel_id == ch.id)),
                            key=lambda r: r.alert_time, reverse=True)[:20]
        if role not in ("admin", "member"):
            limit = now - timedelta(minutes=ch.public_delay_minutes)
            same_stock = [r for r in same_stock if local(r.alert_time) <= limit]
        same_signal = list(s.scalars(select(Signal).where(Signal.signal_name == sig.signal_name,
                                                          Signal.channel_id == ch.id)))
        w = sum(1 for r in same_signal if r.status == "WIN")
        lo = sum(1 for r in same_signal if r.status == "LOSE")
        gains = [r.max_gain_pct for r in same_signal if r.max_gain_pct is not None]
        recap = {"total": len(same_signal), "win": w, "lose": lo,
                 "winrate": round(w / (w + lo) * 100, 1) if w + lo else None,
                 "avg": round(sum(gains) / len(gains), 2) if gains else None}
        chart = {"labels": [f"H{d.day_index + 1}" for d in days], "high": [d.high for d in days],
                 "low": [d.low for d in days], "close": [d.close for d in days],
                 "entry": sig.entry_price, "tp": sig.tp_price}
        _ = sig.channel.name
        from app.ai import ai_data
        from app.service import profile_for
        track_total = profile_for(s, sig.signal_family, sig.signal_name).track_days
        return render(request, "signal.html", track_total=track_total, sig=sig, ch=ch, days=days, same_stock=same_stock, recap=recap,
                      chart=Markup(json.dumps(chart)), now=now, ai=ai_data(sig) if role in ("admin", "member") else None)


# ---------- admin ----------
@app.get("/admin", response_class=HTMLResponse)
def admin_page(request: Request):
    require_admin(request)
    with SessionLocal() as s:
        pw, month = auth.member_password(s)
        profiles = list(s.scalars(select(SignalProfile).order_by(SignalProfile.id)))
        all_channels = list(s.scalars(select(Channel).order_by(Channel.id)))
    return render(request, "admin.html", member_pw=pw, member_month=month, profiles=profiles,
                  all_channels=all_channels, member_user=settings.member_username,
                  now=datetime.now(WIB), preview=request.session.pop("preview", None))


@app.post("/admin/membership")
def admin_membership(request: Request, csrf: str = Form(""), judul: str = Form(""), kode: str = Form(""),
                     url: str = Form("")):
    require_admin(request)
    check_csrf(request, csrf)
    url = url.strip()
    if url and not url.startswith(("https://", "http://")):
        flash(request, "Link harus diawali https://", "err")
        return RedirectResponse("/admin#membership", status_code=303)
    from app.models import Setting
    with SessionLocal() as s:
        val = json.dumps({"judul": judul.strip()[:80], "kode": kode.strip()[:30], "url": url[:200]})
        row = s.get(Setting, MEMBERSHIP_KEY)
        if row:
            row.value = val
        else:
            s.add(Setting(key=MEMBERSHIP_KEY, value=val))
        s.commit()
    flash(request, "Info membership disimpan.")
    return RedirectResponse("/admin#membership", status_code=303)


@app.post("/admin/member/ganti")
def admin_member_new(request: Request, csrf: str = Form("")):
    require_admin(request)
    check_csrf(request, csrf)
    with SessionLocal() as s:
        auth.regenerate_member_password(s)
    flash(request, "Password member diganti. Member yang sudah login tetap masuk sampai sesinya habis.")
    return RedirectResponse("/admin#member", status_code=303)


@app.post("/admin/channel/{cid}")
def admin_channel(request: Request, cid: int, csrf: str = Form(""), delay: int = Form(120), name: str = Form("")):
    require_admin(request)
    check_csrf(request, csrf)
    with SessionLocal() as s:
        ch = s.get(Channel, cid)
        if not ch:
            raise HTTPException(404)
        ch.public_delay_minutes = max(0, min(delay, 1440))
        if name.strip():
            ch.name = name.strip()[:100]
        s.commit()
    flash(request, "Pengaturan channel disimpan.")
    return RedirectResponse("/admin#channel", status_code=303)


@app.post("/admin/profil/{pid}")
def admin_profile(request: Request, pid: int, csrf: str = Form(""), tp_pct: float = Form(1.5),
                  timeframe: str = Form("1d"), entry_wait_days: int = Form(5), notes: str = Form("")):
    require_admin(request)
    check_csrf(request, csrf)
    if timeframe not in ("15m", "30m", "1h", "2h", "1d"):
        raise HTTPException(400, "Time frame tidak dikenal.")
    with SessionLocal() as s:
        p = s.get(SignalProfile, pid)
        if not p:
            raise HTTPException(404)
        p.tp_pct = max(0.1, min(tp_pct, 50))
        p.timeframe = timeframe
        p.entry_wait_days = max(1, min(entry_wait_days, 30))
        p.notes = notes.strip()[:2000]
        fam = p.family
        s.commit()
    flash(request, f"Profil {fam} disimpan. Target baru berlaku untuk sinyal berikutnya.")
    return RedirectResponse("/admin#profil", status_code=303)


def _after_change(ids: list[int]) -> None:
    """Coba hitung langsung; kalau gagal (mis. offline) scheduler menghitung di jadwal berikutnya."""
    try:
        from app.userbot import refresh_new
        refresh_new(ids)
    except Exception:
        pass


def _price(v: str) -> int | None:
    v = v.strip().replace(".", "").replace(",", "")
    return int(v) if v.isdigit() and int(v) > 0 else None


@app.post("/admin/sinyal/baru")
def admin_signal_new(request: Request, csrf: str = Form(""), channel_id: int = Form(...), signal_name: str = Form(""),
                     stock: str = Form(""), price1: str = Form(""), price2: str = Form(""), price3: str = Form(""),
                     waktu: str = Form("")):
    require_admin(request)
    check_csrf(request, csrf)
    name = _clean_signal_name(signal_name)
    stock = stock.strip().upper().lstrip("/")
    prices = [p for p in (_price(price1), _price(price2), _price(price3)) if p]
    if not name or len(stock) != 4 or not stock.isalpha() or not prices:
        flash(request, "Isi jenis sinyal, kode emiten 4 huruf, dan minimal satu harga.", "err")
        return RedirectResponse("/admin#input", status_code=303)
    try:
        t = datetime.fromisoformat(waktu).replace(tzinfo=WIB) if waktu else datetime.now(WIB)
    except ValueError:
        t = datetime.now(WIB)
    parsed = ParsedSignal("manual", name, family_of(name), stock,
                          [ParsedEntry(i + 1, p) for i, p in enumerate(prices)], t)
    with SessionLocal() as s:
        ch = s.get(Channel, channel_id)
        if not ch or ch.mode != "track":
            raise HTTPException(400, "Channel tidak valid.")
        created = ingest(s, ch, parsed, source="manual-admin")
        s.commit()
        ids = [c.id for c in created]
    _after_change(ids)
    if not ids:
        flash(request, "Sinyal dengan emiten, jenis, dan jam yang sama sudah ada.", "err")
        return RedirectResponse("/admin#input", status_code=303)
    flash(request, f"Sinyal {stock} {name} disimpan ({len(ids)} entry).")
    return RedirectResponse(f"/sinyal/{ids[0]}", status_code=303)


@app.post("/admin/simulasi")
def admin_simulate(request: Request, csrf: str = Form(""), channel_id: int = Form(...), text: str = Form(""),
                   action: str = Form("cek")):
    """Tempel teks alert: 'cek' hanya menampilkan hasil baca, 'simpan' menyimpan ke channel."""
    require_admin(request)
    check_csrf(request, csrf)
    parsed = parse_message(text, datetime.now(WIB))
    if not parsed:
        flash(request, "Teks tidak dikenali sebagai sinyal. Cek format Name/New atau Signal Name/Stock/Price.", "err")
        request.session["preview"] = {"channel_id": channel_id, "text": text[:3000], "rows": []}
        return RedirectResponse("/admin#simulasi", status_code=303)
    if action != "simpan":
        request.session["preview"] = {"channel_id": channel_id, "text": text[:3000], "rows": [
            {"stock": p.stock, "name": p.signal_name, "prices": ", ".join(rp(e.price) for e in p.entries),
             "time": p.alert_time.strftime("%d/%m %H:%M")} for p in parsed]}
        return RedirectResponse("/admin#simulasi", status_code=303)
    ids = []
    with SessionLocal() as s:
        ch = s.get(Channel, channel_id)
        if not ch or ch.mode != "track":
            raise HTTPException(400, "Channel tidak valid.")
        for p in parsed:
            ids += [c.id for c in ingest(s, ch, p, source="manual-admin")]
        s.commit()
    _after_change(ids)
    flash(request, f"{len(ids)} sinyal disimpan dari teks alert." if ids else "Sinyal yang sama sudah ada.",
          "ok" if ids else "err")
    return RedirectResponse("/admin#simulasi", status_code=303)


@app.post("/admin/sinyal/{sid}/edit")
def admin_signal_edit(request: Request, sid: int, csrf: str = Form(""), entry_price: str = Form(""),
                      tp: str = Form(""), note: str = Form(""), signal_name: str = Form("")):
    require_admin(request)
    check_csrf(request, csrf)
    entry, tp_new = _price(entry_price), _price(tp)
    if not entry:
        flash(request, "Harga sinyal wajib diisi angka.", "err")
        return RedirectResponse(f"/sinyal/{sid}#edit", status_code=303)
    with SessionLocal() as s:
        sig = s.get(Signal, sid)
        if not sig:
            raise HTTPException(404)
        changed = entry != sig.entry_price or (tp_new and tp_new != sig.tp_price)
        sig.entry_price = entry
        if signal_name.strip():
            sig.signal_name = _clean_signal_name(signal_name)
            sig.signal_family = family_of(sig.signal_name)
        if tp_new:
            sig.tp_price = tp_new
        elif changed:
            prof = s.scalar(select(SignalProfile).where(SignalProfile.family == sig.signal_family,
                                                        SignalProfile.name.is_(None)))
            sig.tp_price = tp_price(entry, prof.tp_pct if prof else 1.5)
        sig.note = note.strip()[:2000] or None
        if changed:  # hitung ulang dari awal
            sig.closed_at = None
            sig.status = "WAITING_ENTRY" if sig.signal_family == "BOW" else "TRACKING"
        s.commit()
    if changed:
        _after_change([sid])
    flash(request, "Sinyal disimpan." + (" Hasil tracking dihitung ulang dengan harga baru." if changed else ""))
    return RedirectResponse(f"/sinyal/{sid}", status_code=303)


@app.post("/admin/sinyal/{sid}/ai")
def admin_signal_ai(request: Request, sid: int, csrf: str = Form("")):
    require_admin(request)
    check_csrf(request, csrf)
    from app.ai import DataKurang, analyze_group
    with SessionLocal() as s:
        sig = s.get(Signal, sid)
        if not sig:
            raise HTTPException(404)
        try:
            src = analyze_group(s, sig)
            if src == "ai":
                flash(request, "Analisa diperbarui.")
            else:
                flash(request, "AI tidak bisa dihubungi, analisa dibuat berbasis aturan. Cek AI_PROVIDER dan AI_API_KEY.", "err")
        except DataKurang as e:
            flash(request, f"Belum bisa dianalisa: {e}.", "err")
        except Exception:
            log.exception("analisa ulang gagal")
            flash(request, "Gagal mengambil data harga. Coba lagi beberapa menit lagi.", "err")
    return RedirectResponse(f"/sinyal/{sid}#ai", status_code=303)


@app.post("/admin/sinyal/{sid}/hapus")
def admin_signal_delete(request: Request, sid: int, csrf: str = Form("")):
    require_admin(request)
    check_csrf(request, csrf)
    with SessionLocal() as s:
        sig = s.get(Signal, sid)
        if not sig:
            raise HTTPException(404)
        slug, label = sig.channel.slug, f"{sig.stock} {sig.signal_name}"
        s.delete(sig)
        s.commit()
    flash(request, f"Sinyal {label} dihapus.")
    return RedirectResponse(f"/channel/{slug}", status_code=303)


# ---------- membership ----------
GUIDE_PATH = Path("data/app/membership-panduan.jpg")       # gambar panduan unggahan admin (opsional)


@app.get("/membership", response_class=HTMLResponse)
def membership_page(request: Request):
    custom = GUIDE_PATH.exists()
    ver = int(GUIDE_PATH.stat().st_mtime) if custom else 1
    return render(request, "membership.html", guide=f"/membership/panduan.jpg?v={ver}")


@app.get("/membership/panduan.jpg")
def membership_guide():
    from fastapi.responses import FileResponse
    path = GUIDE_PATH if GUIDE_PATH.exists() else Path(__file__).parent / "static" / "membership-panduan.jpg"
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=3600"})


@app.post("/admin/membership/panduan")
async def admin_membership_guide(request: Request):
    require_admin(request)
    form = await request.form()
    check_csrf(request, form.get("csrf", ""))
    f = form.get("gambar")
    data = await f.read() if f is not None and hasattr(f, "read") else b""
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data)).convert("RGB")
        im.thumbnail((1200, 1600))
    except Exception:
        flash(request, "File bukan gambar yang valid (JPG/PNG/WEBP).", "err")
        return RedirectResponse("/admin#membership", status_code=303)
    GUIDE_PATH.parent.mkdir(parents=True, exist_ok=True)
    im.save(GUIDE_PATH, quality=86)
    flash(request, "Gambar panduan membership diperbarui.")
    return RedirectResponse("/admin#membership", status_code=303)


# ---------- aplikasi Android ----------
APK_PATH = Path("data/app/ultrascan.apk")


@app.get("/aplikasi", response_class=HTMLResponse)
def app_page(request: Request):
    info = None
    if APK_PATH.exists():
        st = APK_PATH.stat()
        info = {"size_mb": round(st.st_size / 1_048_576, 1),
                "updated": datetime.fromtimestamp(st.st_mtime, WIB)}
    return render(request, "aplikasi.html", apk=info)


@app.get("/aplikasi/ultrascan.apk")
def app_download():
    if not APK_PATH.exists():
        raise HTTPException(404)
    from fastapi.responses import FileResponse
    return FileResponse(APK_PATH, media_type="application/vnd.android.package-archive", filename="ultrascan.apk",
                        headers={"Cache-Control": "no-cache"})


@app.post("/admin/aplikasi")
async def admin_app_upload(request: Request):
    require_admin(request)
    form = await request.form()
    check_csrf(request, form.get("csrf", ""))
    f = form.get("apk")
    data = await f.read() if f is not None and hasattr(f, "read") else b""
    if len(data) < 100_000 or data[:2] != b"PK":
        flash(request, "File bukan APK yang valid. Pilih file ultrascan.apk hasil build.", "err")
        return RedirectResponse("/aplikasi", status_code=303)
    APK_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = APK_PATH.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(APK_PATH)
    flash(request, f"APK diperbarui ({len(data) / 1_048_576:.1f} MB). Member bisa langsung mengunduh versi baru.")
    return RedirectResponse("/aplikasi", status_code=303)


# ---------- screener (publik) ----------
_screener_running = {"on": False, "msg": ""}


def _run_screener_bg() -> None:
    from app import screener as sc
    try:
        with SessionLocal() as s:
            r = sc.run(s)
        _screener_running["msg"] = f"Selesai: {r['dipindai']} saham dipindai."
    except Exception as e:
        log.exception("screener gagal")
        _screener_running["msg"] = f"Gagal: {e}"
    finally:
        _screener_running["on"] = False


@app.get("/screener", response_class=HTMLResponse)
def screener_page(request: Request, k: str = "breakout"):
    from app import screener as sc
    if k not in sc.CATEGORIES:
        k = "breakout"
    with SessionLocal() as s:
        res = sc.last_result(s)
        admin = role_of(request) == "admin"
        cr = sc.criteria(s) if admin else None
        uni = sc.universe(s) if admin else []
        extra = sc._get(s, sc.KEY_UNIVERSE, []) if admin else []
    tanggal = date.fromisoformat(res["tanggal"]) if res and res.get("tanggal") else None
    return render(request, "screener.html", res=res, k=k, cats=sc.CATEGORIES, tanggal=tanggal, cr=cr,
                  uni=uni, extra=extra, running=_screener_running)


def _num(v: str, default: float) -> float:
    try:
        return float(v.replace(",", "."))
    except (ValueError, AttributeError):
        return default


@app.post("/admin/screener/kriteria")
async def admin_screener_criteria(request: Request):
    require_admin(request)
    form = await request.form()
    check_csrf(request, form.get("csrf", ""))
    from app import screener as sc
    d = sc.DEFAULT_CRITERIA
    with SessionLocal() as s:
        cr = sc.criteria(s)
        for key in ("min_harga", "min_nilai_juta", "maks_hasil"):
            cr[key] = max(0, _num(form.get(key, ""), cr[key]))
        for cat, params in d.items():
            if not isinstance(params, dict):
                continue
            for p, default in params.items():
                name = f"{cat}.{p}"
                if isinstance(default, bool):
                    cr[cat][p] = form.get(name) == "1"
                else:
                    cr[cat][p] = max(0, _num(form.get(name, ""), cr[cat][p]))
        sc.save_criteria(s, cr)
    flash(request, "Kriteria screener disimpan. Berlaku di pindaian berikutnya.")
    return RedirectResponse("/screener#kelola-screener", status_code=303)


@app.post("/admin/screener/saham")
def admin_screener_codes(request: Request, csrf: str = Form(""), codes: str = Form("")):
    require_admin(request)
    check_csrf(request, csrf)
    from app import screener as sc
    found = sc.parse_codes(codes)
    with SessionLocal() as s:
        sc.save_universe(s, found)
    flash(request, f"{len(found)} kode saham disimpan. Saham dari alert tetap ikut dipindai.")
    return RedirectResponse("/screener#kelola-screener", status_code=303)


@app.post("/admin/screener/jalan")
def admin_screener_run(request: Request, csrf: str = Form("")):
    require_admin(request)
    check_csrf(request, csrf)
    import threading
    if not _screener_running["on"]:
        _screener_running.update(on=True, msg="")
        threading.Thread(target=_run_screener_bg, daemon=True).start()
        flash(request, "Pindaian dimulai. Muat ulang halaman ini dalam 1-3 menit.")
    else:
        flash(request, "Pindaian masih berjalan.", "err")
    return RedirectResponse("/screener", status_code=303)


# ---------- backtest ----------
@app.get("/backtest", response_class=HTMLResponse)
def backtest_page(request: Request, jenis: str = "", dim: str = "ma20"):
    if role_of(request) not in ("admin", "member"):
        return render(request, "gate.html", ic="activity", title="Backtest pola",
                      sub="Peluang rebound tiap jenis sinyal dari alert yang sudah selesai.")
    from app import backtest as bt
    if dim not in bt.DIMENSIONS:
        dim = "ma20"
    with SessionLocal() as s:
        rows = bt.dataset(s)
        pending = s.query(Signal).filter(Signal.bt_features.is_(None)).count()
        slug_of = {r[0].signal_name: r[0].channel.slug for r in rows}
    names = sorted({r[0].signal_name for r in rows})
    jenis = jenis if jenis in names else ""
    sel = [r for r in rows if not jenis or r[0].signal_name == jenis]
    total = bt.stats([r[2] for r in sel]).to_dict()
    return render(request, "backtest.html", per=bt.per_signal(rows), names=names, jenis=jenis, dim=dim,
                  dims=bt.DIMENSIONS, brk=bt.breakdown(rows, dim, jenis or None), total=total, n_all=len(rows),
                  pending=pending, min_sample=bt.MIN_SAMPLE, slug_of=slug_of)


# ---------- laporan PDF ----------
@app.get("/laporan", response_class=HTMLResponse)
def report_page(request: Request, channel: str = "bot-1"):
    if role_of(request) not in ("admin", "member"):
        return render(request, "gate.html", ic="download", title="Laporan PDF",
                      sub="Rekap mingguan dan bulanan lengkap dengan grafik.")
    from app.report import recent_periods
    today = datetime.now(WIB).date()
    weeks, months = recent_periods(today)
    with SessionLocal() as s:
        ch = s.scalar(select(Channel).where(Channel.slug == channel, Channel.mode == "track"))
        if not ch:
            raise HTTPException(404)
        from app.report import all_time
        return render(request, "laporan.html", sel=ch, weeks=weeks, months=months, today=today,
                      semua=all_time(s, ch, today))


@app.get("/laporan/{slug}/{kind}/{value}.pdf")
def report_pdf(request: Request, slug: str, kind: str, value: str):
    if role_of(request) not in ("admin", "member"):
        raise HTTPException(403)
    from app.report import all_time, build_pdf, load_rows, parse_period
    with SessionLocal() as s:
        ch = s.scalar(select(Channel).where(Channel.slug == slug, Channel.mode == "track"))
        if not ch:
            raise HTTPException(404)
        try:
            per = all_time(s, ch, datetime.now(WIB).date()) if kind == "semua" else parse_period(kind, value)
        except (ValueError, IndexError):
            raise HTTPException(404)
        if per is None:
            raise HTTPException(404)
        pdf = build_pdf(ch, per, load_rows(s, ch, per), brand=settings.brand_name)
    name = f"laporan-{slug}-{per.slug}.pdf"
    return StreamingResponse(iter([pdf]), media_type="application/pdf",
                             headers={"Content-Disposition": f'inline; filename="{name}"', "Cache-Control": "no-store"})


# ---------- video member ----------
def _videos(s) -> list[Video]:
    return list(s.scalars(select(Video).order_by(Video.position, Video.id)))


@app.get("/video", response_class=HTMLResponse)
def video_page(request: Request, v: int | None = None):
    role = role_of(request)
    with SessionLocal() as s:
        vids = _videos(s)
        cur = next((x for x in vids if x.id == v), vids[0] if vids else None)
        if v is not None and (cur is None or cur.id != v):
            raise HTTPException(404)
        # Pengunjung umum hanya melihat judul; ID YouTube tidak dikirim ke browser mereka
        member = role in ("admin", "member")
        return render(request, "video.html", vids=vids, cur=cur, member=member,
                      edit=s.get(Video, int(request.query_params["ubah"])) if role == "admin"
                      and request.query_params.get("ubah", "").isdigit() else None)


def _video_form(title: str, url: str) -> tuple[str, str]:
    title = title.strip()
    vid = youtube_id(url)
    if not title:
        raise HTTPException(400, "Judul video wajib diisi.")
    if not vid:
        raise HTTPException(400, "Link YouTube tidak dikenali. Tempel link videonya, contoh https://youtu.be/xxxxxxxxxxx")
    return title[:150], vid


@app.post("/admin/video/baru")
def admin_video_new(request: Request, csrf: str = Form(""), title: str = Form(""), url: str = Form(""),
                    description: str = Form("")):
    require_admin(request)
    check_csrf(request, csrf)
    title, vid = _video_form(title, url)
    with SessionLocal() as s:
        last = max((x.position for x in _videos(s)), default=0)
        row = Video(title=title, youtube_id=vid, description=description.strip() or None, position=last + 1,
                    created_at=datetime.now(WIB))
        s.add(row)
        s.commit()
        new_id = row.id
    flash(request, f"Video \"{title}\" ditambahkan.")
    return RedirectResponse(f"/video?v={new_id}", status_code=303)


@app.post("/admin/video/{vid_id}/edit")
def admin_video_edit(request: Request, vid_id: int, csrf: str = Form(""), title: str = Form(""),
                     url: str = Form(""), description: str = Form(""), position: str = Form("")):
    require_admin(request)
    check_csrf(request, csrf)
    title, vid = _video_form(title, url)
    with SessionLocal() as s:
        row = s.get(Video, vid_id)
        if not row:
            raise HTTPException(404)
        row.title, row.youtube_id, row.description = title, vid, description.strip() or None
        if position.strip().lstrip("-").isdigit():
            row.position = int(position)
        s.commit()
    flash(request, "Video diperbarui.")
    return RedirectResponse(f"/video?v={vid_id}", status_code=303)


@app.post("/admin/video/{vid_id}/hapus")
def admin_video_delete(request: Request, vid_id: int, csrf: str = Form("")):
    require_admin(request)
    check_csrf(request, csrf)
    with SessionLocal() as s:
        row = s.get(Video, vid_id)
        if not row:
            raise HTTPException(404)
        s.delete(row)
        s.commit()
    flash(request, "Video dihapus dari halaman member. Video di YouTube tidak ikut terhapus.")
    return RedirectResponse("/video", status_code=303)


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    if exc.status_code == 403:
        return RedirectResponse(f"/login?next={request.url.path}", status_code=303)
    msg = exc.detail if exc.status_code == 400 else "Halaman tidak ditemukan, atau sinyal ini belum tampil untuk publik."
    resp = render(request, "error.html", code=exc.status_code, msg=msg)
    resp.status_code = exc.status_code
    return resp
