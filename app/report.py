"""Laporan PDF mingguan dan bulanan per channel, lengkap dengan grafik.

  python -m app.report minggu bot-1 2026-12-14     laporan minggu yang memuat tanggal itu (Senin-Minggu)
  python -m app.report bulan bot-1 2026-12         laporan bulan Desember 2026
"""
from __future__ import annotations

import io
import statistics
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from reportlab.lib import colors  # noqa: E402
from reportlab.lib.enums import TA_RIGHT  # noqa: E402
from reportlab.lib.pagesizes import A4  # noqa: E402
from reportlab.lib.styles import ParagraphStyle  # noqa: E402
from reportlab.lib.units import mm  # noqa: E402
from reportlab.platypus import (Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table,  # noqa: E402
                                TableStyle)
from sqlalchemy import select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.models import Channel, Signal  # noqa: E402
from app.parser import WIB  # noqa: E402

BULAN = ["", "Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli", "Agustus", "September", "Oktober",
         "November", "Desember"]
HARI = ["Sen", "Sel", "Rab", "Kam", "Jum", "Sab", "Min"]
INK, MUTED, EDGE = "#0f1530", "#56617e", "#dfe3ee"
UP, DOWN, AMBER, BRAND = "#0f9a52", "#d62649", "#d99a17", "#e2242c"


@dataclass
class Period:
    kind: str          # minggu | bulan
    start: date
    end: date          # inklusif

    @property
    def label(self) -> str:
        if self.kind == "semua":
            s, e = self.start, self.end
            return f"Semua waktu, {s.day} {BULAN[s.month]} {s.year} - {e.day} {BULAN[e.month]} {e.year}"
        if self.kind == "bulan":
            return f"{BULAN[self.start.month]} {self.start.year}"
        s, e = self.start, self.end
        if s.month == e.month:
            return f"{s.day} - {e.day} {BULAN[e.month]} {e.year}"
        left = f"{s.day} {BULAN[s.month]}" + (f" {s.year}" if s.year != e.year else "")
        return f"{left} - {e.day} {BULAN[e.month]} {e.year}"

    @property
    def slug(self) -> str:
        return f"{self.kind}-{self.end.isoformat()}" if self.kind == "semua" else f"{self.kind}-{self.start.isoformat()}"


def week_of(d: date) -> Period:
    start = d - timedelta(days=d.weekday())
    return Period("minggu", start, start + timedelta(days=6))


def month_of(d: date) -> Period:
    start = d.replace(day=1)
    nxt = (start + timedelta(days=32)).replace(day=1)
    return Period("bulan", start, nxt - timedelta(days=1))


def recent_periods(today: date, weeks: int = 8, months: int = 6) -> tuple[list[Period], list[Period]]:
    ws = [week_of(today - timedelta(weeks=i)) for i in range(weeks)]
    ms, d = [], today.replace(day=1)
    for _ in range(months):
        ms.append(month_of(d))
        d = (d - timedelta(days=1)).replace(day=1)
    return ws, ms


def _wib(t: datetime) -> datetime:
    return (t if t.tzinfo else t.replace(tzinfo=WIB)).astimezone(WIB)


def load_rows(s: Session, ch: Channel, p: Period) -> list[Signal]:
    lo = datetime.combine(p.start, time(0, 0), WIB)
    hi = datetime.combine(p.end + timedelta(days=1), time(0, 0), WIB)
    rows = s.scalars(select(Signal).where(Signal.channel_id == ch.id, Signal.alert_time >= lo,
                                          Signal.alert_time < hi).order_by(Signal.alert_time))
    # Level BOW yang belum tersentuh/kedaluwarsa bukan posisi, jadi tidak dihitung
    return [r for r in rows if r.status not in ("WAITING_ENTRY", "EXPIRED")]


# ---------- angka ----------
def _wr(w: int, lo: int) -> float | None:
    return round(w / (w + lo) * 100, 1) if w + lo else None


def compute(rows: list[Signal]) -> dict:
    c = Counter(r.status for r in rows)
    gains = [r.max_gain_pct for r in rows if r.max_gain_pct is not None]
    per = defaultdict(list)
    for r in rows:
        per[r.signal_name].append(r)
    jenis = []
    for name, rs in per.items():
        cc = Counter(r.status for r in rs)
        g = [r.max_gain_pct for r in rs if r.max_gain_pct is not None]
        days = [r.tp_hit_day + 1 for r in rs if r.status == "WIN" and r.tp_hit_day is not None]
        jenis.append({"nama": name, "total": len(rs), "win": cc["WIN"], "lose": cc["LOSE"],
                      "tracking": cc["TRACKING"], "wr": _wr(cc["WIN"], cc["LOSE"]),
                      "avg": round(sum(g) / len(g), 2) if g else None,
                      "hari": statistics.median(days) if days else None})
    jenis.sort(key=lambda x: (-x["total"], x["nama"]))
    top = sorted((r for r in rows if r.max_gain_pct is not None), key=lambda r: -r.max_gain_pct)[:10]
    return {"total": len(rows), "win": c["WIN"], "lose": c["LOSE"], "tracking": c["TRACKING"],
            "wr": _wr(c["WIN"], c["LOSE"]), "avg": round(sum(gains) / len(gains), 2) if gains else None,
            "best": top[0] if top else None, "jenis": jenis, "top": top}


# ---------- grafik ----------
def _style_ax(ax):
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(EDGE)
    ax.tick_params(colors=MUTED, labelsize=8, length=0)
    ax.grid(color=EDGE, linewidth=.6)
    ax.set_axisbelow(True)


def _png(fig) -> io.BytesIO:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=200, bbox_inches="tight")
    plt.close(fig)
    buf.seek(0)
    return buf


def chart_jenis(jenis: list[dict]) -> io.BytesIO:
    names = [j["nama"] for j in jenis][::-1]
    w = [j["win"] for j in jenis][::-1]
    lo = [j["lose"] for j in jenis][::-1]
    tr = [j["tracking"] for j in jenis][::-1]
    fig, ax = plt.subplots(figsize=(7.2, max(1.6, .34 * len(names) + .6)))
    ax.barh(names, w, color=UP, label="Win", height=.62)
    ax.barh(names, lo, left=w, color=DOWN, label="Lose", height=.62)
    ax.barh(names, tr, left=[a + b for a, b in zip(w, lo)], color=AMBER, label="Tracking", height=.62)
    for i, j in enumerate(jenis[::-1]):
        total = j["win"] + j["lose"] + j["tracking"]
        txt = f"  {j['wr']:.0f}% win" if j["wr"] is not None else "  belum ada hasil"
        ax.text(total, i, txt, va="center", fontsize=8, color=INK)
    ax.margins(x=.18)
    _style_ax(ax)
    ax.grid(axis="y", visible=False)
    ax.legend(loc="lower left", fontsize=8, frameon=False, ncol=3, bbox_to_anchor=(0, 1.0))
    return _png(fig)


def chart_harian(rows: list[Signal], p: Period) -> io.BytesIO:
    days = [p.start + timedelta(days=i) for i in range((p.end - p.start).days + 1)]
    days = [d for d in days if d.weekday() < 5]
    if len(days) > 45:          # periode panjang: per minggu (Senin)
        weeks = sorted({d - timedelta(days=d.weekday()) for d in days})
        idx = {d: weeks.index(d - timedelta(days=d.weekday())) for d in days}
        days = weeks
        weekly = True
    else:
        idx = {d: i for i, d in enumerate(days)}
        weekly = False
    w, lo, tr = [0] * len(days), [0] * len(days), [0] * len(days)
    for r in rows:
        i = idx.get(_wib(r.alert_time).date())
        if i is None:
            continue
        (w if r.status == "WIN" else lo if r.status == "LOSE" else tr)[i] += 1
    if weekly:
        labels = [f"{d.day}/{d.month}" for d in days]
    else:
        labels = [f"{HARI[d.weekday()]}\n{d.day}" if p.kind == "minggu" else
                  (str(d.day) if p.kind == "bulan" else f"{d.day}/{d.month}") for d in days]
    fig, ax = plt.subplots(figsize=(7.2, 2.3))
    x = range(len(days))
    ax.bar(x, w, color=UP, width=.66, label="Win")
    ax.bar(x, lo, bottom=w, color=DOWN, width=.66, label="Lose")
    ax.bar(x, tr, bottom=[a + b for a, b in zip(w, lo)], color=AMBER, width=.66, label="Tracking")
    ax.set_xticks(list(x), labels)
    if len(labels) > 25:
        ax.tick_params(axis="x", labelrotation=90, labelsize=6.5)
    _style_ax(ax)
    ax.grid(axis="x", visible=False)
    ax.yaxis.get_major_locator().set_params(integer=True)
    ax.legend(loc="upper left", fontsize=8, frameon=False, ncol=3, bbox_to_anchor=(0, 1.18))
    return _png(fig)


# ---------- PDF ----------
def _pct(v, sign=True) -> str:
    if v is None:
        return "-"
    s = f"{v:+.2f}%" if sign else f"{v:.1f}%"
    return s.replace(".", ",")


def _rp(v) -> str:
    return "-" if v is None else f"{v:,.0f}".replace(",", ".")


def build_pdf(ch: Channel, p: Period, rows: list[Signal], now: datetime | None = None,
              brand: str = "Ultrascan") -> bytes:
    now = now or datetime.now(WIB)
    data = compute(rows)
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=16 * mm, rightMargin=16 * mm, topMargin=14 * mm,
                            bottomMargin=16 * mm, title=f"Laporan {ch.name} {p.label}", author=brand)
    W = A4[0] - 32 * mm
    st = {
        "eyebrow": ParagraphStyle("e", fontName="Helvetica-Bold", fontSize=9, textColor=colors.HexColor(BRAND)),
        "h1": ParagraphStyle("h1", fontName="Helvetica-Bold", fontSize=20, leading=24, textColor=colors.HexColor(INK)),
        "sub": ParagraphStyle("s", fontName="Helvetica", fontSize=9.5, textColor=colors.HexColor(MUTED), leading=13),
        "h2": ParagraphStyle("h2", fontName="Helvetica-Bold", fontSize=12.5, textColor=colors.HexColor(INK),
                             spaceBefore=10, spaceAfter=6),
        "small": ParagraphStyle("sm", fontName="Helvetica", fontSize=8, textColor=colors.HexColor(MUTED), leading=11),
        "kpi_v": ParagraphStyle("kv", fontName="Helvetica-Bold", fontSize=17, leading=20, textColor=colors.HexColor(INK)),
        "kpi_l": ParagraphStyle("kl", fontName="Helvetica", fontSize=8, textColor=colors.HexColor(MUTED)),
        "right": ParagraphStyle("r", fontName="Helvetica", fontSize=8, alignment=TA_RIGHT, textColor=colors.HexColor(MUTED)),
    }
    kind = {"minggu": "Laporan mingguan", "bulan": "Laporan bulanan"}.get(p.kind, "Laporan semua waktu")
    story = [Paragraph(f"{kind} {brand}", st["eyebrow"]), Spacer(1, 3),
             Paragraph(f"{ch.name}", st["h1"]),
             Paragraph(f"Alert {p.label}. Status per {now:%d/%m/%Y %H:%M} WIB.", st["sub"]), Spacer(1, 10)]

    def kpi(val, label, color=INK):
        return [Paragraph(f'<font color="{color}">{val}</font>', st["kpi_v"]), Paragraph(label, st["kpi_l"])]

    best = data["best"]
    kpis = [kpi(str(data["total"]), "Total alert"), kpi(str(data["win"]), "Win", UP),
            kpi(str(data["lose"]), "Lose", DOWN), kpi(str(data["tracking"]), "Masih tracking", AMBER),
            kpi(_pct(data["wr"], False), "Win rate (win / selesai)"),
            kpi(_pct(data["avg"]), "Rata-rata max gain", UP if (data["avg"] or 0) > 0 else INK)]
    t = Table([kpis[:3], kpis[3:]], colWidths=[W / 3] * 3)
    t.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), .6, colors.HexColor(EDGE)),
                           ("INNERGRID", (0, 0), (-1, -1), .6, colors.HexColor(EDGE)),
                           ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 8),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 8), ("LEFTPADDING", (0, 0), (-1, -1), 10)]))
    story += [t]
    if best:
        story += [Spacer(1, 6), Paragraph(
            f"Kenaikan tertinggi: <b>{best.stock}</b> ({best.signal_name}) {_pct(best.max_gain_pct)} "
            f"dari {_rp(best.entry_price)} ke {_rp(best.peak_high)}, H+{(best.max_gain_day or 0) + 1}.", st["sub"])]

    if not rows:
        story += [Spacer(1, 16), Paragraph("Belum ada alert pada periode ini.", st["sub"])]
    else:
        story += [Paragraph("Alert per minggu" if (p.end - p.start).days > 63 else "Alert per hari", st["h2"]), Image(chart_harian(rows, p), width=W, height=W * 2.3 / 7.2 * 1.08)]
        story += [KeepTogether([Paragraph("Hasil per jenis sinyal", st["h2"]),
                                Image(chart_jenis(data["jenis"]), width=W,
                                      height=W * max(1.6, .34 * len(data["jenis"]) + .6) / 7.2 * 1.04)])]

        head = ["Jenis sinyal", "Alert", "Win", "Lose", "Tracking", "Win rate", "Rerata max", "Median TP"]
        body = [[j["nama"], j["total"], j["win"], j["lose"], j["tracking"], _pct(j["wr"], False), _pct(j["avg"]),
                 f"H+{j['hari']:g}".replace(".", ",") if j["hari"] is not None else "-"] for j in data["jenis"]]
        story += [Spacer(1, 6), _table([head] + body, [W * .2] + [W * .8 / 7] * 7)]

        head = ["#", "Saham", "Jenis", "Alert", "Harga", "Tertinggi", "Max gain", "Hari", "Status"]
        body = []
        for i, r in enumerate(data["top"], 1):
            body.append([i, r.stock, r.signal_name + (f" B{r.level}" if r.signal_family == "BOW" else ""),
                         _wib(r.alert_time).strftime("%d/%m %H:%M"), _rp(r.entry_price), _rp(r.peak_high),
                         _pct(r.max_gain_pct), f"H+{(r.max_gain_day or 0) + 1}", r.status.title()])
        story += [KeepTogether([Paragraph("10 kenaikan tertinggi", st["h2"]),
                                _table([head] + body, [W * f for f in (.05, .09, .17, .13, .1, .11, .12, .08, .15)],
                                       status_col=8)])]

    story += [Spacer(1, 12), Paragraph(
        "Win: harga menyentuh target +1,5% dalam 30 hari (hari alert = H1). Lose: target tidak tersentuh sampai H30. "
        "Win rate dihitung dari sinyal yang sudah selesai; sinyal yang masih tracking bisa berubah status. "
        "Hanya harga setelah jam alert yang dihitung. Data harga dari Yahoo Finance. Bukan rekomendasi investasi.",
        st["small"])]

    def footer(canvas, d):
        canvas.saveState()
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(colors.HexColor(MUTED))
        canvas.drawString(16 * mm, 9 * mm, f"{brand}  |  {ch.name}  |  {p.label}")
        canvas.drawRightString(A4[0] - 16 * mm, 9 * mm, f"Halaman {d.page}")
        canvas.setFillColor(colors.HexColor(BRAND))
        canvas.rect(0, A4[1] - 4, A4[0], 4, stroke=0, fill=1)
        canvas.restoreState()

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()


def _table(rows: list[list], widths: list[float], status_col: int | None = None) -> Table:
    t = Table([[str(c) for c in r] for r in rows], colWidths=widths, repeatRows=1)
    style = [("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 7.8), ("FONT", (0, 1), (-1, -1), "Helvetica", 8),
             ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor(MUTED)), ("TEXTCOLOR", (0, 1), (-1, -1), colors.HexColor(INK)),
             ("LINEBELOW", (0, 0), (-1, 0), .8, colors.HexColor(INK)),
             ("LINEBELOW", (0, 1), (-1, -1), .4, colors.HexColor(EDGE)),
             ("ALIGN", (1, 0), (-1, -1), "RIGHT"), ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]
    if status_col is not None:
        style += [("ALIGN", (1, 0), (3, -1), "LEFT")]
        for i, r in enumerate(rows[1:], 1):
            col = {"Win": UP, "Lose": DOWN, "Tracking": AMBER}.get(str(r[status_col]))
            if col:
                style.append(("TEXTCOLOR", (status_col, i), (status_col, i), colors.HexColor(col)))
    else:
        style.append(("ALIGN", (0, 0), (0, -1), "LEFT"))
    t.setStyle(TableStyle(style))
    return t


def all_time(s: Session, ch: Channel, today: date) -> Period | None:
    from sqlalchemy import func
    first = s.scalar(select(func.min(Signal.alert_time)).where(Signal.channel_id == ch.id))
    return Period("semua", _wib(first).date(), today) if first else None


def parse_period(kind: str, value: str) -> Period:
    if kind == "minggu":
        return week_of(date.fromisoformat(value))
    if kind == "bulan":
        y, m = value[:7].split("-")
        return month_of(date(int(y), int(m), 1))
    raise ValueError("jenis laporan harus minggu atau bulan")


if __name__ == "__main__":
    from app.config import settings
    from app.db import SessionLocal, init_db
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    kind, slug, value = sys.argv[1:]
    init_db()
    per = parse_period(kind, value)
    with SessionLocal() as s:
        channel = s.scalar(select(Channel).where(Channel.slug == slug))
        if not channel:
            sys.exit(f"Channel {slug} tidak ada")
        pdf = build_pdf(channel, per, load_rows(s, channel, per), brand=settings.brand_name)
    out = f"laporan-{slug}-{per.slug}.pdf"
    with open(out, "wb") as f:
        f.write(pdf)
    print(f"Tersimpan: {out}")
