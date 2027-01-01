# Eruha Auto Mastering

Aplikasi desktop Windows untuk **automated reference-based audio mastering** (48 kHz / 24-bit WAV, ceiling -0.3 dB) yang dikembangkan oleh **Eruharecords**.

## Fitur Utama

- **Reference Mastering Otomatis** — Menganalisis dan mencocokkan karakter lagu target dengan lagu referensi menggunakan `matchering` (EQ matching, loudness, dan stereo imaging).
- **Preset Profil (EQ, Stereo Width & Loudness)** — Mengekstrak kurva spektrum EQ (Mid/Side), rasio stereo width, dan loudness dari lagu referensi menjadi file preset `.json` di `Documents\Eruha Auto Mastering\Presets`. File lagu referensi tidak lagi diperlukan saat menggunakan preset. Preset bisa disimpan, dimuat, dan dihapus dari aplikasi.
- **Target LUFS Fleksibel** — Normalisasi loudness otomatis menggunakan `pyloudnorm` (opsional, atau otomatis mengikuti referensi/preset) dari -30 sampai -5 LUFS.
- **True Peak Limiter** — Limiter look-ahead menjaga puncak di **-0.3 dBTP** sambil mengejar target LUFS.
- **Output 48 kHz / 24-bit WAV** — Disimpan otomatis ke `Documents\Eruha Auto Mastering\Result` dengan opsi kustomisasi lokasi serta nama file.
- **Auto-Rename Anti-Timpa** — Menambahkan penomoran otomatis (misalnya `lagu_mastered (1).wav`) jika nama file sudah ada.
- **Akses Cepat Hasil** — Tombol **Buka File** dan **Buka Folder** langsung tersedia setelah proses mastering selesai.
- **UI Modern & Resizable** — Antarmuka gelap berbasis `customtkinter` yang otomatis terbuka di tengah layar desktop, dapat diubah ukurannya, serta dilengkapi dialog simpan preset yang berada di tengah layar.

## Kebutuhan Sistem

- **Pengguna Akhir (via Installer):** Windows 10/11 (64-bit). Sertakan `ffmpeg.exe` di folder instalasi jika ingin memproses file `.aac` atau `.m4a`.
- **Developer (Build dari Source):** Python 3.x dan Inno Setup 6 (opsional, untuk membuat file installer).

## Instalasi Dependensi (Developer)

```bash
pip install -r requirements.txt
```
