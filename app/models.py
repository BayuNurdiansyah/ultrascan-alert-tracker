from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (BigInteger, Boolean, Date, DateTime, Float, ForeignKey, Integer, String, Text,
                        UniqueConstraint)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Channel(Base):
    """Channel Telegram. mode: track (dibaca + dihitung) atau forward (hanya diteruskan)."""
    __tablename__ = "channels"
    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(40), unique=True)          # bot-1, bot-2
    name: Mapped[str] = mapped_column(String(100))                      # Ultrascan Alert
    mode: Mapped[str] = mapped_column(String(10), default="track")
    session_name: Mapped[str] = mapped_column(String(40), default="hp1")  # akun userbot (hp1/hp2)
    source_chat: Mapped[str | None] = mapped_column(String(100))        # DataSaham0Bot / id channel manual
    forward_to: Mapped[str | None] = mapped_column(String(100))         # id channel tujuan
    forward_header: Mapped[str | None] = mapped_column(String(100))     # opsional; nama channel sudah tampil otomatis di Telegram
    forward_style: Mapped[str] = mapped_column(String(10), default="asli")  # asli | samaran (format ulang, tanpa link sumber)
    public_delay_minutes: Mapped[int] = mapped_column(Integer, default=120)
    is_public: Mapped[bool] = mapped_column(Boolean, default=True)
    signals: Mapped[list[Signal]] = relationship(back_populates="channel")


class SignalProfile(Base):
    """Aturan per jenis sinyal (diatur admin). family wajib, name opsional untuk varian (SCALP 3)."""
    __tablename__ = "signal_profiles"
    __table_args__ = (UniqueConstraint("family", "name"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    family: Mapped[str] = mapped_column(String(20))
    name: Mapped[str | None] = mapped_column(String(40))
    tp_pct: Mapped[float] = mapped_column(Float, default=1.5)
    track_days: Mapped[int] = mapped_column(Integer, default=30)
    entry_wait_days: Mapped[int] = mapped_column(Integer, default=5)     # BOW: batas tunggu entry
    timeframe: Mapped[str] = mapped_column(String(10), default="1d")     # 15m, 30m, 2h, 1d
    ma_fast: Mapped[int] = mapped_column(Integer, default=20)
    ma_slow: Mapped[int] = mapped_column(Integer, default=60)
    sl_pct: Mapped[float | None] = mapped_column(Float, default=6.0)     # informasi, tidak mengubah status
    notes: Mapped[str | None] = mapped_column(Text)                      # catatan juknis untuk AI


class Signal(Base):
    """Satu baris = satu entry. BOW 3 level = 3 baris dengan group_key sama."""
    __tablename__ = "signals"
    __table_args__ = (UniqueConstraint("channel_id", "stock", "signal_name", "alert_time", "level"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    channel_id: Mapped[int] = mapped_column(ForeignKey("channels.id"))
    group_key: Mapped[str] = mapped_column(String(80), index=True)
    signal_name: Mapped[str] = mapped_column(String(40), index=True)
    signal_family: Mapped[str] = mapped_column(String(20), index=True)
    stock: Mapped[str] = mapped_column(String(8), index=True)
    level: Mapped[int] = mapped_column(Integer, default=1)
    entry_price: Mapped[int] = mapped_column(Integer)
    tp_price: Mapped[int] = mapped_column(Integer)
    sl_price: Mapped[int | None] = mapped_column(Integer)
    alert_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    url: Mapped[str | None] = mapped_column(String(200))
    source: Mapped[str] = mapped_column(String(20), default="telegram")  # telegram | manual-admin | migrasi
    tg_message_id: Mapped[int | None] = mapped_column(BigInteger)

    # hasil tracking
    status: Mapped[str] = mapped_column(String(20), default="TRACKING", index=True)  # WAITING_ENTRY|TRACKING|WIN|LOSE|EXPIRED
    entry_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    h0_high: Mapped[int | None] = mapped_column(Integer)
    h1_high: Mapped[int | None] = mapped_column(Integer)
    peak_high: Mapped[int | None] = mapped_column(Integer)
    max_gain_pct: Mapped[float | None] = mapped_column(Float)
    max_gain_day: Mapped[int | None] = mapped_column(Integer)   # 0-based, tampil +1
    max_drawdown_pct: Mapped[float | None] = mapped_column(Float)
    tp_hit_day: Mapped[int | None] = mapped_column(Integer)
    days_tracked: Mapped[int] = mapped_column(Integer, default=0)
    last_price: Mapped[int | None] = mapped_column(Integer)
    floating_pct: Mapped[float | None] = mapped_column(Float)
    closed_at: Mapped[date | None] = mapped_column(Date)
    note: Mapped[str | None] = mapped_column(Text)
    ai_analysis: Mapped[str | None] = mapped_column(Text)
    ai_data: Mapped[str | None] = mapped_column(Text)                  # JSON indikator + statistik
    ai_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    bt_features: Mapped[str | None] = mapped_column(Text)
    raw_text: Mapped[str | None] = mapped_column(Text)                 # pesan asli Telegram (hanya admin)              # JSON kondisi harian saat alert (backtest)

    channel: Mapped[Channel] = relationship(back_populates="signals")
    days: Mapped[list[SignalDay]] = relationship(back_populates="signal", cascade="all, delete-orphan",
                                                 order_by="SignalDay.day_index")


class SignalDay(Base):
    """Histori H0-H30 per sinyal."""
    __tablename__ = "signal_days"
    __table_args__ = (UniqueConstraint("signal_id", "day_index"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    signal_id: Mapped[int] = mapped_column(ForeignKey("signals.id", ondelete="CASCADE"))
    day_index: Mapped[int] = mapped_column(Integer)    # 0 = hari alert. Di tampilan ditulis H1 (day_index + 1)
    trade_date: Mapped[date] = mapped_column(Date)
    high: Mapped[int] = mapped_column(Integer)
    low: Mapped[int] = mapped_column(Integer)
    close: Mapped[int] = mapped_column(Integer)
    open: Mapped[int | None] = mapped_column(Integer)
    volume: Mapped[int | None] = mapped_column(BigInteger)
    signal: Mapped[Signal] = relationship(back_populates="days")


class DailyBar(Base):
    """Cache harga harian per emiten supaya tidak bolak-balik ke Yahoo."""
    __tablename__ = "daily_bars"
    __table_args__ = (UniqueConstraint("stock", "trade_date"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    stock: Mapped[str] = mapped_column(String(8), index=True)
    trade_date: Mapped[date] = mapped_column(Date, index=True)
    open: Mapped[int] = mapped_column(Integer)
    high: Mapped[int] = mapped_column(Integer)
    low: Mapped[int] = mapped_column(Integer)
    close: Mapped[int] = mapped_column(Integer)
    volume: Mapped[int] = mapped_column(BigInteger)


class Setting(Base):
    """Pengaturan sederhana key-value (password member bulanan, dll)."""
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    value: Mapped[str] = mapped_column(Text)


class Video(Base):
    """Video khusus member. Video asli di YouTube (unlisted), di sini hanya ID-nya."""
    __tablename__ = "videos"
    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(150))
    youtube_id: Mapped[str] = mapped_column(String(11))
    description: Mapped[str | None] = mapped_column(Text)
    position: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
