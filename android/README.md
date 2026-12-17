# Aplikasi Android Ultrascan

WebView yang membuka dashboard Ultrascan. Login, tema, dan fitur mengikuti web.
Fitur: tarik ke bawah untuk muat ulang, tombol kembali, video layar penuh, unduh laporan PDF,
link luar dibuka di aplikasinya, halaman offline dengan tombol coba lagi.

## Build lewat GitHub Actions
1. GitHub repo, tab Actions, workflow "Build APK", tombol "Run workflow".
2. Isi alamat web (trial: https://ultrascan-dev.hafter.my.id, produksi: https://ultrascanid.com) dan nomor versi.
3. Setelah selesai (sekitar 5 menit), unduh artifact "ultrascan-apk" (zip berisi ultrascan.apk).

## Kunci tanda tangan (wajib sebelum dibagikan ke member)
Tanpa kunci tetap, APK ditandatangani kunci debug yang berubah tiap build, jadi update tidak bisa
dipasang di atas versi lama. Buat sekali, simpan baik-baik (hilang = member harus uninstall dulu):

    keytool -genkeypair -v -keystore ultrascan.jks -alias ultrascan -keyalg RSA -keysize 2048 -validity 10000
    base64 -w0 ultrascan.jks > ultrascan.jks.b64

GitHub repo, Settings, Secrets and variables, Actions, tambah:
- ANDROID_KEYSTORE_B64      : isi file ultrascan.jks.b64
- ANDROID_KEYSTORE_PASSWORD : password keystore
