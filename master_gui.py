import json
import math
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
from tkinter import filedialog, messagebox

import customtkinter as ctk
import matchering as mg
import numpy as np
import pyloudnorm as pyln
import soundfile as sf
from scipy.ndimage import minimum_filter1d
from scipy.signal import resample_poly

from preview_window import PreviewWindow
from app_version import APP_VERSION

# --- KONFIGURASI ---
OUTPUT_SAMPLE_RATE = 48000
TARGET_CEILING_DB = -0.3  # true peak (dBTP); -1.0 lebih aman untuk streaming
FFT_SIZE = 4096
MAX_EQ_DB = 9.0
LUFS_MIN, LUFS_MAX = -30.0, -5.0
CEILING_MIN, CEILING_MAX = -6.0, 0.0

# Limiter
LOOKAHEAD_MS = 3.0
RELEASE_MS = 80.0
CONTROL_BLOCK = 16  # resolusi kurva gain limiter (sample)
LUFS_TOLERANCE = 0.1
MAX_EXTRA_PUSH_DB = 6.0  # batas dorongan tambahan demi mengejar target LUFS

PROFILE_VERSION = 2
NO_PRESET = "-- Tidak pakai preset --"
AUTO_ANALYZE = "-- Auto Analyze (Tanpa Referensi) --"
AUDIO_FILETYPES = [
    ("Audio Files", "*.wav *.flac *.mp3 *.aac *.ogg *.m4a"),
    ("All Files", "*.*"),
]

BASE_APP_DIR = os.path.join(
    os.path.expanduser("~"), "Documents", "Eruha Auto Mastering"
)
DEFAULT_OUTPUT_DIR = os.path.join(BASE_APP_DIR, "Result")
PRESETS_DIR = os.path.join(BASE_APP_DIR, "Presets")


class ProcessingCancelled(Exception):
  """Dipakai untuk menghentikan proses audio dengan aman."""


def check_cancel(cancel_event):
  if cancel_event is not None and cancel_event.is_set():
    raise ProcessingCancelled("Proses dibatalkan pengguna.")


# =====================================================================
# UTILITAS FILE
# =====================================================================
def get_unique_filepath(filepath):
  """Menambahkan penomoran di belakang nama file jika sudah ada yang sama."""
  if not os.path.exists(filepath):
    return filepath
  base, ext = os.path.splitext(filepath)
  counter = 1
  while True:
    new_path = f"{base} ({counter}){ext}"
    if not os.path.exists(new_path):
      return new_path
    counter += 1


def same_file(a, b):
  """True jika dua path menunjuk file yang sama."""
  try:
    return os.path.samefile(a, b)
  except OSError:
    return False


def sanitize_preset_name(name):
  """Membersihkan nama preset agar sah sebagai nama file Windows."""
  name = "".join("_" if c in '<>:"/\\|?*' or ord(c) < 32 else c for c in name)
  name = name.strip().rstrip(". ")
  reserved = {"CON", "PRN", "AUX", "NUL"}
  reserved |= {f"{p}{i}" for p in ("COM", "LPT") for i in range(1, 10)}
  if name.split(".")[0].upper() in reserved or name in (
      NO_PRESET,
      AUTO_ANALYZE,
  ):
    name = f"_{name}"
  return name


def parse_lufs(text):
  """Mengubah teks menjadi LUFS. Kosong -> None, tidak valid -> ValueError."""
  text = text.strip().replace(",", ".")
  if not text:
    return None
  value = float(text)
  if not math.isfinite(value) or not LUFS_MIN <= value <= LUFS_MAX:
    raise ValueError("LUFS di luar rentang")
  return value


def parse_ceiling(text):
  """Mengubah teks menjadi ceiling dBTP. Kosong -> TARGET_CEILING_DB."""
  text = text.strip().replace(",", ".")
  if not text:
    return TARGET_CEILING_DB
  value = float(text)
  if not math.isfinite(value) or not CEILING_MIN <= value <= CEILING_MAX:
    raise ValueError("Ceiling di luar rentang")
  return value


def open_path(path):
  """Membuka file/folder dengan aplikasi bawaan sistem operasi."""
  if sys.platform == "win32":
    os.startfile(path)
  elif sys.platform == "darwin":
    subprocess.Popen(["open", path])
  else:
    subprocess.Popen(["xdg-open", path])


def write_wav_atomic(output_path, data, sr):
  """Menulis ke file sementara dulu agar tidak ada hasil setengah jadi."""
  fd, tmp_path = tempfile.mkstemp(
      suffix=".tmp", dir=os.path.dirname(os.path.abspath(output_path))
  )
  os.close(fd)
  try:
    sf.write(tmp_path, data, sr, subtype="PCM_24", format="WAV")
    os.replace(tmp_path, output_path)
  finally:
    if os.path.exists(tmp_path):
      os.remove(tmp_path)


# =====================================================================
# MEMUAT AUDIO
# =====================================================================
def find_ffmpeg():
  """Mencari FFmpeg di folder aplikasi lebih dulu, lalu di PATH."""
  app_dir = os.path.dirname(
      sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__)
  )
  return shutil.which("ffmpeg", path=app_dir) or shutil.which("ffmpeg")


def _read_with_ffmpeg(path):
  """Cadangan untuk format yang tidak didukung soundfile (AAC/M4A)."""
  ffmpeg = find_ffmpeg()
  if ffmpeg is None:
    raise RuntimeError(
        f"Format file '{os.path.basename(path)}' tidak bisa dibaca langsung."
        " Taruh ffmpeg.exe di folder aplikasi, atau ubah filenya ke WAV/FLAC/MP3"
        " terlebih dahulu."
    )
  with tempfile.TemporaryDirectory() as tmp_dir:
    wav_path = os.path.join(tmp_dir, "decoded.wav")
    result = subprocess.run(
        [
            ffmpeg,
            "-nostdin",
            "-v",
            "error",
            "-i",
            path,
            "-vn",
            "-c:a",
            "pcm_f32le",
            wav_path,
        ],
        capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode != 0 or not os.path.exists(wav_path):
      raise RuntimeError(
          f"File '{os.path.basename(path)}' rusak atau bukan file audio."
      )
    return sf.read(wav_path, always_2d=True)


def resample_audio(data, orig_sr, target_sr):
  """Resample polyphase dengan filter anti-aliasing."""
  if orig_sr == target_sr:
    return data
  g = math.gcd(int(orig_sr), int(target_sr))
  return resample_poly(data, target_sr // g, orig_sr // g, axis=0)


def check_audio(data, sr, name):
  """Menolak audio yang terlalu pendek, hening, atau berisi data rusak."""
  if len(data) < int(0.5 * sr):
    raise ValueError(f"'{name}' terlalu pendek (minimal 0,5 detik).")
  if not np.all(np.isfinite(data)):
    raise ValueError(f"'{name}' berisi data audio yang rusak.")
  if not math.isfinite(measure_lufs(data, sr)):
    raise ValueError(f"'{name}' hening atau terlalu pelan untuk diproses.")


def load_audio(path):
  """Memuat audio sebagai stereo float64 pada OUTPUT_SAMPLE_RATE."""
  try:
    data, sr = sf.read(path, always_2d=True)
  except RuntimeError:
    data, sr = _read_with_ffmpeg(path)
  if data.shape[1] == 1:
    data = np.repeat(data, 2, axis=1)
  elif data.shape[1] > 2:
    data = data[:, :2]
  data = resample_audio(data, sr, OUTPUT_SAMPLE_RATE)
  check_audio(data, OUTPUT_SAMPLE_RATE, os.path.basename(path))
  return data, OUTPUT_SAMPLE_RATE


# =====================================================================
# ANALISIS & EQ MATCHING
# =====================================================================
def measure_lufs(data, sr):
  return float(pyln.Meter(sr).integrated_loudness(data))


def rms(x):
  return float(np.sqrt(np.mean(x**2)) + 1e-10)


def to_mid_side(data):
  mid = 0.5 * (data[:, 0] + data[:, 1])
  side = 0.5 * (data[:, 0] - data[:, 1])
  return mid, side


def compute_avg_spectrum(mono_signal, n_fft=FFT_SIZE, cancel_event=None):
  """Menghitung rata-rata kurva spektrum frekuensi (magnitude)."""
  hop = n_fft // 2
  window = np.hanning(n_fft)
  n_frames = max((len(mono_signal) - n_fft) // hop + 1, 1)
  acc = np.zeros(n_fft // 2 + 1, dtype=np.float64)
  for i in range(n_frames):
    check_cancel(cancel_event)
    start = i * hop
    acc += np.abs(np.fft.rfft(mono_signal[start : start + n_fft] * window))
  return acc / n_frames + 1e-10


def extract_reference_profile(audio_path, cancel_event=None):
  """Mengekstrak kurva EQ (Mid/Side spectrum), rasio stereo width, dan LUFS."""
  data, sr = load_audio(audio_path)
  check_cancel(cancel_event)
  mid, side = to_mid_side(data)
  return {
      "version": PROFILE_VERSION,
      "sample_rate": sr,
      "fft_size": FFT_SIZE,
    "mid_spectrum": compute_avg_spectrum(mid, cancel_event=cancel_event).tolist(),
    "side_spectrum": compute_avg_spectrum(side, cancel_event=cancel_event).tolist(),
      "width_ratio": rms(side) / rms(mid),
      "ref_lufs": measure_lufs(data, sr),
  }


def validate_profile(profile):
  """Memastikan isi preset lengkap dan cocok dengan versi aplikasi ini."""
  if not isinstance(profile, dict) or "mid_spectrum" not in profile:
    raise ValueError(
        "Preset ini format lama. Simpan ulang dengan lagu referensi agar kurva"
        " EQ ikut tersimpan."
    )
  if (
      profile.get("sample_rate") != OUTPUT_SAMPLE_RATE
      or profile.get("fft_size") != FFT_SIZE
  ):
    raise ValueError("Sample rate / ukuran FFT preset tidak cocok.")
  for key in ("mid_spectrum", "side_spectrum"):
    spec = np.asarray(profile.get(key, []), dtype=np.float64)
    if spec.shape != (FFT_SIZE // 2 + 1,) or not np.all(np.isfinite(spec)):
      raise ValueError(f"Data '{key}' pada preset rusak.")
  for key in ("width_ratio", "ref_lufs"):
    if not math.isfinite(float(profile.get(key, math.nan))):
      raise ValueError(f"Data '{key}' pada preset rusak.")


def smooth_curve(curve, fraction=6):
  """Smoothing 1/6 oktaf: presisi di bass, halus di treble."""
  idx = np.arange(len(curve))
  h = 2 ** (1 / (2 * fraction))
  lo = np.floor(idx / h).astype(int)
  hi = np.minimum(np.ceil(idx * h).astype(int), len(curve) - 1) + 1
  cs = np.concatenate([[0.0], np.cumsum(np.log(curve))])
  return np.exp((cs[hi] - cs[lo]) / (hi - lo))


def compute_eq_ratio(target_spec, ref_spec, n_fft=FFT_SIZE):
  """Kurva gain EQ. Selisih volume dibuang agar murni membandingkan warna."""
  ratio = ref_spec / target_spec
  freqs = np.fft.rfftfreq(n_fft, 1 / OUTPUT_SAMPLE_RATE)
  band = (freqs >= 100) & (freqs <= 10000)
  ratio = ratio / np.exp(np.mean(np.log(ratio[band])))
  limit = 10 ** (MAX_EQ_DB / 20.0)
  return np.clip(smooth_curve(ratio), 1.0 / limit, limit)


def apply_eq_curve(channel_data, ratio, n_fft=FFT_SIZE, cancel_event=None):
  """Menerapkan kurva EQ berbasis STFT overlap-add."""
  hop = n_fft // 2
  window = np.hanning(n_fft)
  padded = np.pad(channel_data, (n_fft, 2 * n_fft))
  output = np.zeros_like(padded, dtype=np.float64)
  win_sum = np.zeros_like(padded, dtype=np.float64)
  win_sq = window**2

  for start in range(0, len(padded) - n_fft + 1, hop):
    check_cancel(cancel_event)
    spec = np.fft.rfft(padded[start : start + n_fft] * window)
    output[start : start + n_fft] += np.fft.irfft(spec * ratio, n=n_fft) * window
    win_sum[start : start + n_fft] += win_sq

  output /= np.where(win_sum < 1e-8, 1.0, win_sum)
  return output[n_fft : n_fft + len(channel_data)]


def apply_profile(data, profile, cancel_event=None):
  """Menerapkan EQ matching (Mid/Side) dan stereo width dari profil."""
  mid, side = to_mid_side(data)
  ref_mid = np.array(profile["mid_spectrum"], dtype=np.float64)
  ref_side = np.array(profile["side_spectrum"], dtype=np.float64)

  has_side = rms(side) > 1e-4 * rms(mid) and profile["width_ratio"] > 1e-4

  mid = apply_eq_curve(
      mid,
      compute_eq_ratio(compute_avg_spectrum(mid, cancel_event=cancel_event), ref_mid),
      cancel_event=cancel_event,
  )
  if has_side:
    side = apply_eq_curve(
        side,
        compute_eq_ratio(compute_avg_spectrum(side, cancel_event=cancel_event), ref_side),
        cancel_event=cancel_event,
    )

  width_gain = np.clip(profile["width_ratio"] / (rms(side) / rms(mid)), 0.5, 2.0)
  side = side * width_gain
  return np.stack([mid + side, mid - side], axis=1)


# =====================================================================
# LIMITER TRUE PEAK & LOUDNESS
# =====================================================================
def true_peak_envelope(data, oversample=4, chunk=1 << 18, overlap=64, cancel_event=None):
  """Peak antar-sample (oversampling 4x) per sample, maksimum dari L/R."""
  n = len(data)
  env = np.empty(n, dtype=np.float64)
  for start in range(0, n, chunk):
    check_cancel(cancel_event)
    end = min(start + chunk, n)
    a, b = max(start - overlap, 0), min(end + overlap, n)
    up = resample_poly(data[a:b], oversample, 1, axis=0)
    up = np.abs(up).max(axis=1).reshape(-1, oversample)
    peak = up.max(axis=1)
    peak[1:] = np.maximum(peak[1:], up[:-1, 1:].max(axis=1))
    env[start:end] = peak[start - a : end - a]
  return np.maximum(env, np.abs(data).max(axis=1))


def limiter_gain(peak_env, ceiling, sr):
  """Kurva gain limiter look-ahead: turun sebelum peak, pulih perlahan."""
  n = len(peak_env)
  n_blocks = -(-n // CONTROL_BLOCK)
  padded = np.zeros(n_blocks * CONTROL_BLOCK)
  padded[:n] = peak_env
  block_peak = padded.reshape(-1, CONTROL_BLOCK).max(axis=1)
  needed = np.minimum(1.0, ceiling / np.maximum(block_peak, 1e-12))
  if needed.min() >= 1.0:
    return np.ones(n)

  look = max(1, int(round(LOOKAHEAD_MS * 1e-3 * sr / CONTROL_BLOCK)))
  held = minimum_filter1d(needed, size=2 * (look + 1) + 1, mode="nearest")

  coef = 1.0 - math.exp(-CONTROL_BLOCK / (RELEASE_MS * 1e-3 * sr))
  released = held.tolist()
  g = 1.0
  for i, h in enumerate(released):
    g += (1.0 - g) * coef
    if h < g:
      g = h
    released[i] = g

  kernel = np.hanning(2 * look + 3)[1:-1]
  kernel /= kernel.sum()
  smooth = np.convolve(np.pad(released, look, mode="edge"), kernel, mode="valid")

  centers = np.arange(n_blocks) * CONTROL_BLOCK + (CONTROL_BLOCK - 1) / 2
  return np.interp(np.arange(n), centers, smooth)


def finalize_loudness(
    data, sr, target_lufs, ceiling_db=TARGET_CEILING_DB, cancel_event=None
):
  """Mengejar target LUFS dengan true peak limiter."""
  ceiling = 10 ** (ceiling_db / 20.0)
  initial_lufs = measure_lufs(data, sr)
  if not math.isfinite(initial_lufs):
    raise ValueError("Audio hening, loudness tidak bisa diukur.")

  check_cancel(cancel_event)
  peak_env = true_peak_envelope(data, cancel_event=cancel_event)
  first_gain_db = gain_db = target_lufs - initial_lufs
  max_gain_db = first_gain_db + MAX_EXTRA_PUSH_DB

  for _ in range(8):
    check_cancel(cancel_event)
    gain = 10 ** (gain_db / 20.0)
    curve = limiter_gain(peak_env * gain, ceiling, sr)
    out = data * (gain * curve)[:, None]
    final_lufs = measure_lufs(out, sr)
    error = target_lufs - final_lufs
    if abs(error) <= LUFS_TOLERANCE or gain_db >= max_gain_db:
      break
    gain_db = min(gain_db + error * 1.3, max_gain_db)

  peak = float(true_peak_envelope(out, cancel_event=cancel_event).max())
  if peak > ceiling:
    out *= ceiling / peak
    peak = ceiling
    final_lufs = measure_lufs(out, sr)

  return out, {
      "initial_lufs": initial_lufs,
      "target_lufs": target_lufs,
      "final_lufs": final_lufs,
      "true_peak_db": 20 * math.log10(peak),
      "max_reduction_db": abs(20 * math.log10(float(curve.min()))),
  }


# =====================================================================
# ALUR MASTERING
# =====================================================================
def master_with_profile(
    target_path, profile, target_lufs, ceiling_db=TARGET_CEILING_DB, cancel_event=None
):
  """Mastering memakai preset profil."""
  data, sr = load_audio(target_path)
  out = apply_profile(data, profile, cancel_event=cancel_event)
  if target_lufs is None:
    target_lufs = float(profile["ref_lufs"])
  out, info = finalize_loudness(
      out, sr, target_lufs, ceiling_db=ceiling_db, cancel_event=cancel_event
  )
  return data, out, sr, info


def master_with_reference(
    target_path, reference_path, target_lufs, ceiling_db=TARGET_CEILING_DB, cancel_event=None
):
  """Mastering memakai Matchering, lalu limiter milik aplikasi ini."""
  check_cancel(cancel_event)
  dry_data, _ = load_audio(target_path)
  with tempfile.TemporaryDirectory() as tmp_dir:
    tmp_path = os.path.join(tmp_dir, "matched.wav")
    mg.process(
        target=target_path,
        reference=reference_path,
        results=[
            mg.Result(
                tmp_path, subtype="FLOAT", use_limiter=False, normalize=False
            )
        ],
        config=mg.Config(internal_sample_rate=OUTPUT_SAMPLE_RATE),
    )
    data, sr = sf.read(tmp_path, always_2d=True)
  check_cancel(cancel_event)
  check_audio(data, sr, os.path.basename(target_path))
  if target_lufs is None:
    target_lufs = measure_lufs(data, sr)
  out, info = finalize_loudness(
      data, sr, target_lufs, ceiling_db=ceiling_db, cancel_event=cancel_event
  )
  return dry_data, out, sr, info


def auto_analyze_and_master(
    target_path, target_lufs=None, ceiling_db=TARGET_CEILING_DB, cancel_event=None
):
  """Menganalisis audio tanpa referensi & menargetkan loudness hingga -6.0 LUFS."""
  data, sr = load_audio(target_path)
  mid, side = to_mid_side(data)
  freqs = np.fft.rfftfreq(FFT_SIZE, 1.0 / sr)

  mid_spec = compute_avg_spectrum(mid, cancel_event=cancel_event)
  rms_val = rms(mid)
  peak_val = float(np.max(np.abs(data))) + 1e-10
  crest_db = 20.0 * math.log10(peak_val / rms_val)

  freqs_safe = np.maximum(freqs, 20.0)
  target_mid = 10.0 ** ((-3.2 * np.log2(freqs_safe / 1000.0)) / 20.0)
  raw_ratio = target_mid / mid_spec
  band = (freqs >= 100) & (freqs <= 10000)
  raw_ratio = raw_ratio / np.exp(np.mean(np.log(raw_ratio[band])))
  max_corr = 10.0 ** (3.5 / 20.0)
  eq_ratio = np.clip(smooth_curve(raw_ratio, fraction=3), 1.0 / max_corr, max_corr)
  mid = apply_eq_curve(mid, eq_ratio, cancel_event=cancel_event)

  has_side = rms(side) > 1e-4 * rms(mid)
  if has_side:
    cur_w = rms(side) / rms(mid)
    desired_w = float(np.clip(cur_w * 1.1, 0.40, 0.52))
    side = side * float(np.clip(desired_w / cur_w, 0.8, 1.35))

  out = np.stack([mid + side, mid - side], axis=1)

  if target_lufs is None:
    if crest_db < 9.5:
      target_lufs = -6.0
    elif crest_db < 11.5:
      target_lufs = -7.5
    elif crest_db < 13.5:
      target_lufs = -8.5
    else:
      target_lufs = -10.0

  out, info = finalize_loudness(
      out, sr, target_lufs, ceiling_db=ceiling_db, cancel_event=cancel_event
  )
  info["auto_crest_db"] = crest_db
  return data, out, sr, info


# =====================================================================
# GUI
# =====================================================================
def center_window(window, width, height):
  """Memposisikan jendela tepat di tengah layar desktop."""
  window.update_idletasks()
  x = int((window.winfo_screenwidth() - width) / 2)
  y = int((window.winfo_screenheight() - height) / 2)
  window.geometry(f"{width}x{height}+{x}+{y}")


def set_entry(entry, text):
  entry.delete(0, "end")
  if text:
    entry.insert(0, text)


def get_path(entry):
  return entry.get().strip().strip('"')


class AutoMasterApp(ctk.CTk):

  def __init__(self):
    super().__init__()
    self.title(f"Eruha Auto Mastering (48kHz / 24-bit) v{APP_VERSION}")
    center_window(self, 464, 680)
    self.resizable(True, True)
    self.minsize(420, 640)

    os.makedirs(DEFAULT_OUTPUT_DIR, exist_ok=True)
    os.makedirs(PRESETS_DIR, exist_ok=True)

    try:
      base_path = getattr(sys, "_MEIPASS", os.path.dirname(__file__))
      icon_file = os.path.join(base_path, "icon.ico")
      if os.path.exists(icon_file):
        self.iconbitmap(icon_file)
    except Exception:
      pass

    self.preset_var = tk.StringVar(value=NO_PRESET)
    self.status_var = tk.StringVar(value="Siap memproses lagu.")
    self.last_output_path = None
    self.loaded_profile = None
    self.auto_lufs_text = None
    self.confirmed_output = None
    self.cancel_event = None
    self.preview_window = None

    self._build_ui()
    self.refresh_presets()

    self._ui_queue = queue.SimpleQueue()
    self._poll_ui_queue()

  # --- KOMUNIKASI THREAD ---
  def _poll_ui_queue(self):
    self.after(50, self._poll_ui_queue)
    while True:
      try:
        func = self._ui_queue.get_nowait()
      except queue.Empty:
        return
      func()

  def post(self, func, *args):
    self._ui_queue.put(lambda: func(*args))

  def log(self, text):
    self.post(self._append_log, text)

  def set_status(self, text):
    self.post(self.status_var.set, text)

  def _append_log(self, text):
    self.log_box.configure(state="normal")
    self.log_box.insert("end", text + "\n")
    self.log_box.see("end")
    self.log_box.configure(state="disabled")

  def _clear_log(self):
    self.log_box.configure(state="normal")
    self.log_box.delete("1.0", "end")
    self.log_box.configure(state="disabled")

  def _set_busy(self, busy, run_text="MEMPROSES..."):
    self.btn_run.configure(
        state="normal",
        text=run_text if busy else "PROSES & PREVIEW",
        command=self.cancel_mastering if busy else self.start_mastering,
    )
    other_state = "disabled" if busy else "normal"
    self.btn_save_preset.configure(state=other_state)
    self.preset_menu.configure(state=other_state)
    self._update_delete_button(busy)
    if busy:
      self.progress.stop()
      self.progress.set(0)
    else:
      self.progress.stop()
      self.progress.set(0)

  def _set_progress(self, value):
    self.progress.set(max(0.0, min(1.0, float(value))))

  def cancel_mastering(self):
    if self.cancel_event is not None:
      self.cancel_event.set()
      self.status_var.set("Membatalkan proses...")
      self.btn_run.configure(state="disabled", text="MEMBATALKAN...")

  def _update_delete_button(self, busy=False):
    active = not busy and isinstance(self.loaded_profile, dict)
    self.btn_delete_preset.configure(state="normal" if active else "disabled")

  # --- TAMPILAN ---
  def _build_file_row(self, parent, label, placeholder, command):
    ctk.CTkLabel(
        parent, text=label, font=ctk.CTkFont(size=12, weight="bold")
    ).pack(anchor="w", padx=12, pady=(4, 2))
    row = ctk.CTkFrame(parent, fg_color="transparent")
    row.pack(fill="x", padx=12, pady=(0, 6))
    entry = ctk.CTkEntry(row, height=28, placeholder_text=placeholder)
    entry.pack(side="left", fill="x", expand=True, padx=(0, 6))
    ctk.CTkButton(
        row, text="Pilih", width=62, height=28, command=command
    ).pack(side="right")
    return entry

  def _build_ui(self):
    # Header
    ctk.CTkLabel(
        self,
        text="ERUHA AUTO MASTERING",
        font=ctk.CTkFont(size=18, weight="bold"),
    ).pack(pady=(12, 0))
    ctk.CTkLabel(
        self,
        text=(
            f"48 kHz / 24-bit WAV  •  Custom Ceiling dBTP  •  v{APP_VERSION}"
        ),
        font=ctk.CTkFont(size=11),
        text_color="#9ca3af",
    ).pack(pady=(0, 8))

    # --- Frame Preset Profil EQ ---
    preset_frame = ctk.CTkFrame(self, corner_radius=10)
    preset_frame.pack(padx=16, fill="x", pady=(0, 8))
    ctk.CTkLabel(
        preset_frame,
        text="Mode / Preset Profil (EQ, Stereo Width & Loudness)",
        font=ctk.CTkFont(size=11, weight="bold"),
    ).pack(anchor="w", padx=12, pady=(7, 3))

    preset_row = ctk.CTkFrame(preset_frame, fg_color="transparent")
    preset_row.pack(fill="x", padx=12, pady=(0, 8))
    self.preset_menu = ctk.CTkOptionMenu(
        preset_row,
        height=28,
        variable=self.preset_var,
        values=[NO_PRESET, AUTO_ANALYZE],
        command=self.load_preset,
    )
    self.preset_menu.pack(side="left", fill="x", expand=True, padx=(0, 6))
    self.btn_save_preset = ctk.CTkButton(
        preset_row,
        text="Simpan",
        width=68,
        height=28,
        font=ctk.CTkFont(size=12),
        command=self.save_preset,
    )
    self.btn_save_preset.pack(side="left", padx=(0, 4))
    self.btn_delete_preset = ctk.CTkButton(
        preset_row,
        text="Hapus",
        width=58,
        height=28,
        state="disabled",
        fg_color="#7f1d1d",
        hover_color="#991b1b",
        font=ctk.CTkFont(size=12),
        command=self.delete_preset,
    )
    self.btn_delete_preset.pack(side="left")

    # --- Frame Input ---
    frame = ctk.CTkFrame(self, corner_radius=10)
    frame.pack(padx=16, fill="x")
    self.target_entry = self._build_file_row(
        frame,
        "Lagu Target",
        "Pilih file .wav / .mp3 / .flac...",
        self.pick_target,
    )
    self.ref_entry = self._build_file_row(
        frame,
        "Lagu Referensi (Opsional jika pakai Preset / Auto)",
        "Pilih file referensi...",
        self.pick_ref,
    )
    self.output_entry = self._build_file_row(
        frame,
        "Lokasi & Nama File Hasil (Opsional)",
        "Default: Documents/Eruha Auto Mastering/Result",
        self.pick_output_file,
    )

    # Target LUFS & Custom Ceiling berdampingan
    opts_row = ctk.CTkFrame(frame, fg_color="transparent")
    opts_row.pack(fill="x", padx=12, pady=(2, 10))

    lufs_col = ctk.CTkFrame(opts_row, fg_color="transparent")
    lufs_col.pack(side="left", fill="x", expand=True, padx=(0, 6))
    ctk.CTkLabel(
        lufs_col,
        text="Target LUFS (Opsional)",
        font=ctk.CTkFont(size=12, weight="bold"),
    ).pack(anchor="w", pady=(0, 2))
    self.lufs_entry = ctk.CTkEntry(
        lufs_col, height=28, placeholder_text="misal: -6.0"
    )
    self.lufs_entry.pack(fill="x")

    ceil_col = ctk.CTkFrame(opts_row, fg_color="transparent")
    ceil_col.pack(side="right", fill="x", expand=True, padx=(6, 0))
    ctk.CTkLabel(
        ceil_col,
        text=f"Ceiling dBTP (Default {TARGET_CEILING_DB})",
        font=ctk.CTkFont(size=12, weight="bold"),
    ).pack(anchor="w", pady=(0, 2))
    self.ceiling_entry = ctk.CTkEntry(
        ceil_col, height=28, placeholder_text=f"{TARGET_CEILING_DB}"
    )
    self.ceiling_entry.pack(fill="x")

    # Progress & Status
    self.progress = ctk.CTkProgressBar(self, mode="determinate", height=6)
    self.progress.pack(padx=16, pady=(10, 4), fill="x")
    self.progress.set(0)
    ctk.CTkLabel(
        self,
        textvariable=self.status_var,
        font=ctk.CTkFont(size=11),
        wraplength=420,
    ).pack(pady=(0, 6))

    # Tombol Start
    self.btn_run = ctk.CTkButton(
        self,
        text="PROSES & PREVIEW",
        height=36,
        font=ctk.CTkFont(size=13, weight="bold"),
        command=self.start_mastering,
    )
    self.btn_run.pack(padx=16, fill="x")

    self.btn_reopen_preview = ctk.CTkButton(
        self,
        text="BUKA PREVIEW TERAKHIR",
        height=30,
        state="disabled",
        fg_color="#374151",
        hover_color="#4b5563",
        command=self.reopen_preview,
    )
    self.btn_reopen_preview.pack(padx=16, pady=(6, 0), fill="x")

    # Log
    self.log_box = ctk.CTkTextbox(self, height=62, font=ctk.CTkFont(size=10))
    self.log_box.pack(padx=16, pady=(8, 12), fill="both", expand=True)
    self.log_box.insert("end", "Log proses akan muncul di sini...\n")
    self.log_box.configure(state="disabled")

  # --- INPUT LUFS & CEILING ---
  def _read_lufs(self):
    try:
      return True, parse_lufs(self.lufs_entry.get())
    except ValueError:
      messagebox.showwarning(
          "Input LUFS Salah",
          f"Masukkan angka antara {LUFS_MIN:g} dan {LUFS_MAX:g}, misalnya -6"
          " atau -14. Jangan lupa tanda minusnya.",
      )
      return False, None

  def _read_ceiling(self):
    try:
      return True, parse_ceiling(self.ceiling_entry.get())
    except ValueError:
      messagebox.showwarning(
          "Input Ceiling Salah",
          f"Masukkan angka antara {CEILING_MIN:g} dan {CEILING_MAX:g} dBTP,"
          " misalnya -0.3 atau -1.0.",
      )
      return False, None

  # --- FUNGSI PRESET PROFIL ---
  def refresh_presets(self):
    os.makedirs(PRESETS_DIR, exist_ok=True)
    files = sorted(
        f[:-5] for f in os.listdir(PRESETS_DIR) if f.lower().endswith(".json")
    )
    self.preset_menu.configure(values=[NO_PRESET, AUTO_ANALYZE] + files)

  def _activate_profile(self, name, profile):
    self.loaded_profile = profile
    self.preset_var.set(name)
    lufs = min(max(profile["ref_lufs"], LUFS_MIN), LUFS_MAX)
    self.auto_lufs_text = f"{lufs:.1f}"
    set_entry(self.lufs_entry, self.auto_lufs_text)
    self._update_delete_button()

  def _deactivate_profile(self):
    self.loaded_profile = None
    self.preset_var.set(NO_PRESET)
    if self.lufs_entry.get().strip() == self.auto_lufs_text:
      set_entry(self.lufs_entry, "")
      self.focus_set()
    self.auto_lufs_text = None
    self._update_delete_button()

  def _ask_preset_name(self):
    result = {"value": None}
    win = ctk.CTkToplevel(self)
    win.title("Simpan Preset")
    center_window(win, 340, 205)
    win.resizable(False, False)
    win.transient(self)
    win.wait_visibility()
    win.grab_set()

    ctk.CTkLabel(
        win,
        text="Masukkan nama preset profil EQ:",
        font=ctk.CTkFont(size=12, weight="bold"),
    ).pack(pady=(18, 8))
    entry = ctk.CTkEntry(win, width=280, placeholder_text="misal: Pop Cerah")
    entry.pack(pady=(0, 14))
    entry.focus_set()

    ctk.CTkLabel(win, text="Deskripsi (opsional):").pack(anchor="w", padx=30)
    description_entry = ctk.CTkEntry(
        win, width=280, placeholder_text="misal: vokal terang dan low-end rapat"
    )
    description_entry.pack(pady=(2, 14))

    def _ok(event=None):
      result["value"] = (entry.get().strip(), description_entry.get().strip())
      win.destroy()

    entry.bind("<Return>", _ok)
    btn_row = ctk.CTkFrame(win, fg_color="transparent")
    btn_row.pack(fill="x", padx=30)
    ctk.CTkButton(btn_row, text="Simpan", command=_ok).pack(
        side="left", fill="x", expand=True, padx=(0, 6)
    )
    ctk.CTkButton(
        btn_row,
        text="Batal",
        fg_color="#374151",
        hover_color="#4b5563",
        command=win.destroy,
    ).pack(side="right", fill="x", expand=True, padx=(6, 0))

    self.wait_window(win)
    return result["value"]

  def save_preset(self):
    ref = get_path(self.ref_entry)
    if not os.path.isfile(ref):
      messagebox.showwarning(
          "Referensi Diperlukan",
          "Pilih file Lagu Referensi terlebih dahulu untuk mengekstrak kurva EQ"
          " & karakteristiknya ke preset.",
      )
      return
    valid, custom_lufs = self._read_lufs()
    if not valid:
      return
    if self.lufs_entry.get().strip() == self.auto_lufs_text:
      custom_lufs = None

    preset_input = self._ask_preset_name()
    if not preset_input:
      return
    name = sanitize_preset_name(preset_input[0])
    description = preset_input[1]
    if not name:
      return
    preset_path = os.path.join(PRESETS_DIR, f"{name}.json")
    if os.path.exists(preset_path) and not messagebox.askyesno(
        "Preset Sudah Ada", f"Preset '{name}' sudah ada. Timpa?"
    ):
      return

    self.set_status("Mengekstrak kurva EQ, stereo width & loudness...")
    self.cancel_event = threading.Event()
    self._set_busy(True, "MENYIMPAN PRESET...")
    threading.Thread(
        target=self._preset_worker,
        args=(ref, name, description, preset_path, custom_lufs),
        daemon=True,
    ).start()

  def _preset_worker(self, ref, name, description, preset_path, custom_lufs):
    try:
      profile = extract_reference_profile(ref, cancel_event=self.cancel_event)
      check_cancel(self.cancel_event)
      if custom_lufs is not None:
        profile["ref_lufs"] = custom_lufs
      profile["name"] = name
      profile["description"] = description
      os.makedirs(PRESETS_DIR, exist_ok=True)
      tmp_path = preset_path + ".tmp"
      with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(profile, f)
      os.replace(tmp_path, preset_path)
    except Exception as e:
      self.post(self._on_failed, "Gagal Menyimpan Preset", str(e))
      return
    self.post(self._on_preset_saved, name, preset_path, profile)

  def _on_preset_saved(self, name, preset_path, profile):
    self.refresh_presets()
    self._activate_profile(name, profile)
    self._set_busy(False)
    self.cancel_event = None
    self.status_var.set(f"Preset '{name}' tersimpan dan sekarang aktif.")
    self._append_log(
        f"[PRESET] Profil '{name}' disimpan & aktif (LUFS:"
        f" {profile['ref_lufs']:.2f}, Width: {profile['width_ratio']:.2f})"
    )
    messagebox.showinfo(
        "Preset Disimpan",
        f"Profil EQ & loudness '{name}' berhasil disimpan di:\n{preset_path}\n\n"
        "(File lagu referensi tidak lagi diperlukan saat memakai preset ini.)",
    )

  def load_preset(self, choice):
    if choice == NO_PRESET:
      self._deactivate_profile()
      self._append_log("[PRESET] Dinonaktifkan (mode referensi file).")
      self.status_var.set("Preset nonaktif. Memakai file referensi.")
      return

    if choice == AUTO_ANALYZE:
      self._deactivate_profile()
      self.loaded_profile = AUTO_ANALYZE
      self.preset_var.set(AUTO_ANALYZE)
      self._update_delete_button()
      self._append_log(
          "[AUTO] Mode Auto Analyze aktif (EQ ±3.5 dB, target otomatis hingga"
          " -6.0 LUFS)."
      )
      self.status_var.set("Auto Analyze aktif. Cukup pilih Lagu Target.")
      return

    try:
      with open(
          os.path.join(PRESETS_DIR, f"{choice}.json"), "r", encoding="utf-8"
      ) as f:
        profile = json.load(f)
      validate_profile(profile)
    except Exception as e:
      self._deactivate_profile()
      self.refresh_presets()
      self.status_var.set("Preset gagal dimuat, tidak ada preset yang aktif.")
      messagebox.showerror("Gagal Memuat Preset", str(e))
      return

    self._activate_profile(choice, profile)
    self._append_log(
        f"[PRESET] Profil '{choice}' dimuat (LUFS: {profile['ref_lufs']:.2f},"
        f" Width: {profile['width_ratio']:.2f})"
    )
    if profile.get("description"):
      self._append_log(f"[PRESET] Deskripsi: {profile['description']}")
    if profile.get("version", 1) < PROFILE_VERSION:
      self._append_log(
          "[PRESET] Dibuat dengan versi lama. Sebaiknya simpan ulang dari lagu"
          " referensinya agar treble lebih akurat."
      )
    self.status_var.set(f"Preset '{choice}' aktif (EQ & loudness siap dipakai).")

  def delete_preset(self):
    name = self.preset_var.get()
    if name in (NO_PRESET, AUTO_ANALYZE):
      return
    if not messagebox.askyesno(
        "Hapus Preset",
        f"Hapus preset '{name}' secara permanen?",
        icon="warning",
        default="no",
    ):
      return
    try:
      os.remove(os.path.join(PRESETS_DIR, f"{name}.json"))
    except FileNotFoundError:
      pass
    except OSError as e:
      messagebox.showerror("Gagal Menghapus Preset", str(e))
      return
    self._deactivate_profile()
    self.refresh_presets()
    self._append_log(f"[PRESET] Preset '{name}' dihapus.")
    self.status_var.set(f"Preset '{name}' dihapus.")

  # --- FUNGSI BUKA HASIL ---
  def _open_result(self, folder):
    path = self.last_output_path
    if not path or not os.path.exists(path):
      messagebox.showwarning(
          "File Tidak Ada", "File hasil sudah dipindahkan atau dihapus."
      )
      return
    try:
      open_path(os.path.dirname(os.path.abspath(path)) if folder else path)
    except OSError as e:
      messagebox.showerror("Gagal Membuka", str(e))

  def open_last_file(self):
    self._open_result(folder=False)

  def open_last_folder(self):
    self._open_result(folder=True)

  # --- PILIH FILE ---
  def pick_target(self):
    path = filedialog.askopenfilename(
        title="Pilih Lagu Target", filetypes=AUDIO_FILETYPES
    )
    if path:
      set_entry(self.target_entry, path)

  def pick_ref(self):
    path = filedialog.askopenfilename(
        title="Pilih Lagu Referensi", filetypes=AUDIO_FILETYPES
    )
    if path:
      set_entry(self.ref_entry, path)
      if self.loaded_profile is not None:
        self.status_var.set(
            f"Mode '{self.preset_var.get()}' masih aktif. Pilih"
            f" '{NO_PRESET}' jika ingin memakai file referensi ini."
        )

  @staticmethod
  def _build_default_filename(target_path, lufs):
    base = os.path.splitext(os.path.basename(target_path))[0] or "output"
    suffix = "mastered" if lufs is None else f"{lufs:.1f}LUFS"
    return f"{base}_{suffix}.wav"

  def pick_output_file(self):
    os.makedirs(DEFAULT_OUTPUT_DIR, exist_ok=True)
    path = filedialog.asksaveasfilename(
        title="Pilih Lokasi & Nama File Hasil",
        initialdir=DEFAULT_OUTPUT_DIR,
        initialfile=self._build_default_filename(
            get_path(self.target_entry), None
        ),
        defaultextension=".wav",
        filetypes=[("WAV Audio", "*.wav")],
    )
    if path:
      set_entry(self.output_entry, path)
      self.confirmed_output = path

  # --- PROSES MASTERING ---
  def start_mastering(self):
    target = get_path(self.target_entry)
    ref = get_path(self.ref_entry)
    custom_out = get_path(self.output_entry)
    profile = self.loaded_profile

    if not os.path.isfile(target):
      messagebox.showwarning("File Kosong", "Pilih file Lagu Target yang valid.")
      return
    if profile is None and not os.path.isfile(ref):
      messagebox.showwarning(
          "Referensi / Mode Kosong",
          "Pilih file Lagu Referensi, Preset Profil, atau Auto Analyze.",
      )
      return
    valid_l, target_lufs = self._read_lufs()
    if not valid_l:
      return
    valid_c, ceiling_db = self._read_ceiling()
    if not valid_c:
      return

    self._clear_log()
    self._append_log(f"Target    : {os.path.basename(target)}")
    self._append_log(f"Ceiling   : {ceiling_db:.1f} dBTP")
    if profile == AUTO_ANALYZE:
      self._append_log("Mode      : Auto Analyze (Tanpa Referensi)")
      self.status_var.set("Menganalisis audio & menyiapkan preview...")
    elif isinstance(profile, dict):
      self._append_log(f"Mode      : Preset Profil ({self.preset_var.get()})")
      if ref:
        self._append_log("Catatan   : file referensi diabaikan, preset aktif.")
      self.status_var.set("Menerapkan profil EQ, stereo width & limiter...")
    else:
      self._append_log(f"Referensi : {os.path.basename(ref)}")
      self.status_var.set("Menganalisis & melakukan reference mastering...")

    overwrite = bool(custom_out) and custom_out == self.confirmed_output
    self.confirmed_output = None

    self._set_busy(True)
    self.cancel_event = threading.Event()
    threading.Thread(
        target=self._run_worker,
        args=(
            target,
            ref,
            custom_out,
            target_lufs,
            ceiling_db,
            profile,
            overwrite,
        ),
        daemon=True,
    ).start()

  def _resolve_output_path(
      self, custom_out, target, ref, requested_lufs, final_lufs, overwrite
  ):
    default_name = self._build_default_filename(
        target, None if requested_lufs is None else final_lufs
    )
    if not custom_out:
      path = os.path.join(DEFAULT_OUTPUT_DIR, default_name)
    elif os.path.isdir(custom_out):
      path = os.path.join(custom_out, default_name)
    elif custom_out.lower().endswith(".wav"):
      path = custom_out
    else:
      path = custom_out + ".wav"
    path = os.path.abspath(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if not overwrite or same_file(path, target) or same_file(path, ref):
      path = get_unique_filepath(path)
    return path

  def _run_worker(
      self, target, ref, custom_out, target_lufs, ceiling_db, profile, overwrite
  ):
    cancel_event = self.cancel_event
    try:
      self.post(self._set_progress, 0.05)
      if profile == AUTO_ANALYZE:
        dry_data, out, sr, info = auto_analyze_and_master(
            target, target_lufs, ceiling_db, cancel_event=cancel_event
        )
        self.post(self._set_progress, 0.80)
      elif isinstance(profile, dict):
        dry_data, out, sr, info = master_with_profile(
            target, profile, target_lufs, ceiling_db, cancel_event=cancel_event
        )
        self.post(self._set_progress, 0.80)
      else:
        dry_data, out, sr, info = master_with_reference(
            target, ref, target_lufs, ceiling_db, cancel_event=cancel_event
        )
        self.post(self._set_progress, 0.80)

      self.log(f"LUFS awal : {info['initial_lufs']:.2f} LUFS")
      self.log(
          f"LUFS akhir: {info['final_lufs']:.2f} LUFS"
          f" (target {info['target_lufs']:.2f})"
      )
      self.log(
          f"True peak : {info['true_peak_db']:.2f} dBTP | Limiter maks:"
          f" -{info['max_reduction_db']:.1f} dB"
      )
      if "auto_crest_db" in info:
        self.log(f"Crest fact: {info['auto_crest_db']:.1f} dB")
      if info["target_lufs"] - info["final_lufs"] > 0.5:
        self.log(
            "[INFO] Target LUFS terlalu keras untuk lagu ini, limiter sudah"
            " mencapai batas aman."
        )

      default_output_path = self._resolve_output_path(
          custom_out, target, ref, target_lufs, info["final_lufs"], overwrite
      )
      check_cancel(cancel_event)
      self.post(self._set_progress, 0.95)
    except ProcessingCancelled:
      self.post(self._on_cancelled)
      return
    except Exception as e:
      self.post(self._on_failed, "Mastering Gagal", str(e))
      return
    self.post(
        self._open_preview,
        dry_data,
        out,
        sr,
        default_output_path,
        info,
        ceiling_db,
        target,
    )

  def _open_preview(
      self, dry_data, out, sr, default_output_path, info, ceiling_db, target_path
  ):
    self._set_busy(False)
    self.cancel_event = None
    self.status_var.set("Preview siap! Sesuaikan slider lalu klik Simpan.")

    def _on_saved(saved_path):
      self.last_output_path = saved_path
      self._append_log(f"Output: {saved_path}")
      self.status_var.set(
          f"Selesai! Disimpan sebagai: {os.path.basename(saved_path)}"
      )

    if self.preview_window is not None and self.preview_window.winfo_exists():
      self.preview_window.destroy()

    self.preview_window = PreviewWindow(
        self,
        dry_audio=dry_data,
        matched_audio=out,
        sr=sr,
        default_save_path=default_output_path,
        initial_lufs=info["target_lufs"],
        initial_ceiling=ceiling_db,
        metadata_source=target_path,
        on_save_callback=_on_saved,
        on_close_callback=self._on_preview_closed,
    )
    self.btn_reopen_preview.configure(state="normal")

  def _on_preview_closed(self):
    self.btn_reopen_preview.configure(state="normal")
    self.status_var.set("Preview ditutup. Hasil masih tersimpan di memori.")

  def reopen_preview(self):
    if self.preview_window is None or not self.preview_window.winfo_exists():
      self.btn_reopen_preview.configure(state="disabled")
      self.status_var.set("Preview terakhir sudah tidak tersedia.")
      return
    self.preview_window.deiconify()
    self.preview_window.lift()
    self.preview_window.focus_force()

  def _on_failed(self, title, message):
    self._set_busy(False)
    self.cancel_event = None
    self.status_var.set("Terjadi error saat memproses.")
    self._append_log(f"[ERROR] {message}")
    messagebox.showerror(title, message)

  def _on_cancelled(self):
    self._set_busy(False)
    self.cancel_event = None
    self.status_var.set("Proses dibatalkan.")
    self._append_log("[INFO] Proses dibatalkan pengguna.")


if __name__ == "__main__":
  ctk.set_appearance_mode("dark")
  ctk.set_default_color_theme("blue")
  AutoMasterApp().mainloop()
