"""Dashboard web.  uvicorn app.web.main:app --reload"""
from __future__ import annotations

import csv
import io
import json
import math
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup
from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal, init_db
from app.models import Channel, Signal
from app.web.stats import WIB, Filter, analysis, local, query_signals, sort_rows, summary

BASE = Path(__file__).parent
app = FastAPI(title="Ultrascan", docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
tpl = Jinja2Templates(directory=BASE / "templates")
PAGE_SIZE = 15


@app.on_event("startup")
def _startup():
    init_db()


# ---------- helper template ----------
@lru_cache(maxsize=64)
def _icon_svg(name: str) -> str:
    raw = (BASE / "static" / "icons" / f"{name}.svg").read_text()
    return raw[raw.index("<svg"):]


def icon(name: str, cls: str = "i") -> Markup:
    svg = _icon_svg(name).replace('class="lucide', f'class="{cls} lucide', 1)
    return Markup(svg)


def rp(v) -> str:
    return "-" if v is None else f"{v:,.0f}".replace(",", ".")


def pct(v, sign: bool = True) -> str:
    if v is None:
        return "-"
    s = f"{v:+.2f}" if sign else f"{v:.2f}"
    return s.replace(".", ",") + "%"


def hplus(day_idx) -> str:
    return "-" if day_idx is None else f"H+{day_idx + 1}"


def qs(f: Filter, **kw) -> str:
    """Query string filter saat ini, dengan beberapa nilai diganti."""
    from urllib.parse import urlencode
    d = {"period": f.period, "start": f.start.isoformat() if f.start else "", "end": f.end.isoformat() if f.end else "",
         "status": f.status, "stock": f.stock, "signal": f.signal, "sort": f.sort, "order": f.order, "page": f.page}
    d.update(kw)
    if "page" not in kw:
        d["page"] = 1
    return "?" + urlencode({k: v for k, v in d.items() if v not in ("", None, "semua") or k == "period" and v != "semua"})


tpl.env.globals.update(icon=icon, rp=rp, pct=pct, hplus=hplus, local=local, qs=qs)


def role_of(request: Request) -> str:
    """Modul akses (admin/member/umum) menyusul. Sementara dari .env: DEV_ROLE."""
    return getattr(settings, "dev_role", "umum") or "umum"


def _filter(request: Request) -> Filter:
    q = request.query_params

    def d(v):
        try:
            return date.fromisoformat(v) if v else None
        except ValueError:
            return None
    return Filter(period=q.get("period", "semua"), start=d(q.get("start")), end=d(q.get("end")),
                  status=q.get("status", ""), stock=q.get("stock", "").upper(), signal=q.get("signal", ""),
                  sort=q.get("sort", "waktu"), order=q.get("order", "desc"), page=max(1, int(q.get("page", 1) or 1)))


def _rows(s, ch, f, role, now):
    visible = None if role in ("admin", "member") else now - timedelta(minutes=ch.public_delay_minutes)
    return query_signals(s, ch, f, visible_before=visible, today=now.date())


# ---------- halaman ----------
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
        channels = list(s.scalars(select(Channel).where(Channel.mode == "track").order_by(Channel.id)))
        all_rows = _rows(s, ch, Filter(), role, now)
        rows = sort_rows(_rows(s, ch, f, role, now), f)
        sm = summary(rows, now.date())
        an = analysis(rows)
        signal_names = sorted({r.signal_name for r in all_rows})
        pages = max(1, math.ceil(len(rows) / PAGE_SIZE))
        page = min(f.page, pages)
        page_rows = rows[(page - 1) * PAGE_SIZE: page * PAGE_SIZE]
        last_update = max((r.alert_time for r in all_rows), default=None)
        charts = {
            "jam": [f"{h:02d}:00" for h in range(9, 16)], "perHour": an.per_hour,
            "hari": ["Sen", "Sel", "Rab", "Kam", "Jum"], "perDay": an.per_day, "dayWin": an.day_win,
            "dayLose": an.day_lose, "spark": {"total": sm.spark_total, "win": sm.spark_win,
                                               "winrate": sm.spark_winrate, "tracking": sm.spark_tracking},
            "hit": an.hit_h1_pct, "win": sm.win, "lose": sm.lose, "tracking": sm.tracking,
        }
        return tpl.TemplateResponse(request, "channel.html", dict(
            ch=ch, channels=channels, role=role, f=f, rows=page_rows, total_rows=len(rows), page=page, pages=pages,
            sm=sm, an=an, signal_names=signal_names, charts=Markup(json.dumps(charts)), now=now,
            last_update=last_update, query=request.url.query))


@app.get("/channel/{slug}/csv")
def channel_csv(request: Request, slug: str):
    role = role_of(request)
    now = datetime.now(WIB)
    f = _filter(request)
    with SessionLocal() as s:
        ch = s.scalar(select(Channel).where(Channel.slug == slug))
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
                        r.tp_price, r.h0_high or "", r.peak_high or "", r.max_gain_pct if r.max_gain_pct is not None else "",
                        hplus(r.max_gain_day) if r.max_gain_day is not None else "", r.max_drawdown_pct or "",
                        r.floating_pct if r.floating_pct is not None else "", (r.days_tracked or 0) + 1, r.status])
    name = f"ultrascan-{slug}-{now:%Y%m%d-%H%M}.csv"
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.get("/sinyal/{sid}", response_class=HTMLResponse)
def signal_page(request: Request, sid: int):
    role = role_of(request)
    now = datetime.now(WIB)
    with SessionLocal() as s:
        sig = s.get(Signal, sid)
        if not sig:
            raise HTTPException(404)
        ch = sig.channel
        if role not in ("admin", "member") and local(sig.alert_time) > now - timedelta(minutes=ch.public_delay_minutes):
            raise HTTPException(404)
        days = list(sig.days)
        same_stock = sorted(s.scalars(select(Signal).where(Signal.stock == sig.stock, Signal.channel_id == ch.id)),
                            key=lambda r: r.alert_time, reverse=True)[:20]
        same_signal = list(s.scalars(select(Signal).where(Signal.signal_name == sig.signal_name,
                                                          Signal.channel_id == ch.id)))
        w = sum(1 for r in same_signal if r.status == "WIN")
        lo = sum(1 for r in same_signal if r.status == "LOSE")
        recap_signal = {"total": len(same_signal), "win": w, "lose": lo,
                        "winrate": round(w / (w + lo) * 100, 1) if w + lo else None}
        chart = {"labels": [f"H{d.day_index + 1}" for d in days], "high": [d.high for d in days],
                 "low": [d.low for d in days], "close": [d.close for d in days],
                 "entry": sig.entry_price, "tp": sig.tp_price}
        channels = list(s.scalars(select(Channel).where(Channel.mode == "track").order_by(Channel.id)))
        return tpl.TemplateResponse(request, "signal.html", dict(
            sig=sig, ch=ch, channels=channels, role=role, days=days, same_stock=same_stock,
            recap_signal=recap_signal, chart=Markup(json.dumps(chart)), now=now))
