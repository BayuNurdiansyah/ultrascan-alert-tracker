"""Bandingkan hasil sistem baru dengan CSV web lama, baris per baris.

Pemakaian:  python -m app.validate data/sinyal-semua-channel.csv
Setiap perbedaan dikelompokkan beserta penyebabnya. Yang tidak terjelaskan dicetak lengkap.
"""
from __future__ import annotations

import csv
import sys
from collections import Counter, defaultdict
from datetime import datetime

from sqlalchemy import select

from app.db import SessionLocal
from app.models import Signal
from app.parser import WIB, _clean_signal_name


def _f(v: str) -> float:
    try:
        return float(v.replace("%", "").replace(",", ""))
    except ValueError:
        return 0.0


def _i(v: str) -> int:
    try:
        return int(float(v.replace(",", "")))
    except ValueError:
        return 0


def main(path: str) -> None:
    with SessionLocal() as s:
        db = {}
        for x in s.scalars(select(Signal).where(Signal.source == "migrasi")):
            t = x.alert_time.astimezone(WIB) if x.alert_time.tzinfo else x.alert_time.replace(tzinfo=WIB)
            db[(t.strftime("%d/%m/%Y %H:%M"), x.stock, x.signal_name, x.entry_price)] = x

    cats: Counter = Counter()
    detail = defaultdict(list)
    seen = set()
    with open(path, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            key = (f"{r['Tanggal Sinyal']} {r['Jam (WIB)']}", r["Kode Saham"].upper(),
                   _clean_signal_name(r["Nama Sinyal"]), _i(r["Harga Entry (Rp)"]))
            if key in seen:
                cats["duplikat di CSV (dibuang)"] += 1
                continue
            seen.add(key)
            x = db.get(key)
            if x is None:
                cats["tidak diimport (data rusak)"] += 1
                detail["tidak diimport"].append(f"No {r['No']} {key}")
                continue

            old_status = r["Status"]
            old_peak = _i(r["Peak High (Rp)"])
            old_h1 = _i(r["High H1 (Rp)"])
            old_day = _i(r["Max Gain Hari Ke"].replace("H+", ""))
            old_days = _i(r["Hari Terlacak"])
            new_day = (x.max_gain_day + 1) if x.max_gain_day is not None else None
            label = f"No {r['No']:>3} {key[0]} {x.stock:5} {x.signal_name:13} entry {x.entry_price}"

            same_peak = x.peak_high == old_peak
            same_status = x.status == old_status
            same_day = new_day == old_day

            if x.peak_high is None:
                cats["belum ada data harga (jalankan refresh dulu)"] += 1
                continue
            if same_peak and same_status and same_day:
                cats["SAMA PERSIS"] += 1
                continue
            # Naik lagi setelah CSV diambil (data hari ini), status sama atau TRACKING -> WIN
            if (x.peak_high or 0) > old_peak and (new_day or 0) >= old_days and \
                    (same_status or (old_status == "TRACKING" and x.status == "WIN")):
                cats["peak baru setelah CSV diambil"] += 1
                continue
            # High sebelum jam alert ikut dihitung di web lama
            if old_peak > (x.peak_high or 0) and old_day == 1 and (x.h0_high or 0) < old_h1:
                cats["web lama ikut hitung high sebelum jam alert"] += 1
                detail["sebelum jam alert"].append(
                    f"{label} | lama: H1 {old_h1} peak {old_peak} {old_status} | baru: H1 {x.h0_high} peak {x.peak_high} {x.status}")
                continue
            # Client pakai TP 1,5%, web lama 1,6%: high di antara keduanya jadi WIN di sistem baru
            if same_peak and old_status == "TRACKING" and x.status == "WIN" and old_peak < x.entry_price * 1.016:
                cats["TP 1,5% (web lama 1,6%)"] += 1
                detail["tp 1,5% vs 1,6%"].append(f"{label} | peak {x.peak_high}, TP baru {x.tp_price}")
                continue
            # Tracking selesai hari ini (web lama diambil pagi, sebelum hari terakhir dihitung)
            if same_peak and same_day and old_status == "TRACKING" and x.status in ("LOSE", "TRACKING", "WIN"):
                cats["status berubah karena hari terakhir sudah lewat"] += 1
                detail["status hari terakhir"].append(f"{label} | lama {old_status} -> baru {x.status} ({x.days_tracked} hari)")
                continue
            cats["TIDAK TERJELASKAN"] += 1
            detail["TIDAK TERJELASKAN"].append(
                f"{label} | lama: peak {old_peak} H+{old_day} {old_status} ({old_days} hari) "
                f"| baru: peak {x.peak_high} H+{new_day} {x.status} ({x.days_tracked} hari)")

    print("RINGKASAN")
    for k, v in cats.most_common():
        print(f"  {v:4}  {k}")
    for k, rows in detail.items():
        print(f"\n{k.upper()} ({len(rows)})")
        for line in rows[:60]:
            print("  " + line)
        if len(rows) > 60:
            print(f"  ... {len(rows) - 60} baris lagi")


if __name__ == "__main__":
    main(sys.argv[1])
