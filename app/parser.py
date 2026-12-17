"""Pembaca pesan alert Telegram menjadi data sinyal.

Format yang didukung:
- Formula DSI:   [15/12/2026 09:46:30] Formula-based alert / Name: ARB HUNTER - SCANTRA / New: /PICO:133 / link
- Manual BSJP:   Singnal Name: #BSJP / Stock: DEWI / Signal Price: 298
- Manual BOW:    Singnal Name: #BOW / Stock: UNIQ / Buy 1 : 100 / Buy 2 : 90 / Buy 3 : 80
- Swing/Invest:  sama seperti manual, opsional baris TP dan SL
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

WIB = ZoneInfo("Asia/Jakarta")

# Peta link DSI ke nama sinyal, diambil dari data web lama. Bisa ditambah dari admin.
DEFAULT_URL_MAP: dict[str, str] = {
    "546018": "SCALP 1",
    "546020": "SCALP 2",
    "546021": "SCALP 3",
    "546023": "SCALP 4",
    "546024": "SCALP 5",
    "546897": "ARB HUNTER 1",
    "546898": "ARB HUNTER 2",
    "546899": "ARB HUNTER 3",
    "546900": "ARB HUNTER 4",
    "547057": "ARB HUNTER 5",
    "553636": "ARB HUNTER 6",
}

KNOWN_BRAND_SUFFIX = re.compile(r"\s*-\s*(SCANTRA|ULTRASCAN)\b.*$", re.I)


@dataclass
class ParsedEntry:
    level: int          # 1 untuk sinyal biasa, 1-3 untuk BOW
    price: int


@dataclass
class ParsedSignal:
    source_format: str  # formula | manual
    signal_name: str    # mis. "SCALP 1", "ARB HUNTER 6", "BSJP", "BOW"
    signal_family: str  # SCALP | ARB HUNTER | SWING | BSJP | BOW | INVESTASI | LAINNYA
    stock: str
    entries: list[ParsedEntry]
    alert_time: datetime
    url: str | None = None
    tp: int | None = None
    sl: int | None = None
    raw: str = field(default="", repr=False)


def _norm(text: str) -> str:
    text = text.replace("\u00a0", " ").replace("：", ":")
    return "\n".join(line.strip() for line in text.strip().splitlines() if line.strip())


def _to_int(value: str) -> int:
    digits = re.sub(r"[^\d]", "", value)
    return int(digits) if digits else 0


def family_of(name: str) -> str:
    n = name.upper()
    if n.startswith("SCALP"):
        return "SCALP"
    if n.startswith("ARB"):
        return "ARB HUNTER"
    if n.startswith("SWING"):
        return "SWING"
    if n.startswith("BSJP"):
        return "BSJP"
    if n.startswith("BOW") or "WEAKNESS" in n:
        return "BOW"
    if n.startswith("INVEST"):
        return "INVESTASI"
    return "LAINNYA"


def _clean_signal_name(name: str) -> str:
    name = KNOWN_BRAND_SUFFIX.sub("", name).strip().lstrip("#").strip()
    name = re.sub(r"\s+", " ", name).upper()
    name = re.sub(r"^SCALPING", "SCALP", name)
    if name in {"BUY ON WEAKNESS", "BOW"}:
        return "BOW"
    if name.startswith("SWING"):
        return "SWING"
    return name


# ---------- Formula DSI ----------
_RE_TS = re.compile(r"\[(\d{1,2})/(\d{1,2})/(\d{4})\s+(\d{1,2}):(\d{2})(?::(\d{2}))?\]")
_RE_NAME = re.compile(r"^Name\s*:\s*(.+)$", re.I | re.M)
_RE_NEW = re.compile(r"^New\s*:\s*(.+)$", re.I | re.M)
_RE_TICKER = re.compile(r"/?([A-Z]{4})\s*:\s*([\d.,]+)")
_RE_URL = re.compile(r"https?://\S*datasaham\.id/fba/(\d+)\S*", re.I)


def parse_formula(text: str, received_at: datetime, url_map: dict[str, str] | None = None) -> list[ParsedSignal]:
    url_map = url_map or DEFAULT_URL_MAP
    t = _norm(text)
    if "formula" not in t.lower() or not _RE_NEW.search(t):
        return []

    m = _RE_TS.search(t)
    if m:
        d, mo, y, h, mi, s = m.groups()
        alert_time = datetime(int(y), int(mo), int(d), int(h), int(mi), int(s or 0), tzinfo=WIB)
    else:
        alert_time = received_at.astimezone(WIB)

    url_m = _RE_URL.search(t)
    url = url_m.group(0) if url_m else None
    fba_id = url_m.group(1) if url_m else None

    name_m = _RE_NAME.search(t)
    raw_name = name_m.group(1) if name_m else ""
    name = _clean_signal_name(raw_name)
    # Nama tanpa nomor (mis. "ARB HUNTER") dilengkapi dari peta link
    if fba_id and fba_id in url_map and not re.search(r"\d", name):
        name = url_map[fba_id]
    if not name and fba_id in url_map:
        name = url_map[fba_id]

    signals = []
    for ticker, price in _RE_TICKER.findall(_RE_NEW.search(t).group(1)):
        signals.append(ParsedSignal(
            source_format="formula", signal_name=name or "LAINNYA", signal_family=family_of(name),
            stock=ticker.upper(), entries=[ParsedEntry(1, _to_int(price))],
            alert_time=alert_time, url=url, raw=text,
        ))
    return signals


# ---------- Manual (BSJP, BOW, Swing, Investasi) ----------
_RE_SIGNAL_NAME = re.compile(r"^S\w*n\w*l\s*Name\s*:\s*(.+)$", re.I | re.M)   # toleran "Singnal"
_RE_STOCK = re.compile(r"^(?:Stock|Saham|Emiten|Kode)\s*:\s*/?([A-Za-z]{4})\b", re.I | re.M)
_RE_PRICE = re.compile(r"^(?:Signal\s*)?(?:Price|Harga|Entry)\s*:\s*([\d.,]+)", re.I | re.M)
_RE_BUY = re.compile(r"^Buy\s*(\d)\s*:\s*([\d.,]+)", re.I | re.M)
_RE_TP = re.compile(r"^(?:TP|Target(?:\s*Price)?)\s*\d*\s*:\s*([\d.,]+)", re.I | re.M)
_RE_SL = re.compile(r"^(?:SL|Stop\s*Loss)\s*:\s*([\d.,]+)", re.I | re.M)


def parse_manual(text: str, received_at: datetime) -> list[ParsedSignal]:
    t = _norm(text)
    name_m = _RE_SIGNAL_NAME.search(t)
    stock_m = _RE_STOCK.search(t)
    if not name_m or not stock_m:
        return []
    name = _clean_signal_name(name_m.group(1))

    entries = [ParsedEntry(int(lvl), _to_int(p)) for lvl, p in _RE_BUY.findall(t)]
    if not entries:
        p = _RE_PRICE.search(t)
        if not p:
            return []
        entries = [ParsedEntry(1, _to_int(p.group(1)))]
    entries = [e for e in sorted(entries, key=lambda e: e.level) if e.price > 0]
    if not entries:
        return []

    tp = _RE_TP.search(t)
    sl = _RE_SL.search(t)
    return [ParsedSignal(
        source_format="manual", signal_name=name, signal_family=family_of(name),
        stock=stock_m.group(1).upper(), entries=entries,
        alert_time=received_at.astimezone(WIB),
        tp=_to_int(tp.group(1)) if tp else None, sl=_to_int(sl.group(1)) if sl else None, raw=text,
    )]


def parse_message(text: str, received_at: datetime, url_map: dict[str, str] | None = None) -> list[ParsedSignal]:
    """Coba semua format. Pesan yang bukan sinyal menghasilkan list kosong."""
    if not text:
        return []
    return parse_formula(text, received_at, url_map) or parse_manual(text, received_at)
