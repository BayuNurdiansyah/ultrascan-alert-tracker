# Ultrascan Alert Tracker

## Jalan lokal (fish)

```fish
python3 -m venv .venv
source .venv/bin/activate.fish        # bash/zsh: source .venv/bin/activate
pip install -r requirements.txt
python -m pytest -q
```

## Coba dengan data asli

```fish
# 1. Import CSV web lama (data dobel dan data rusak otomatis dilewati)
python -m app.importer path/ke/sinyal-semua-channel.csv

# 2. Ambil harga Yahoo dan hitung H0-H30 semua sinyal yang belum selesai
python -m app.jobs refresh
```

Database default: `data/ultrascan.sqlite3`. Untuk PostgreSQL isi `DATABASE_URL` di `.env`.

## Struktur

- `app/parser.py`   : baca pesan Telegram (Formula DSI, BSJP, BOW, Swing, Investasi)
- `app/tracker.py`  : hitung H0-H30, WIN/LOSE, entry bertahap BOW, drawdown, floating
- `app/models.py`   : tabel database
- `app/db.py`       : koneksi + profil default per jenis sinyal (sesuai juknis) + channel default
- `app/prices.py`   : sumber harga Yahoo Finance (.JK)
- `app/service.py`  : simpan sinyal dan hitung ulang hasil tracking
- `app/importer.py` : import CSV web lama
- `app/jobs.py`     : job refresh terjadwal

## Aturan

- WIN: high menyentuh TP (+1,5%, ditampilkan sesuai fraksi BEI) kapan saja H0-H30, tetap dipantau sampai H30
- LOSE: hanya setelah 30 hari bursa tanpa menyentuh TP, tidak diputuskan saat bursa masih buka
- Penomoran sama dengan web lama: hari alert = H1 (high setelah jam alert), total 30 hari bursa termasuk hari alert. Di database disimpan 0-based (day_index 0 = H1)
- BOW: tiap level baru mulai dihitung saat harga menyentuh level itu

## Userbot Telegram

```fish
cp .env.example .env                  # isi TG_API_ID dan TG_API_HASH
python -m app.userbot login hp1       # sekali, masukkan nomor HP dan kode OTP
python -m app.userbot chats hp1       # lihat ID channel
python -m app.userbot set bot-1 source=ID_SUMBER to=ID_TUJUAN
python -m app.userbot set bot-1 format=samaran   # alert ditulis ulang, tanpa link dan format DSI
python -m app.userbot run
```

Sesi login tersimpan di `data/sessions/*.session`. File ini setara akses penuh ke akun Telegram: jangan dibagikan dan jangan di-commit.

## Analisa AI

Tiap sinyal baru dianalisa otomatis oleh scheduler, sekitar 20 menit setelah alert (menunggu candle Yahoo).
Indikator (MA20/MA60, MFI 14, MACD 12/26/9, volume, saran SL MA20 lalu MA60) dihitung di kode sesuai
timeframe juknis: SCALP 15m, ARB HUNTER 2h, BSJP 30m, Swing/BOW/Investasi 1d. AI hanya menulis penjelasannya.
Tanpa API key, analisa tetap dibuat berbasis aturan.

```fish
python -m app.ai tes          # cek koneksi ke OpenAI/Gemini
python -m app.ai jalan        # analisa sinyal yang belum dianalisa
python -m app.ai sinyal 123   # analisa ulang satu sinyal (juga ada tombolnya di halaman sinyal untuk admin)
```

## Backtest pola

Dari semua alert yang sudah selesai (WIN/LOSE, termasuk data migrasi), dihitung persen rebound ke target,
median hari sampai target, persen yang perlu hold 3 hari atau lebih, dan turun terdalam sebelum naik,
dikelompokkan per jenis sinyal dan kondisi harian saat alert (MA20, tren MA20/MA60, MFI, MACD, volume, jam).
Hasilnya tampil di halaman Backtest pola dan dipakai AI saat menganalisa alert baru.

```fish
python -m app.backtest hitung    # sekali setelah migrasi/recompute; selanjutnya otomatis tiap 19:30
python -m app.backtest ringkas
```

## Screener publik

Halaman /screener bisa dibuka tanpa login. Lima kategori: siap breakout, pullback ke MA20, volume di atas
rata-rata, golden cross MA20/MA60, dan oversold mulai naik. Dipindai otomatis Senin-Jumat 17:10 dan 20:10 WIB
dari candle harian Yahoo. Kriteria dan daftar saham diatur admin di halaman itu.

```fish
python -m app.screener jalan
python -m app.screener lihat
```

## Jalankan semua (2 terminal)

```fish
python -m app.userbot run        # terminal 1: baca + teruskan alert, sinyal baru langsung dihitung
python -m app.scheduler          # terminal 2: refresh otomatis tiap 15 menit saat jam bursa
```

Di server keduanya dijalankan sebagai service (systemd) supaya nyala 24 jam.

## Dashboard

Isi `ADMIN_PASSWORD` dan `SECRET_KEY` di `.env`, lalu:

```fish
uvicorn app.web.main:app --reload --port 8000
```

Buka http://localhost:8000.

- Publik (tanpa login): data dengan delay, tanpa analisa AI
- Member: username `member`, password berganti otomatis tiap bulan (lihat di halaman Kelola)
- Admin: username dari `ADMIN_USERNAME`, bisa input/ubah/hapus sinyal, tempel teks alert, atur delay, aturan per jenis sinyal

`DEV_ROLE=admin` di `.env` melewati login, hanya untuk pengembangan.
