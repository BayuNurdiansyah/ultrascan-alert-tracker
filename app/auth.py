"""Login admin dan member. Admin dari .env, member 1 akun bersama dengan password yang berganti tiap bulan."""
from __future__ import annotations

import hmac
import secrets
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.config import settings
from app.models import Setting

WIB = ZoneInfo("Asia/Jakarta")
WORDS = ["banteng", "naik", "hijau", "target", "cuan", "sinyal", "tren", "breakout", "rebound", "volume",
         "candle", "gapup", "ara", "pullback", "scalp", "hunter", "swing", "profit"]


def _get(s: Session, key: str) -> str | None:
    row = s.get(Setting, key)
    return row.value if row else None


def _set(s: Session, key: str, value: str) -> None:
    row = s.get(Setting, key)
    if row:
        row.value = value
    else:
        s.add(Setting(key=key, value=value))


def _new_password() -> str:
    return f"{secrets.choice(WORDS)}{secrets.randbelow(900) + 100}{secrets.choice(WORDS)}"


def member_password(s: Session, now: datetime | None = None) -> tuple[str, str]:
    """Password member bulan ini. Otomatis dibuat baru saat bulan berganti. Mengembalikan (password, bulan)."""
    month = (now or datetime.now(WIB)).strftime("%Y-%m")
    if _get(s, "member_password_month") != month or not _get(s, "member_password"):
        _set(s, "member_password", _new_password())
        _set(s, "member_password_month", month)
        s.commit()
    return _get(s, "member_password"), month


def regenerate_member_password(s: Session) -> str:
    _set(s, "member_password", _new_password())
    _set(s, "member_password_month", datetime.now(WIB).strftime("%Y-%m"))
    s.commit()
    return _get(s, "member_password")


def check_login(s: Session, username: str, password: str) -> str | None:
    """Mengembalikan role ('admin' / 'member') atau None."""
    u, p = (username or "").strip().lower(), password or ""
    if settings.admin_password and u == settings.admin_username.lower() \
            and hmac.compare_digest(p, settings.admin_password):
        return "admin"
    if u == settings.member_username.lower():
        current, _ = member_password(s)
        if hmac.compare_digest(p, current):
            return "member"
    return None
