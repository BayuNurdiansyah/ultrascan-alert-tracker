from datetime import datetime
from zoneinfo import ZoneInfo

from app.scheduler import build

WIB = ZoneInfo("Asia/Jakarta")


def _next(job_id, after):
    return build().get_job(job_id).trigger.get_next_fire_time(None, after)


def test_jadwal_15_menit_jam_bursa():
    assert _next("intraday", datetime(2026, 12, 17, 9, 1, tzinfo=WIB)) == datetime(2026, 12, 17, 9, 15, tzinfo=WIB)
    assert _next("intraday", datetime(2026, 12, 17, 15, 46, tzinfo=WIB)) == datetime(2026, 12, 18, 9, 0, tzinfo=WIB)


def test_tidak_jalan_akhir_pekan():
    # Jumat 18 Des 2026 sore -> berikutnya Senin 21 Des
    assert _next("intraday", datetime(2026, 12, 18, 16, 0, tzinfo=WIB)).date().isoformat() == "2026-12-21"


def test_refresh_penutupan_dan_malam():
    assert _next("penutupan", datetime(2026, 12, 17, 15, 59, tzinfo=WIB)) == datetime(2026, 12, 17, 16, 0, tzinfo=WIB)
    assert _next("akhir-hari", datetime(2026, 12, 17, 17, 0, tzinfo=WIB)) == datetime(2026, 12, 17, 19, 0, tzinfo=WIB)
