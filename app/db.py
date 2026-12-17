from __future__ import annotations

import os

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.models import Base, Channel, SignalProfile


def make_engine(url: str | None = None):
    url = url or settings.database_url
    if url.startswith("sqlite:///") and not url.startswith("sqlite:///:memory:"):
        os.makedirs(os.path.dirname(url.removeprefix("sqlite:///")) or ".", exist_ok=True)
    if url.startswith("sqlite"):
        # Userbot dan scheduler menulis bersamaan: tunggu giliran, jangan langsung error "database is locked"
        eng = create_engine(url, future=True, connect_args={"timeout": 30})
        from sqlalchemy import event

        @event.listens_for(eng, "connect")
        def _wal(dbapi_conn, _):
            if ":memory:" not in url:
                dbapi_conn.execute("PRAGMA journal_mode=WAL")
        return eng
    return create_engine(url, future=True, pool_pre_ping=True)


engine = make_engine()
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

# Profil default dari juknis + keputusan client (TP 1,5%, LOSE setelah H30)
DEFAULT_PROFILES = [
    dict(family="SCALP", timeframe="15m", notes="Haka max 2 tik dari harga alert. Best time 09.00-10.00. SL MA20 lalu MA60 TF 15 menit. Hindari papan akselerasi dan emiten lelet."),
    dict(family="ARB HUNTER", timeframe="2h", notes="Haka max 1 tik di atas alert. Utamakan alert 09.00-09.30. SL MA20 lalu MA60 TF 2 jam. Hindari saat IHSG drop parah."),
    dict(family="BSJP", timeframe="30m", notes="Harapan gap up besok. SL MA20 lalu MA60 TF 30 menit. Hindari potensi UMA/suspend dan emiten lelet."),
    dict(family="SWING", timeframe="1d", notes="MA20 dan MA60 TF 1 day."),
    dict(family="BOW", timeframe="1d", notes="Beli bertahap. MA20 dan MA60 TF 1 day."),
    dict(family="INVESTASI", timeframe="1d", notes="MA20 dan MA60 TF 1 day."),
    dict(family="LAINNYA", timeframe="1d", notes=""),
]

DEFAULT_CHANNELS = [
    dict(slug="bot-1", name="Ultrascan Alert", mode="track", session_name="hp1", source_chat="DataSaham0Bot"),
    dict(slug="bot-2", name="Manual BSJP & BOW", mode="track", session_name="hp1"),
    dict(slug="scantra", name="SCANTRA - FULL ACCESS", mode="forward", session_name="hp2",
         source_chat="DataSaham0Bot", is_public=False),
]


# Kolom yang ditambahkan setelah database pertama dibuat (create_all tidak menambah kolom ke tabel lama)
_LATE_COLUMNS = {
    "channels": {"forward_style": "VARCHAR(10) NOT NULL DEFAULT 'asli'"},
    "signals": {"ai_data": "TEXT", "ai_at": "TIMESTAMP WITH TIME ZONE", "bt_features": "TEXT", "raw_text": "TEXT"},
    "signal_days": {"open": "INTEGER", "volume": "BIGINT"},
}


def _add_missing_columns(eng) -> None:
    from sqlalchemy import inspect, text
    insp = inspect(eng)
    with eng.begin() as conn:
        for table, cols in _LATE_COLUMNS.items():
            have = {c["name"] for c in insp.get_columns(table)}
            for name, ddl in cols.items():
                if name not in have:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))


def init_db(eng=None) -> None:
    eng = eng or engine
    Base.metadata.create_all(eng)
    _add_missing_columns(eng)
    with Session(eng) as s:
        for p in DEFAULT_PROFILES:
            if not s.scalar(select(SignalProfile).where(SignalProfile.family == p["family"],
                                                        SignalProfile.name.is_(None))):
                s.add(SignalProfile(tp_pct=settings.default_tp_pct, track_days=settings.track_days, **p))
        for c in DEFAULT_CHANNELS:
            if not s.scalar(select(Channel).where(Channel.slug == c["slug"])):
                s.add(Channel(**c))
        s.commit()
