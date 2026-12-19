# Handover Ultrascan Alert Tracker (S0726-007)

Catatan lengkap untuk melanjutkan proyek di sesi baru. Baca ini dulu sebelum mengubah apa pun.
Terakhir diperbarui: 19 Des 2026 (revisi client batch 1).

## 1. Proyek

- Joki Proyek (Discord ConnectAPP), kode **S0726-007**, KA: CameliaSalsabilla. Client: komunitas saham **Ultrascan**.
- Deal: paket Full + add-on = 575.000 (DP 50% masuk 17 Des), tambahan video member +50.000,
  backtest AI +75.000, screener +75.000. **Total 775.000.** Urusan bayar lewat KA, jangan disebut di chat client.
- Deadline sistem: **27 Des 2026**. Tahap 1 (sistem live) sampai 27 Des, Tahap 2 menyusul 3-4 hari.
- Chat ke client pakai "saya". Tanpa em dash. Jangan terkesan dibuat AI.
- Client minta 1-2 **foto proses coding untuk promo** di akhir (pengingat 27 Des 09:00). Di layar jangan ada
  API key, `.env`, password, atau data member.

## 2. Repo dan lingkungan

- GitHub: `BayuNurdiansyah/ultrascan-alert-tracker` (private, branch `main`).
- Laptop Bayu: `~/dev/personal/freelance/ultrascan-alert/project/ultrascan-alert-tracker` (fish shell, `.venv`, Python 3.14).
- Python 3.12+ (diuji di 3.12 dan 3.14). Tes: `python -m pytest -q` (86 lulus per 19 Des).
- Rahasia **tidak pernah** masuk Git: `.env`, `data/` (database SQLite, `data/sessions/*.session` = akses penuh akun
  Telegram, `data/app/ultrascan.apk`), file CSV.

### Struktur kode

| File | Isi |
|---|---|
| `app/parser.py` | Baca pesan DSI (formula, map ID fba ke nama SCALP 1-5 / ARB HUNTER 1-6) dan format manual BSJP/BOW |
| `app/tracker.py` | Tracking H1-H30, fraksi harga IDX, TP dibulatkan ke atas, aturan menit alert |
| `app/service.py` | `ingest` (anti duplikat), `refresh_signal`, pembekuan hari alert setelah 5 hari |
| `app/prices.py` | Data Yahoo (`.JK`): 1 menit untuk 7 hari terakhir, 5 menit sampai 58 hari, harian |
| `app/userbot.py` | Telethon multi akun (hp1, hp2): baca, teruskan (format samaran), simpan |
| `app/scheduler.py` | Jadwal otomatis (lihat bagian 5) |
| `app/ai.py` + `app/indicators.py` | Analisa AI per jenis sinyal, indikator dihitung di kode |
| `app/backtest.py` | Pola rebound per jenis sinyal dan kondisi harian saat alert |
| `app/screener.py` | Screener publik EOD, 5 kategori, kriteria di tabel settings |
| `app/report.py` | Laporan PDF mingguan dan bulanan (reportlab + matplotlib) |
| `app/importer.py`, `app/validate.py` | Migrasi CSV web lama dan validasi hasilnya |
| `app/jobs.py` | `refresh`, `recompute [--penuh]`, `terbaru N`, `hapus ID ...` |
| `app/web/` | FastAPI + Jinja2, CSS sendiri (`static/app.css`), Chart.js dan ikon Lucide lokal |
| `android/` | Aplikasi WebView (Java), dibuild lewat GitHub Actions |
| `deploy/` | systemd (web, userbot, scheduler), `update.sh`, `backup.sh` |

## 3. Aturan bisnis yang sudah disepakati (jangan diubah tanpa client)

- Alert hari itu = **H1**. Total 30 hari termasuk hari alert. Alert jam 16:00 ke atas atau akhir pekan: H1 = hari bursa berikutnya.
- **WIN** = high menyentuh target **+1,5%** (dibulatkan ke atas sesuai fraksi) dalam 30 hari. **LOSE** hanya setelah H30.
  Max drawdown hanya info. Data disimpan permanen.
- **Hanya harga setelah alert yang dihitung.** Candle 1 menit yang memuat jam alert: hanya close-nya.
  Candle 5 menit (data lama): dihitung penuh seperti web lama. Ringkasan hari alert dibekukan setelah 5 hari.
- BOW: Buy 1-3, tiap level mulai saat harganya tersentuh (batas tunggu di profil sinyal).
- Sinyal manual dikirim ulang (saham, jenis, harga sama, hari bursa sama) = duplikat.
- Akses: **admin**, **member** (1 akun bersama, password ganti otomatis tiap bulan), **umum** (jeda 2 jam, tanpa AI,
  video terkunci, screener terbuka).
- Forward DSI: **format samaran** (ditulis ulang, tanpa link/ID formula/format DSI; pesan non-alert tidak diteruskan).
  DSI mengizinkan asal disamarkan. Sarankan client simpan bukti izin. Channel tujuan: channel (bukan grup),
  Sign messages mati, Restrict saving content nyala.
- AI: juknis per jenis sinyal. TF: SCALP 15m, ARB HUNTER 2h, BSJP 30m, Swing/BOW/Investasi 1D.
  MA20/60, MFI 14, MACD 12/26/9, volume, saran SL (MA20 lalu MA60). Bid offer, running trade, bandar tetap manual.
  Produksi: **OpenAI** key client (model bawaan `gpt-5.4-mini`, bisa diganti `AI_MODEL`). Trial: Gemini
  (`AI_MODEL` kosong = otomatis pilih Gemini Flash stabil terbaru).

## 4. Status fitur SOW

| Fitur | Status |
|---|---|
| Forward DSI HP1 ke Ultrascan Alert + tracking | Selesai, dites live |
| DSI HP2 ke SCANTRA (forward saja) | Kode selesai, **belum dites dengan HP2 client** |
| Channel manual BSJP/BOW | Selesai |
| Tracking H1-H30 tiap 15 menit, BOW Buy 1-3 | Selesai |
| Dashboard web (light/dark, responsif, analisa channel A-F, filter, CSV) | Selesai |
| 3 level akses + jeda 2 jam | Selesai |
| Analisa AI per jenis sinyal | Selesai (trial Gemini) |
| Backtest pola (masuk ke analisa AI) | Selesai |
| Laporan PDF mingguan/bulanan + grafik | Selesai |
| Video member (YouTube unlisted) | Selesai |
| Screener publik EOD (5 kategori, kriteria diatur admin) | Selesai |
| Migrasi data lama | Selesai: 663/664 sama persis dengan web lama (HRME beda karena TP 1,5% vs 1,6%; ADRO data rusak; 26 duplikat) |
| APK Android | Selesai, build lewat GitHub Actions |
| Deploy produksi + domain ultrascanid.com | **Belum** (server trial sudah jalan) |

Adaptasi dari web lama (alert.primestockmarket.com): grid H1-H30 dengan harga, histori OHLCV, CSV per sinyal,
tombol perbarui data, pesan asli Telegram (admin). Di luar SOW dan belum dibuat: akun per member, dashboard gabungan.

### Revisi client 19 Des (batch 1, sudah dikerjakan)

1. Logo di header HP diperkecil.
2+7. Di bawah win rate: **Target tercapai per jenis sinyal** (per keluarga ARB HUNTER/SCALP/... lalu per jenis,
   win/total). Ketuk = daftar emiten jenis itu (filter `signal=NAMA` atau `signal=fam:KELUARGA`). Blok performa
   per jenis di bawah dihapus (sudah naik).
3. AI ada di halaman tiap emiten. Di HP ada tombol lompat **Tracking H1-H30 / Analisa AI**. Fitur member yang
   dibuka pengunjung umum (AI, Backtest, Laporan, Video) menampilkan kotak **Khusus membership** + tombol join.
4. Banner **Membership** (Join External Community Stockbit, kode S84618, https://stockbit.com/community/S84618)
   di atas halaman alert dan manual, untuk **pengunjung umum dan admin** (member yang login tidak melihatnya), dibuat menonjol (border merah tebal, kode di badge, tombol Gabung sekarang, glow halus). Bisa diubah admin di Kelola > Info membership (tabel settings, key `membership`).
5. Feed "Alert terbaru" dihapus.
6. Kartu "Kena target di hari alert" punya tombol **Lihat sebaran hari kena target** (H1..H10, H11+, rata-rata, median, persen sampai H3).
8. Backtest: tiap jenis punya link **lihat emiten**. Alert lama yang **masih TRACKING** ikut dianalisa AI dengan
   candle harian terkini (basis "kondisi terkini", fokus keputusan hold/cut); yang sudah WIN/LOSE tidak.
9. Kotak cari selalu tampil: kode emiten, jenis sinyal (dikelompokkan per keluarga + "Semua ARB HUNTER" dll),
   urutkan (terbaru / kenaikan terbesar / floating), rentang tanggal, chip filter aktif + hapus.

### Revisi client 19 Des (batch 2)

- Kartu **Analisa AI** dipindah tepat di bawah ringkasan emiten (di atas grafik pergerakan), full width dan lebih mencolok.
  Desktop: indikator + pola di kiri, teks analisa di kanan. Tombol lompat Tracking/AI di HP dihapus karena tidak perlu lagi.

- Floating sekarang menampilkan "harga terakhir" di bawah persennya, plus catatan "jika masih hold" (detail, tabel, kartu HP).
- Kalau ada filter aktif (jenis, emiten, tanggal, status), daftar emiten tampil tepat di bawah ringkasan
  (bukan di dasar halaman); tanpa filter tetap di bawah analisa.
- Urutan halaman channel: banner membership, judul, kartu Total alert/Tracking aktif/Target tercapai/Rata-rata gain,
  win rate + target per jenis sinyal, (daftar emiten kalau ada filter), analisa, (daftar emiten tanpa filter).
  Ketuk jenis sinyal = daftar emiten (15 teratas) **langsung terbuka di bawah baris itu** seperti accordion,
  halaman berhenti di baris yang diketuk; ketuk lagi untuk menutup. "Lihat semua N emiten" ke tabel lengkap.
- Kartu win rate punya judul sesuai filter ("Win rate ARB HUNTER 1", "Win rate ARB HUNTER", "Semua jenis sinyal") + tombol kembali ke semua.

- Laporan PDF: tambah **Semua waktu** (dari alert pertama sampai hari ini) di bawah bulanan,
  URL `/laporan/<channel>/semua/all.pdf`. Grafik otomatis per minggu kalau rentangnya lebih dari 45 hari bursa.

- Jarak antar kartu dirapikan (18px desktop, 14px HP), kartu win rate tidak melar, halaman tidak bisa geser ke samping.
- APK 1.1 (versionCode 2): isi aplikasi tidak lagi tertutup status bar/navigation bar (Android 15 edge-to-edge).
  Versi APK ikut `android/gradle.properties` kecuali diisi saat Run workflow. Naikkan versionCode setiap rilis.

- Gemini sempat timeout (model gemini-3.8-flash mode berpikir ~50-60 detik). Sekarang: `thinkingLevel: low`
  (otomatis dibuang kalau model menolak), timeout 120 detik, ulang saat timeout.
- Gemini gratis membatasi permintaan per menit (429). Sekarang: jeda 8 detik antar analisa beruntun
  (`BATCH_PAUSE` di app/ai.py), dan saat 429 menunggu sesuai `retryDelay`/`Retry-After` lalu mengulang.
  Sisa yang tetap gagal tersimpan sebagai analisa aturan; jalankan `app.ai ulang` lagi nanti.

- Halaman **/membership**: gambar panduan join External Community dari client (`static/membership-panduan.jpg`,
  bisa diganti admin di Kelola > Info membership, disimpan di `data/app/membership-panduan.jpg`), kode besar + salin,
  3 langkah, tombol ke https://stockbit.com/community/S84618. Banner dan tombol "Join membership" mengarah ke sini.

## 5. Server trial (VPS Bayu, aaPanel Biznet)

- URL: **https://ultrascan-dev.hafter.my.id** (reverse proxy aaPanel ke `127.0.0.1:8100`, cache OFF, SSL Let's Encrypt).
- Folder: `/www/wwwroot/ultrascan`, user Linux `ultrascan`, venv `.venv` (dibuat dengan `uv`, Python 3.12).
- Service: `ultrascan-web`, `ultrascan-userbot`, `ultrascan-scheduler` (`systemctl status ...`, log `journalctl -u ... -f`).
- Jadwal scheduler: refresh tiap 15 menit jam bursa + 16:00/16:15/16:30 + 19:00; analisa AI menit 05/20/35/50;
  screener 17:10 dan 20:10 (Senin-Jumat); backtest 19:30.
- Userbot trial: akun hp1 Bayu. bot-1 source = channel SIM DSI, to = channel TUJUAN TES, format samaran.
  bot-2 source = SIM Manual. SCANTRA source dikosongkan (belum ada hp2).
- Masalah yang pernah muncul: Nginx aaPanel menulis `listen 443 quic` padahal tidak didukung. Hapus baris quic/http3/Alt-Svc
  di `/www/server/panel/vhost/nginx/<domain>.conf`, lalu `nginx -t` dan reload. Jangan nyalakan HTTP/3 di tab SSL.

### Perintah harian (root)

```bash
bash /www/wwwroot/ultrascan/deploy/update.sh            # tarik kode, install, tes, restart
cd /www/wwwroot/ultrascan
sudo -u ultrascan -H .venv/bin/python -m app.ai tes     # cek AI
sudo -u ultrascan -H .venv/bin/python -m app.ai ulang   # ganti analisa versi aturan dengan AI
sudo -u ultrascan -H .venv/bin/python -m app.jobs terbaru 10
sudo -u ultrascan -H .venv/bin/python -m app.jobs hapus ID ...
sudo -u ultrascan -H .venv/bin/python -m app.screener jalan
sudo -u ultrascan -H .venv/bin/python -m app.backtest hitung
bash deploy/backup.sh                                    # cadangan database
```

## 6. Langkah produksi (server client)

1. Client beli domain **ultrascanid.com** (DomaiNesia, sekitar Rp149.850 tahun pertama) dan VPS **atas nama client**.
   Bayu masuk lewat SSH key / undangan, bukan pinjam password client. Jangan minta data kartu atau password Telegram.
2. Ikuti panduan deploy di README (sama dengan trial): user `ultrascan`, deploy key GitHub, `uv` + Python 3.12,
   `.env` (ADMIN_PASSWORD milik client, SECRET_KEY baru, `DEV_ROLE` kosong, `AI_PROVIDER=openai` + key client),
   systemd, aaPanel reverse proxy + SSL.
3. Pindahkan data: impor CSV terbaru dari web lama (`python -m app.importer FILE.csv`, aman diulang karena anti duplikat),
   lalu `python -m app.jobs recompute --penuh`, `python -m app.validate FILE.csv`, `python -m app.backtest hitung`,
   `python -m app.screener jalan`.
4. Login Telegram client: `python -m app.userbot login hp1` dan `login hp2` (OTP saja). `chats hp1/hp2` untuk ID.
   `set bot-1 source=DataSaham0Bot to=ID_CHANNEL_ULTRASCAN format=samaran`,
   `set bot-2 source=ID_CHANNEL_MANUAL`,
   `set scantra source=DataSaham0Bot to=ID_CHANNEL_SCANTRA format=samaran`. Sumber dan tujuan tidak boleh sama.
   Matikan userbot trial dulu kalau memakai akun yang sama.
5. APK rilis: buat keystore sekali (`android/README.md`), simpan di GitHub Secrets `ANDROID_KEYSTORE_B64` dan
   `ANDROID_KEYSTORE_PASSWORD`. Actions > Build APK > Run workflow dengan app_url `https://ultrascanid.com`,
   lalu unggah APK di halaman `/aplikasi`. Keystore hilang = member harus uninstall dulu.
6. Backup: aaPanel Cron harian `bash /www/wwwroot/ultrascan/deploy/backup.sh`.
7. Cek akhir pakai checklist di bagian 8.

## 7. Masih terbuka

- Preview/trial ke client (link trial, akun member, akun admin password khusus trial).
- Tes forward SCANTRA dengan HP2 client.
- Deploy produksi dan domain (langkah 6).
- Keystore rilis APK.
- Foto promo coding (27 Des).

## 8. Checklist uji cepat

1. Kirim alert ke channel sumber: tujuan menerima format samaran, dashboard bertambah, kirim ulang diabaikan.
2. Tanpa login: alert < 2 jam tidak tampil, AI terkunci, video terkunci, screener terbuka.
3. Member: semua alert, AI + pola, backtest, laporan PDF, video.
4. Admin: Kelola (input sinyal, ganti password member, channel, profil sinyal), Analisa ulang, Perbarui data, video, screener, APK.
5. Detail sinyal: grid H1-H30, histori harian, CSV per sinyal.
6. HP: menu bawah (Alert, Manual, Screener, Video, Lainnya), mode terang/gelap, APK (login tersimpan, tarik untuk muat ulang,
   tombol kembali, video layar penuh, unduh PDF).
