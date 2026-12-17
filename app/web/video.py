"""Halaman video member."""
from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")


def youtube_id(text: str) -> str | None:
    """Ambil ID video dari link YouTube apa pun (watch, youtu.be, shorts, embed, live) atau ID mentah."""
    text = (text or "").strip()
    if _ID.match(text):
        return text
    try:
        u = urlparse(text if "://" in text else f"https://{text}")
    except ValueError:
        return None
    host = (u.hostname or "").lower().removeprefix("www.").removeprefix("m.")
    cand = None
    if host == "youtu.be":
        cand = u.path.strip("/").split("/")[0]
    elif host in ("youtube.com", "music.youtube.com", "youtube-nocookie.com"):
        if u.path == "/watch":
            cand = (parse_qs(u.query).get("v") or [""])[0]
        else:
            parts = u.path.strip("/").split("/")
            if len(parts) >= 2 and parts[0] in ("shorts", "embed", "live", "v"):
                cand = parts[1]
    return cand if cand and _ID.match(cand) else None
