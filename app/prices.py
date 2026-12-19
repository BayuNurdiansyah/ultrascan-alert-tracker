"""Sumber harga. YahooSource dipakai di produksi, FakeSource untuk test."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

from app.tracker import Bar

WIB = ZoneInfo("Asia/Jakarta")


class PriceSource(Protocol):
    def daily(self, stock: str, start: date, end: date) -> list[Bar]: ...
    def intraday(self, stock: str, day: date) -> list[Bar]: ...


class YahooSource:
    """Data Yahoo Finance (.JK), delay sekitar 15 menit.
    Intraday: candle 1 menit untuk 7 hari terakhir, 5 menit untuk 60 hari terakhir."""

    def __init__(self):
        import yfinance  # noqa: F401  (import di sini supaya test tidak butuh jaringan)

    @staticmethod
    def _bars(df, as_date: bool) -> list[Bar]:
        if df is None or df.empty:
            return []
        if hasattr(df.columns, "levels"):          # kolom multiindex dari yfinance
            df = df.droplevel(1, axis=1)
        out = []
        for ts, row in df.iterrows():
            if row.isna()[["High", "Low", "Close"]].any():
                continue
            t = ts.to_pydatetime()
            t = t.astimezone(WIB) if t.tzinfo else t.replace(tzinfo=WIB)
            vol = row.get("Volume")
            out.append(Bar(t.date() if as_date else t, int(round(row["High"])), int(round(row["Low"])),
                           int(round(row["Close"])),
                           None if row.isna()["Open"] else int(round(row["Open"])),
                           None if vol is None or vol != vol else int(vol)))
        return out

    def daily(self, stock: str, start: date, end: date) -> list[Bar]:
        import yfinance as yf
        df = yf.download(f"{stock}.JK", start=start, end=end + timedelta(days=1), interval="1d",
                         progress=False, auto_adjust=False)
        return self._bars(df, as_date=True)

    def intraday(self, stock: str, day: date) -> list[Bar]:
        import yfinance as yf
        if day.weekday() >= 5:            # Sabtu/Minggu tidak ada perdagangan, jangan minta ke Yahoo
            return []
        age = (datetime.now(WIB).date() - day).days
        interval = "1m" if age < 7 else "5m" if age < 58 else None
        if interval is None:
            return []
        df = yf.download(f"{stock}.JK", start=day, end=day + timedelta(days=1), interval=interval,
                         progress=False, auto_adjust=False, prepost=False)
        return [b for b in self._bars(df, as_date=False) if b.time.date() == day]


class FakeSource:
    def __init__(self, daily: dict[str, list[Bar]] | None = None, intraday: dict[tuple[str, date], list[Bar]] | None = None):
        self._daily = daily or {}
        self._intraday = intraday or {}

    def daily(self, stock, start, end):
        return [b for b in self._daily.get(stock, []) if start <= b.time <= end]

    def intraday(self, stock, day):
        return self._intraday.get((stock, day), [])
