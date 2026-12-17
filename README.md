# Ultrascan Alert Tracker

## Jalan lokal

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m pytest -q
```

## Struktur

- `app/parser.py`  : baca pesan Telegram (Formula DSI, BSJP, BOW, Swing, Investasi)
- `app/tracker.py` : hitung H0-H30, WIN/LOSE, entry bertahap BOW, drawdown, floating
- `app/models.py`  : tabel database (channel, profil sinyal, sinyal, histori harian, cache harga)

## Aturan

- WIN: high menyentuh TP (default +1,5%, dibulatkan ke fraksi BEI) kapan saja H0-H30
- LOSE: hanya setelah 30 hari bursa tanpa menyentuh TP
- H0: high setelah jam alert sampai bursa tutup
- BOW: tiap level baru mulai dihitung saat harga menyentuh level itu
