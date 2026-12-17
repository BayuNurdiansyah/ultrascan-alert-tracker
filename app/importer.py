"""Import CSV dari web lama (tombol Download Data CSV).

Pemakaian:  python -m app.importer path/ke/file.csv
"""
from __future__ import annotations

import csv
import sys
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Channel
from app.parser import WIB, ParsedEntry, ParsedSignal, _clean_signal_name, family_of
from app.service import ingest

CHANNEL_MAP = {"Bot 1": "bot-1", "Bot 2": "bot-2", "Bot 3": "bot-1"}


@dataclass
class ImportReport:
    imported: int = 0
    duplicate: int = 0
    skipped: list[str] = field(default_factory=list)


def _gain(value: str) -> float:
    try:
        return float(value.replace("%", "").replace(",", ""))
    except ValueError:
        return 0.0


def import_csv(s: Session, path: str) -> ImportReport:
    rep = ImportReport()
    channels = {c.slug: c for c in s.scalars(select(Channel))}
    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            no = row.get("No", "?")
            try:
                d, m, y = row["Tanggal Sinyal"].split("/")
                hh, mm = row["Jam (WIB)"].split(":")
                alert_time = datetime(int(y), int(m), int(d), int(hh), int(mm), tzinfo=WIB)
                entry = int(float(row["Harga Entry (Rp)"].replace(",", "")))
            except (KeyError, ValueError):
                rep.skipped.append(f"No {no}: format tanggal/harga tidak terbaca")
                continue

            # Data tes / rusak, mis. ADRO harga 3 dengan gain 86.900%
            if entry < 10 or _gain(row.get("Max Gain (H1-H30) (%)", "0")) > 1000:
                rep.skipped.append(f"No {no}: {row['Kode Saham']} harga {entry} tidak wajar")
                continue

            slug = CHANNEL_MAP.get(row["Channel"])
            if slug not in channels:
                rep.skipped.append(f"No {no}: channel {row['Channel']} tidak dikenal")
                continue

            name = _clean_signal_name(row["Nama Sinyal"])
            url = row.get("Catatan", "").removeprefix("URL: ").strip()
            parsed = ParsedSignal(
                source_format="migrasi", signal_name=name, signal_family=family_of(name),
                stock=row["Kode Saham"].strip().upper(), entries=[ParsedEntry(1, entry)],
                alert_time=alert_time, url=url if url.startswith("http") else None,
            )
            created = ingest(s, channels[slug], parsed, source="migrasi")
            if created:
                rep.imported += 1
            else:
                rep.duplicate += 1
    s.commit()
    return rep


if __name__ == "__main__":
    from app.db import SessionLocal, init_db

    import os

    if len(sys.argv) < 2 or not os.path.isfile(sys.argv[1]):
        sys.exit("Isi path file CSV-nya, contoh: python -m app.importer data/sinyal-semua-channel.csv")
    init_db()
    with SessionLocal() as session:
        r = import_csv(session, sys.argv[1])
    print(f"Masuk: {r.imported}, duplikat dilewati: {r.duplicate}, data dilewati: {len(r.skipped)}")
    for line in r.skipped:
        print(" -", line)
