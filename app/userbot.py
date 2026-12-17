"""Userbot Telegram: baca alert, teruskan ke channel tujuan, simpan sinyal ke database.

Perintah:
  python -m app.userbot login hp1            login akun (sekali, minta kode OTP)
  python -m app.userbot chats hp1            daftar chat/channel beserta ID-nya
  python -m app.userbot set bot-1 source=ID to=ID header="Ultrascan Alert"
  python -m app.userbot set bot-1 format=samaran   tulis ulang alert (tanpa link/format DSI)
  python -m app.userbot show                 lihat pengaturan channel
  python -m app.userbot run                  jalankan (semua akun sekaligus)
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal, init_db
from app.models import Channel
from app.parser import WIB, ParsedSignal, parse_message
from app.service import ingest, profile_for
from app.tracker import tp_price

log = logging.getLogger("userbot")


# ---------- logika murni (diuji tanpa Telegram) ----------
@dataclass
class Action:
    forward_text: str | None
    signals: list[ParsedSignal]
    new_ids: list[int] | None = None


BULAN = ["", "Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"]


def _rp(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def format_samaran(signals: list[ParsedSignal], header: str | None,
                   tp_pct_for: Callable[[ParsedSignal], float]) -> str:
    """Tulis ulang alert dari data hasil parser. Teks asli, link, dan karakter tersembunyi tidak ikut."""
    first = signals[0]
    t = first.alert_time.astimezone(WIB)
    lines = [header] if header else []
    lines.append(f"\u26a1 {first.signal_name}")
    for p in signals:
        pct = tp_pct_for(p)
        if len(p.entries) > 1:
            lines.append(f"\n{p.stock}")
            for e in p.entries:
                lines.append(f"Buy {e.level}  {_rp(e.price)}  \u2192 target {_rp(tp_price(e.price, pct))}")
        else:
            e = p.entries[0]
            target = p.tp or tp_price(e.price, pct)
            lines.append(f"\n{p.stock}  {_rp(e.price)}")
            lines.append(f"Target {_rp(target)} (+{(target / e.price - 1) * 100:.1f}%)")
        if p.sl:
            lines.append(f"SL {_rp(p.sl)}")
    lines.append(f"\n{t.day} {BULAN[t.month]} {t:%H:%M} WIB")
    return "\n".join(lines)


def build_action(channel: Channel, text: str, received_at: datetime,
                 tp_pct_for: Callable[[ParsedSignal], float] | None = None) -> Action:
    """Tentukan apa yang dilakukan untuk satu pesan masuk."""
    text = (text or "").strip()
    if not text:
        return Action(None, [])
    samaran = (channel.forward_style or "asli") == "samaran"
    parsed = parse_message(text, received_at) if (channel.mode == "track" or samaran) else []
    fwd = None
    if channel.forward_to:
        if samaran:
            # Pesan yang bukan alert (tidak terbaca parser) tidak diteruskan, supaya format asli tidak bocor
            fwd = format_samaran(parsed, channel.forward_header,
                                 tp_pct_for or (lambda _p: settings.default_tp_pct)) if parsed else None
        else:
            fwd = f"{channel.forward_header}\n{text}" if channel.forward_header else text
    signals = parsed if channel.mode == "track" else []
    return Action(fwd, signals)


def handle_message(channel_id: int, text: str, received_at: datetime, msg_id: int | None) -> Action:
    """Simpan sinyal ke database. Mengembalikan aksi supaya pemanggil bisa meneruskan pesan."""
    with SessionLocal() as s:
        ch = s.get(Channel, channel_id)
        act = build_action(ch, text, received_at,
                           lambda p: profile_for(s, p.signal_family, p.signal_name).tp_pct)
        ids = []
        for p in act.signals:
            created = ingest(s, ch, p, tg_message_id=msg_id)
            for sig in created:
                log.info("Sinyal baru %s %s %s @%s", ch.slug, sig.stock, sig.signal_name, sig.entry_price)
                ids.append(sig.id)
        s.commit()
        act.new_ids = ids
        return act


def refresh_new(ids: list[int]) -> None:
    """Hitung sinyal baru segera (H1 dan status), tidak menunggu jadwal 15 menit."""
    from app.prices import YahooSource
    from app.service import refresh_signal
    from app.models import Signal
    try:
        src = YahooSource()
        with SessionLocal() as s:
            for i in ids:
                refresh_signal(s, s.get(Signal, i), src)
            s.commit()
    except Exception as e:
        log.warning("Refresh sinyal baru ditunda ke jadwal berikutnya: %s", e)


# ---------- Telegram ----------
def _client(session_name: str):
    from telethon import TelegramClient
    if not settings.tg_api_id or not settings.tg_api_hash:
        sys.exit("Isi TG_API_ID dan TG_API_HASH di file .env dulu (dari my.telegram.org)")
    os.makedirs(settings.tg_session_dir, exist_ok=True)
    return TelegramClient(os.path.join(settings.tg_session_dir, session_name), settings.tg_api_id,
                          settings.tg_api_hash)


def _peer(value: str):
    """ID angka (-100xxxx) atau username (DataSaham0Bot)."""
    v = value.strip()
    return int(v) if v.lstrip("-").isdigit() else v


# Pesan yang dikirim userbot sendiri: (chat_id, message_id). Diabaikan kalau muncul lagi sebagai pesan masuk.
_SENT: set[tuple[int, int]] = set()


async def _send_with_retry(client, to, text: str):
    from telethon.errors import FloodWaitError
    for _ in range(3):
        try:
            m = await client.send_message(_peer(to), text, link_preview=False)
            if len(_SENT) > 5000:
                _SENT.clear()
            _SENT.add((m.chat_id, m.id))
            return
        except FloodWaitError as e:
            log.warning("Dibatasi Telegram, tunggu %s detik", e.seconds)
            await asyncio.sleep(e.seconds + 1)
    log.error("Gagal meneruskan pesan ke %s", to)


async def run() -> None:
    from telethon import events

    init_db()
    with SessionLocal() as s:
        channels = [c for c in s.scalars(select(Channel)) if c.source_chat]
    if not channels:
        sys.exit("Belum ada channel dengan source. Atur dulu: python -m app.userbot set ...")

    # Akun yang belum login atau channel yang sumbernya tidak ditemukan dilewati (dicatat di log),
    # supaya channel lain tetap jalan.
    clients, skipped = {}, set()
    for ch in channels:
        if ch.session_name in clients or ch.session_name in skipped:
            continue
        c = _client(ch.session_name)
        await c.connect()
        if await c.is_user_authorized():
            clients[ch.session_name] = c
        else:
            skipped.add(ch.session_name)
            await c.disconnect()
            log.warning("Akun %s belum login, channel yang memakai akun ini dilewati. "
                        "Login: python -m app.userbot login %s", ch.session_name, ch.session_name)

    active = 0
    for ch in channels:
        client = clients.get(ch.session_name)
        if client is None:
            continue
        if ch.forward_to and str(ch.forward_to).strip() == str(ch.source_chat).strip():
            log.error("Channel %s: sumber dan tujuan sama (%s), dilewati. Ganti tujuan dengan: "
                      "python -m app.userbot set %s to=ID_TUJUAN", ch.slug, ch.source_chat, ch.slug)
            continue
        if ch.mode == "forward" and not ch.forward_to:
            log.warning("Channel %s mode forward tanpa tujuan, dilewati", ch.slug)
            continue
        try:
            source = await client.get_input_entity(_peer(ch.source_chat))
        except Exception as e:
            log.error("Sumber %s untuk channel %s tidak ditemukan di akun %s (%s), dilewati",
                      ch.source_chat, ch.slug, ch.session_name, e)
            continue
        active += 1

        def make_handler(channel_id: int, cl, forward_to: str | None):
            async def handler(event):
                if event.out and (event.chat_id, event.id) in _SENT:
                    return       # pesan hasil terusan sendiri, jangan diproses lagi
                received = event.message.date.astimezone(WIB)
                act = await asyncio.to_thread(handle_message, channel_id, event.raw_text, received, event.id)
                if act.forward_text and forward_to:
                    await _send_with_retry(cl, forward_to, act.forward_text)
                if act.new_ids:   # forward dulu, baru hitung harga supaya alert tidak terlambat
                    await asyncio.to_thread(refresh_new, act.new_ids)
            return handler

        client.add_event_handler(make_handler(ch.id, client, ch.forward_to), events.NewMessage(chats=source))
        log.info("Memantau %s (%s) via %s, mode %s, teruskan ke %s", ch.slug, ch.source_chat, ch.session_name,
                 ch.mode, ch.forward_to or "-")
    if not active:
        sys.exit("Tidak ada channel yang bisa dipantau. Cek login akun dan pengaturan: python -m app.userbot show")

    log.info("Userbot berjalan. Tekan Ctrl+C untuk berhenti.")
    await asyncio.gather(*(c.run_until_disconnected() for c in clients.values()))


async def login(session_name: str) -> None:
    c = _client(session_name)
    await c.start()   # minta nomor HP dan kode OTP di terminal
    me = await c.get_me()
    print(f"Login berhasil: {me.first_name} (@{me.username}). Sesi tersimpan di {settings.tg_session_dir}/{session_name}.session")
    await c.disconnect()


async def chats(session_name: str) -> None:
    c = _client(session_name)
    await c.start()
    async for d in c.iter_dialogs(limit=200):
        kind = "channel" if d.is_channel else "grup" if d.is_group else "bot/user"
        print(f"{d.id:>16}  {kind:8}  {d.name}")
    await c.disconnect()


def set_channel(slug: str, pairs: list[str]) -> None:
    init_db()
    fields = {"source": "source_chat", "to": "forward_to", "header": "forward_header", "session": "session_name",
              "mode": "mode", "delay": "public_delay_minutes", "name": "name", "format": "forward_style"}
    with SessionLocal() as s:
        ch = s.scalar(select(Channel).where(Channel.slug == slug))
        if not ch:
            sys.exit(f"Channel {slug} tidak ada. Pilihan: bot-1, bot-2, scantra")
        for p in pairs:
            k, _, v = p.partition("=")
            if k not in fields:
                sys.exit(f"Kunci tidak dikenal: {k}. Pilihan: {', '.join(fields)}")
            if k == "format" and v not in ("asli", "samaran"):
                sys.exit("format harus asli atau samaran")
            other = ch.forward_to if k == "source" else ch.source_chat if k == "to" else None
            if v and other and v.strip() == str(other).strip():
                sys.exit("Sumber dan tujuan tidak boleh sama: pesan akan dikirim balik ke channel sumber.")
            setattr(ch, fields[k], int(v) if k == "delay" else (v or None))
        s.commit()
    show()


def show() -> None:
    init_db()
    with SessionLocal() as s:
        for c in s.scalars(select(Channel)):
            print(f"{c.slug:8} {c.mode:8} akun={c.session_name:4} source={c.source_chat} to={c.forward_to} "
                  f"header={c.forward_header!r} format={c.forward_style} delay={c.public_delay_minutes}m")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("telethon").setLevel(logging.WARNING)
    cmd, *args = sys.argv[1:] or ["help"]
    if cmd == "login" and args:
        asyncio.run(login(args[0]))
    elif cmd == "chats" and args:
        asyncio.run(chats(args[0]))
    elif cmd == "set" and args:
        set_channel(args[0], args[1:])
    elif cmd == "show":
        show()
    elif cmd == "run":
        asyncio.run(run())
    else:
        print(__doc__)
