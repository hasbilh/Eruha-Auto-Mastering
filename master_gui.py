import json
import os
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox
import customtkinter as ctk
import matchering as mg
import numpy as np
import pyloudnorm as pyln
import soundfile as sf

# --- KONFIGURASI ---
OUTPUT_SAMPLE_RATE = 48000
TARGET_CEILING_DB = -0.3
FFT_SIZE = 4096

BASE_APP_DIR = os.path.join(
    os.path.expanduser("~"), "Documents", "Eruha Auto Mastering"
)
DEFAULT_OUTPUT_DIR = os.path.join(BASE_APP_DIR, "Result")
PRESETS_DIR = os.path.join(BASE_APP_DIR, "Presets")

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")


def center_window(window, width, height):
  """Memposisikan jendela tepat di tengah layar desktop."""
  window.update_idletasks()
  screen_w = window.winfo_screenwidth()
  screen_h = window.winfo_screenheight()
  x = int((screen_w - width) / 2)
  y = int((screen_h - height) / 2)
  window.geometry(f"{width}x{height}+{x}+{y}")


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


def resample_audio(data, orig_sr, target_sr):
  """Resample sederhana dengan interpolasi linear jika sample rate berbeda."""
  if orig_sr == target_sr:
    return data
  n_samples = int(round(len(data) * target_sr / orig_sr))
  x_old = np.linspace(0.0, 1.0, len(data))
  x_new = np.linspace(0.0, 1.0, n_samples)
  if data.ndim == 1:
    return np.interp(x_new, x_old, data)
  out = np.zeros((n_samples, data.shape[1]), dtype=np.float64)
  for ch in range(data.shape[1]):
    out[:, ch] = np.interp(x_new, x_old, data[:, ch])
  return out


def compute_avg_spectrum(mono_signal, n_fft=FFT_SIZE):
  """Menghitung rata-rata kurva spektrum frekuensi (magnitude)."""
  hop = n_fft // 2
  window = np.hanning(n_fft)
  if len(mono_signal) < n_fft:
    padded = np.zeros(n_fft, dtype=np.float64)
    padded[: len(mono_signal)] = mono_signal
    return np.abs(np.fft.rfft(padded * window)) + 1e-10

  n_frames = (len(mono_signal) - n_fft) // hop + 1
  acc = np.zeros(n_fft // 2 + 1, dtype=np.float64)
  for i in range(n_frames):
    start = i * hop
    frame = mono_signal[start : start + n_fft] * window
    acc += np.abs(np.fft.rfft(frame))
  return (acc / max(n_frames, 1)) + 1e-10


def extract_reference_profile(audio_path):
  """Mengekstrak kurva EQ (Mid/Side spectrum), rasio stereo width, dan LUFS."""
  data, sr = sf.read(audio_path, always_2d=True)
  if data.shape[1] == 1:
    data = np.repeat(data, 2, axis=1)
  elif data.shape[1] > 2:
    data = data[:, :2]

  data = resample_audio(data, sr, OUTPUT_SAMPLE_RATE)
  sr = OUTPUT_SAMPLE_RATE

  mid = 0.5 * (data[:, 0] + data[:, 1])
  side = 0.5 * (data[:, 0] - data[:, 1])

  mid_spec = compute_avg_spectrum(mid, FFT_SIZE)
  side_spec = compute_avg_spectrum(side, FFT_SIZE)

  mid_rms = float(np.sqrt(np.mean(mid**2)) + 1e-10)
  side_rms = float(np.sqrt(np.mean(side**2)) + 1e-10)
  width_ratio = side_rms / mid_rms

  meter = pyln.Meter(sr)
  ref_lufs = float(meter.integrated_loudness(data))

  return {
      "sample_rate": sr,
      "fft_size": FFT_SIZE,
      "mid_spectrum": mid_spec.tolist(),
      "side_spectrum": side_spec.tolist(),
      "width_ratio": width_ratio,
      "ref_lufs": ref_lufs,
  }


def smooth_curve(curve, kernel_size=15):
  """Menghaluskan kurva rasio EQ agar tidak terdengar tajam/resonant."""
  kernel = np.ones(kernel_size, dtype=np.float64) / kernel_size
  return np.convolve(curve, kernel, mode="same")


def apply_eq_curve(channel_data, target_spec, ref_spec, n_fft=FFT_SIZE):
  """Menerapkan EQ matching berbasis STFT overlap-add."""
  ratio = ref_spec / (target_spec + 1e-10)
  ratio = smooth_curve(ratio, kernel_size=15)
  ratio = np.clip(ratio, 10 ** (-9.0 / 20.0), 10 ** (9.0 / 20.0))

  hop = n_fft // 2
  window = np.hanning(n_fft)
  pad_len = n_fft
  padded = np.pad(channel_data, (pad_len, pad_len), mode="constant")
  output = np.zeros_like(padded, dtype=np.float64)
  win_sum = np.zeros_like(padded, dtype=np.float64)

  for start in range(0, len(padded) - n_fft + 1, hop):
    frame = padded[start : start + n_fft] * window
    spec = np.fft.rfft(frame)
    spec_eq = spec * ratio
    res = np.fft.irfft(spec_eq, n=n_fft) * window
    output[start : start + n_fft] += res
    win_sum[start : start + n_fft] += window**2

  win_sum = np.where(win_sum < 1e-8, 1.0, win_sum)
  output = output / win_sum
  return output[pad_len : pad_len + len(channel_data)]


def apply_profile_mastering(target_path, output_path, profile, target_lufs):
  """Menerapkan profil EQ, stereo width, LUFS, dan ceiling -0.3 dB dari preset."""
  data, sr = sf.read(target_path, always_2d=True)
  if data.shape[1] == 1:
    data = np.repeat(data, 2, axis=1)
  elif data.shape[1] > 2:
    data = data[:, :2]

  data = resample_audio(data, sr, OUTPUT_SAMPLE_RATE)
  sr = OUTPUT_SAMPLE_RATE

  mid = 0.5 * (data[:, 0] + data[:, 1])
  side = 0.5 * (data[:, 0] - data[:, 1])

  # 1. EQ Matching (Mid & Side)
  t_mid_spec = compute_avg_spectrum(mid, FFT_SIZE)
  t_side_spec = compute_avg_spectrum(side, FFT_SIZE)
  r_mid_spec = np.array(profile["mid_spectrum"], dtype=np.float64)
  r_side_spec = np.array(profile["side_spectrum"], dtype=np.float64)

  mid_eq = apply_eq_curve(mid, t_mid_spec, r_mid_spec, FFT_SIZE)
  side_eq = apply_eq_curve(side, t_side_spec, r_side_spec, FFT_SIZE)

  # 2. Penyesuaian Stereo Width
  mid_rms = np.sqrt(np.mean(mid_eq**2)) + 1e-10
  side_rms = np.sqrt(np.mean(side_eq**2)) + 1e-10
  current_width = side_rms / mid_rms
  target_width = float(profile.get("width_ratio", current_width))
  width_gain = np.clip(target_width / (current_width + 1e-10), 0.5, 2.0)
  side_eq = side_eq * width_gain

  # Rekonstruksi L/R
  left = mid_eq + side_eq
  right = mid_eq - side_eq
  out = np.stack([left, right], axis=1)

  # 3. Normalisasi LUFS
  meter = pyln.Meter(sr)
  current_lufs = meter.integrated_loudness(out)
  use_lufs = (
      target_lufs
      if target_lufs is not None
      else float(profile.get("ref_lufs", current_lufs))
  )
  out = pyln.normalize.loudness(out, current_lufs, use_lufs)

  # 4. Ceiling -0.3 dB
  ceiling_linear = 10 ** (TARGET_CEILING_DB / 20.0)
  peak = np.max(np.abs(out))
  if peak > ceiling_linear:
    out = out * (ceiling_linear / peak)

  sf.write(output_path, out, sr, subtype="PCM_24")
  final_lufs = float(meter.integrated_loudness(out))
  return current_lufs, use_lufs, final_lufs


class AutoMasterApp(ctk.CTk):

  def __init__(self):
    super().__init__()
    self.title("Eruha Auto Mastering (48kHz / 24-bit) v0.1")
    center_window(self, 464, 552)
    self.resizable(True, True)
    self.minsize(420, 500)

    os.makedirs(DEFAULT_OUTPUT_DIR, exist_ok=True)
    os.makedirs(PRESETS_DIR, exist_ok=True)

    try:
      base_path = getattr(sys, "_MEIPASS", os.path.dirname(__file__))
      icon_file = os.path.join(base_path, "icon.ico")
      if os.path.exists(icon_file):
        self.iconbitmap(icon_file)
    except Exception:
      pass

    self.target_path = tk.StringVar()
    self.ref_path = tk.StringVar()
    self.output_file = tk.StringVar()
    self.lufs_var = tk.StringVar(value="")
    self.preset_var = tk.StringVar(value="-- Tidak pakai preset --")
    self.status_var = tk.StringVar(value="Siap memproses lagu.")
    self.last_output_path = None
    self.loaded_profile = None

    self._build_ui()
    self.refresh_presets()

  def _build_ui(self):
    # Header
    header = ctk.CTkLabel(
        self,
        text="ERUHA AUTO MASTERING",
        font=ctk.CTkFont(size=18, weight="bold"),
    )
    header.pack(pady=(12, 0))

    sub = ctk.CTkLabel(
        self,
        text="48 kHz / 24-bit WAV  •  Ceiling -0.3 dB  •  v0.1",
        font=ctk.CTkFont(size=11),
        text_color="#9ca3af",
    )
    sub.pack(pady=(0, 8))

    # --- Frame Preset Profil EQ ---
    preset_frame = ctk.CTkFrame(self, corner_radius=10)
    preset_frame.pack(padx=16, fill="x", pady=(0, 8))

    ctk.CTkLabel(
        preset_frame,
        text="Preset Profil (EQ, Stereo Width & Loudness)",
        font=ctk.CTkFont(size=11, weight="bold"),
    ).pack(anchor="w", padx=12, pady=(7, 3))

    preset_row = ctk.CTkFrame(preset_frame, fg_color="transparent")
    preset_row.pack(fill="x", padx=12, pady=(0, 8))

    self.preset_menu = ctk.CTkOptionMenu(
        preset_row,
        height=28,
        variable=self.preset_var,
        values=["-- Tidak pakai preset --"],
        command=self.load_preset,
    )
    self.preset_menu.pack(side="left", fill="x", expand=True, padx=(0, 6))

    ctk.CTkButton(
        preset_row,
        text="Simpan Preset",
        width=98,
        height=28,
        font=ctk.CTkFont(size=12),
        command=self.save_preset,
    ).pack(side="right")

    # --- Frame Input ---
    frame = ctk.CTkFrame(self, corner_radius=10)
    frame.pack(padx=16, fill="x")

    # Lagu Target
    ctk.CTkLabel(
        frame, text="Lagu Target", font=ctk.CTkFont(size=12, weight="bold")
    ).pack(anchor="w", padx=12, pady=(8, 2))
    row1 = ctk.CTkFrame(frame, fg_color="transparent")
    row1.pack(fill="x", padx=12, pady=(0, 6))
    ctk.CTkEntry(
        row1,
        height=28,
        textvariable=self.target_path,
        placeholder_text="Pilih file .wav / .mp3 / .flac...",
    ).pack(side="left", fill="x", expand=True, padx=(0, 6))
    ctk.CTkButton(
        row1, text="Pilih", width=62, height=28, command=self.pick_target
    ).pack(side="right")

    # Lagu Referensi
    ctk.CTkLabel(
        frame,
        text="Lagu Referensi (Opsional jika pakai preset)",
        font=ctk.CTkFont(size=12, weight="bold"),
    ).pack(anchor="w", padx=12, pady=(2, 2))
    row2 = ctk.CTkFrame(frame, fg_color="transparent")
    row2.pack(fill="x", padx=12, pady=(0, 6))
    ctk.CTkEntry(
        row2,
        height=28,
        textvariable=self.ref_path,
        placeholder_text="Pilih file referensi...",
    ).pack(side="left", fill="x", expand=True, padx=(0, 6))
    ctk.CTkButton(
        row2, text="Pilih", width=62, height=28, command=self.pick_ref
    ).pack(side="right")

    # Lokasi & Nama File Output
    ctk.CTkLabel(
        frame,
        text="Lokasi & Nama File Hasil (Opsional)",
        font=ctk.CTkFont(size=12, weight="bold"),
    ).pack(anchor="w", padx=12, pady=(2, 2))
    row_out = ctk.CTkFrame(frame, fg_color="transparent")
    row_out.pack(fill="x", padx=12, pady=(0, 6))
    ctk.CTkEntry(
        row_out,
        height=28,
        textvariable=self.output_file,
        placeholder_text="Default: Documents\\Eruha Auto Mastering\\Result",
    ).pack(side="left", fill="x", expand=True, padx=(0, 6))
    ctk.CTkButton(
        row_out,
        text="Pilih",
        width=62,
        height=28,
        command=self.pick_output_file,
    ).pack(side="right")

    # Target LUFS
    ctk.CTkLabel(
        frame,
        text="Target LUFS (Opsional)",
        font=ctk.CTkFont(size=12, weight="bold"),
    ).pack(anchor="w", padx=12, pady=(2, 2))
    row3 = ctk.CTkFrame(frame, fg_color="transparent")
    row3.pack(fill="x", padx=12, pady=(0, 10))
    ctk.CTkEntry(
        row3,
        height=28,
        textvariable=self.lufs_var,
        width=90,
        placeholder_text="misal: -8.5",
    ).pack(side="left", padx=(0, 8))
    ctk.CTkLabel(
        row3,
        text="Kosongkan utk ikut referensi/preset",
        font=ctk.CTkFont(size=11),
        text_color="#9ca3af",
    ).pack(side="left")

    # Progress & Status
    self.progress = ctk.CTkProgressBar(self, mode="indeterminate", height=6)
    self.progress.pack(padx=16, pady=(10, 4), fill="x")
    self.progress.set(0)

    self.status_label = ctk.CTkLabel(
        self,
        textvariable=self.status_var,
        font=ctk.CTkFont(size=11),
        wraplength=420,
    )
    self.status_label.pack(pady=(0, 6))

    # Tombol Start
    self.btn_run = ctk.CTkButton(
        self,
        text="MULAI MASTERING",
        height=36,
        font=ctk.CTkFont(size=13, weight="bold"),
        command=self.start_mastering,
    )
    self.btn_run.pack(padx=16, fill="x")

    # Tombol Aksi Hasil
    result_row = ctk.CTkFrame(self, fg_color="transparent")
    result_row.pack(padx=16, pady=(8, 0), fill="x")

    self.btn_open_file = ctk.CTkButton(
        result_row,
        text="Buka File",
        height=28,
        state="disabled",
        fg_color="#374151",
        hover_color="#4b5563",
        command=self.open_last_file,
    )
    self.btn_open_file.pack(side="left", fill="x", expand=True, padx=(0, 4))

    self.btn_open_folder = ctk.CTkButton(
        result_row,
        text="Buka Folder",
        height=28,
        state="disabled",
        fg_color="#374151",
        hover_color="#4b5563",
        command=self.open_last_folder,
    )
    self.btn_open_folder.pack(side="right", fill="x", expand=True, padx=(4, 0))

    # Log (ikut memanjang saat jendela di-resize)
    self.log_box = ctk.CTkTextbox(self, height=62, font=ctk.CTkFont(size=10))
    self.log_box.pack(padx=16, pady=(8, 12), fill="both", expand=True)
    self.log_box.insert("end", "Log proses akan muncul di sini...\n")
    self.log_box.configure(state="disabled")

  # --- FUNGSI PRESET PROFIL ---
  def refresh_presets(self):
    os.makedirs(PRESETS_DIR, exist_ok=True)
    files = sorted(
        f[:-5] for f in os.listdir(PRESETS_DIR) if f.lower().endswith(".json")
    )
    values = ["-- Tidak pakai preset --"] + files
    self.preset_menu.configure(values=values)
    if self.preset_var.get() not in values:
      self.preset_var.set("-- Tidak pakai preset --")

  def _ask_preset_name(self):
    result = {"value": None}
    win = ctk.CTkToplevel(self)
    win.title("Simpan Preset")
    center_window(win, 340, 150)
    win.resizable(False, False)
    win.grab_set()

    ctk.CTkLabel(
        win,
        text="Masukkan nama preset profil EQ:",
        font=ctk.CTkFont(size=12, weight="bold"),
    ).pack(pady=(18, 8))

    entry = ctk.CTkEntry(win, width=280, placeholder_text="misal: Pop Cerah")
    entry.pack(pady=(0, 14))
    entry.focus_set()

    def _ok(event=None):
      result["value"] = entry.get().strip()
      win.destroy()

    def _cancel():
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
        command=_cancel,
    ).pack(side="right", fill="x", expand=True, padx=(6, 0))

    self.wait_window(win)
    return result["value"]

  def save_preset(self):
    ref = self.ref_path.get().strip().strip('"')
    if not ref or not os.path.exists(ref):
      messagebox.showwarning(
          "Referensi Diperlukan",
          "Pilih file Lagu Referensi terlebih dahulu untuk mengekstrak kurva EQ"
          " & karakteristiknya ke preset.",
      )
      return

    name = self._ask_preset_name()
    if not name or not name.strip():
      return
    name = name.strip()
    for ch in '<>:"/\\|?*':
      name = name.replace(ch, "_")

    self.set_status("Mengekstrak kurva EQ, stereo width & loudness...")
    self.progress.start()

    def _extract_worker():
      try:
        profile = extract_reference_profile(ref)
        lufs_str = self.lufs_var.get().strip().replace(",", ".")
        if lufs_str:
          try:
            profile["ref_lufs"] = float(lufs_str)
          except ValueError:
            pass

        os.makedirs(PRESETS_DIR, exist_ok=True)
        preset_path = os.path.join(PRESETS_DIR, f"{name}.json")
        with open(preset_path, "w", encoding="utf-8") as f:
          json.dump(profile, f)

        self.loaded_profile = profile
        self.after(0, self.refresh_presets)
        self.after(0, lambda: self.preset_var.set(name))
        self.log(
            f"[PRESET] Profil '{name}' disimpan (LUFS:"
            f" {profile['ref_lufs']:.2f}, Width: {profile['width_ratio']:.2f})"
        )
        self.set_status(f"Preset '{name}' berhasil disimpan.")
        self.after(
            0,
            lambda: messagebox.showinfo(
                "Preset Disimpan",
                f"Profil EQ & loudness '{name}' berhasil disimpan"
                f" di:\n{preset_path}\n\n(File lagu referensi tidak lagi"
                " diperlukan saat memakai preset ini.)",
            ),
        )
      except Exception as e:
        self.set_status("Gagal menyimpan preset.")
        self.after(
            0, lambda: messagebox.showerror("Gagal Menyimpan Preset", str(e))
        )
      finally:
        self.after(0, self.progress.stop)
        self.after(0, lambda: self.progress.set(0))

    threading.Thread(target=_extract_worker, daemon=True).start()

  def load_preset(self, choice):
    if choice == "-- Tidak pakai preset --":
      self.loaded_profile = None
      self.log("[PRESET] Dinonaktifkan (mode referensi file).")
      return

    preset_path = os.path.join(PRESETS_DIR, f"{choice}.json")
    if not os.path.exists(preset_path):
      return
    try:
      with open(preset_path, "r", encoding="utf-8") as f:
        data = json.load(f)
      if "mid_spectrum" not in data:
        messagebox.showwarning(
            "Preset Lama",
            "Preset ini format lama. Simpan ulang dengan lagu referensi agar"
            " kurva EQ ikut tersimpan.",
        )
        self.loaded_profile = None
        return

      self.loaded_profile = data
      self.lufs_var.set(f"{data.get('ref_lufs', -14.0):.1f}")
      self.log(
          f"[PRESET] Profil '{choice}' dimuat (LUFS:"
          f" {data.get('ref_lufs', 0):.2f}, Width:"
          f" {data.get('width_ratio', 0):.2f})"
      )
      self.set_status(f"Preset '{choice}' aktif (EQ & loudness siap dipakai).")
    except Exception as e:
      messagebox.showerror("Gagal Memuat Preset", str(e))

  # --- FUNGSI BUKA HASIL ---
  def open_last_file(self):
    if self.last_output_path and os.path.exists(self.last_output_path):
      os.startfile(self.last_output_path)

  def open_last_folder(self):
    if self.last_output_path and os.path.exists(self.last_output_path):
      folder = os.path.dirname(os.path.abspath(self.last_output_path))
      os.startfile(folder)

  def _show_done_dialog(self, output_path):
    win = ctk.CTkToplevel(self)
    win.title("Mastering Selesai")
    center_window(win, 420, 180)
    win.resizable(False, False)
    win.grab_set()

    ctk.CTkLabel(
        win,
        text="Mastering Berhasil!",
        font=ctk.CTkFont(size=16, weight="bold"),
    ).pack(pady=(20, 6))

    ctk.CTkLabel(
        win,
        text=os.path.basename(output_path),
        font=ctk.CTkFont(size=12),
        text_color="#9ca3af",
        wraplength=380,
    ).pack(pady=(0, 18))

    btn_row = ctk.CTkFrame(win, fg_color="transparent")
    btn_row.pack(fill="x", padx=24)

    ctk.CTkButton(
        btn_row,
        text="Buka",
        command=lambda: [self.open_last_file(), win.destroy()],
    ).pack(side="left", fill="x", expand=True, padx=(0, 6))

    ctk.CTkButton(
        btn_row,
        text="Buka Folder",
        fg_color="#374151",
        hover_color="#4b5563",
        command=lambda: [self.open_last_folder(), win.destroy()],
    ).pack(side="left", fill="x", expand=True, padx=(6, 6))

    ctk.CTkButton(
        btn_row,
        text="Tutup",
        width=70,
        fg_color="transparent",
        border_width=1,
        command=win.destroy,
    ).pack(side="right", padx=(6, 0))

  # --- UTILITAS ---
  def _build_default_filename(self, target_path, lufs_str):
    base_name = (
        os.path.splitext(os.path.basename(target_path))[0]
        if target_path
        else "output"
    )
    lufs_clean = lufs_str.strip().replace(",", ".")
    if lufs_clean:
      try:
        lufs_val = float(lufs_clean)
        return f"{base_name}_{lufs_val}LUFS.wav"
      except ValueError:
        pass
    return f"{base_name}_mastered.wav"

  def log(self, text):
    def _append():
      self.log_box.configure(state="normal")
      self.log_box.insert("end", text + "\n")
      self.log_box.see("end")
      self.log_box.configure(state="disabled")

    self.after(0, _append)

  def set_status(self, text):
    self.after(0, lambda: self.status_var.set(text))

  def pick_target(self):
    path = filedialog.askopenfilename(
        title="Pilih Lagu Target",
        filetypes=[
            ("Audio Files", "*.wav *.flac *.mp3 *.aac *.ogg *.m4a"),
            ("All Files", "*.*"),
        ],
    )
    if path:
      self.target_path.set(path)

  def pick_ref(self):
    path = filedialog.askopenfilename(
        title="Pilih Lagu Referensi",
        filetypes=[
            ("Audio Files", "*.wav *.flac *.mp3 *.aac *.ogg *.m4a"),
            ("All Files", "*.*"),
        ],
    )
    if path:
      self.ref_path.set(path)

  def pick_output_file(self):
    os.makedirs(DEFAULT_OUTPUT_DIR, exist_ok=True)
    default_name = self._build_default_filename(
        self.target_path.get().strip().strip('"'), self.lufs_var.get()
    )
    path = filedialog.asksaveasfilename(
        title="Pilih Lokasi & Nama File Hasil",
        initialdir=DEFAULT_OUTPUT_DIR,
        initialfile=default_name,
        defaultextension=".wav",
        filetypes=[("WAV Audio", "*.wav")],
    )
    if path:
      self.output_file.set(path)

  def start_mastering(self):
    target = self.target_path.get().strip().strip('"')
    ref = self.ref_path.get().strip().strip('"')
    custom_out_file = self.output_file.get().strip().strip('"')
    use_preset = self.loaded_profile is not None

    if not target or not os.path.exists(target):
      messagebox.showwarning(
          "File Kosong", "Pilih file Lagu Target yang valid."
      )
      return
    if not use_preset and (not ref or not os.path.exists(ref)):
      messagebox.showwarning(
          "Referensi / Preset Kosong",
          "Pilih file Lagu Referensi atau aktifkan salah satu Preset Profil.",
      )
      return

    lufs_str = self.lufs_var.get().strip().replace(",", ".")
    target_lufs = None
    if lufs_str:
      try:
        target_lufs = float(lufs_str)
      except ValueError:
        messagebox.showwarning(
            "Input LUFS Salah", "Masukkan angka yang valid, misalnya -8 atau -14."
        )
        return

    self.btn_run.configure(state="disabled", text="MEMPROSES...")
    self.btn_open_file.configure(state="disabled")
    self.btn_open_folder.configure(state="disabled")
    self.progress.start()
    self.log_box.configure(state="normal")
    self.log_box.delete("1.0", "end")
    self.log_box.configure(state="disabled")

    threading.Thread(
        target=self._run_worker,
        args=(target, ref, custom_out_file, target_lufs, self.loaded_profile),
        daemon=True,
    ).start()

  def _run_worker(
      self, target_path, reference_path, custom_out_file, target_lufs, profile
  ):
    try:
      if custom_out_file:
        if os.path.isdir(custom_out_file):
          default_name = self._build_default_filename(
              target_path, "" if target_lufs is None else str(target_lufs)
          )
          raw_output_path = os.path.join(custom_out_file, default_name)
        else:
          raw_output_path = (
              custom_out_file
              if custom_out_file.lower().endswith(".wav")
              else custom_out_file + ".wav"
          )
        out_dir = os.path.dirname(os.path.abspath(raw_output_path))
      else:
        out_dir = DEFAULT_OUTPUT_DIR
        default_name = self._build_default_filename(
            target_path, "" if target_lufs is None else str(target_lufs)
        )
        raw_output_path = os.path.join(out_dir, default_name)

      os.makedirs(out_dir, exist_ok=True)
      output_path = get_unique_filepath(raw_output_path)

      self.log(f"Target    : {os.path.basename(target_path)}")

      if profile is not None:
        self.set_status("Menerapkan profil EQ, stereo width & LUFS dari preset...")
        self.log(f"Mode      : Preset Profil ({self.preset_var.get()})")
        init_lufs, used_lufs, final_lufs = apply_profile_mastering(
            target_path, output_path, profile, target_lufs
        )
        self.log(f"LUFS awal : {init_lufs:.2f} LUFS")
        self.log(f"Target    : {used_lufs:.2f} LUFS | Akhir: {final_lufs:.2f} LUFS")
      else:
        self.set_status("Menganalisis & melakukan reference mastering...")
        self.log(f"Referensi : {os.path.basename(reference_path)}")
        config = mg.Config(internal_sample_rate=OUTPUT_SAMPLE_RATE)
        mg.process(
            target=target_path,
            reference=reference_path,
            results=[mg.pcm24(output_path)],
            config=config,
        )

        self.set_status("Menyesuaikan LUFS & ceiling -0.3 dB...")
        data, sr = sf.read(output_path)
        meter = pyln.Meter(sr)
        current_lufs = meter.integrated_loudness(data)
        self.log(f"LUFS awal : {current_lufs:.2f} LUFS")

        if target_lufs is not None:
          data = pyln.normalize.loudness(data, current_lufs, target_lufs)
          self.log(f"Normalisasi ke : {target_lufs:.2f} LUFS")

        ceiling_linear = 10 ** (TARGET_CEILING_DB / 20.0)
        peak = np.max(np.abs(data))

        if peak > ceiling_linear:
          data = data * (ceiling_linear / peak)
          final_lufs = meter.integrated_loudness(data)
          self.log(
              f"Peak dijaga di {TARGET_CEILING_DB} dB (LUFS akhir: {final_lufs:.2f})"
          )
        else:
          self.log(f"Peak aman: {20 * np.log10(peak):.2f} dB")

        sf.write(output_path, data, sr, subtype="PCM_24")

      self.last_output_path = output_path
      self.set_status(
          f"Selesai! Disimpan sebagai: {os.path.basename(output_path)}"
      )
      self.log(f"Output: {output_path}")
      self.after(0, lambda: self.btn_open_file.configure(state="normal"))
      self.after(0, lambda: self.btn_open_folder.configure(state="normal"))
      self.after(0, lambda: self._show_done_dialog(output_path))

    except Exception as e:
      self.set_status("Terjadi error saat memproses.")
      self.log(f"[ERROR] {e}")
      self.after(0, lambda: messagebox.showerror("Error", str(e)))
    finally:
      self.after(0, self.progress.stop)
      self.after(0, lambda: self.progress.set(0))
      self.after(
          0,
          lambda: self.btn_run.configure(
              state="normal", text="MULAI MASTERING"
          ),
      )


if __name__ == "__main__":
  app = AutoMasterApp()
  app.mainloop()
