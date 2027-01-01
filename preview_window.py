import math
import os
import subprocess
import sys
import tkinter as tk
from tkinter import filedialog, messagebox

import customtkinter as ctk
import numpy as np
import pyloudnorm as pyln
import sounddevice as sd
import soundfile as sf
from scipy import signal

try:
  from mutagen import File as MutagenFile
except ImportError:
  MutagenFile = None


def center_window(window, width, height):
  """Menempatkan jendela di tengah desktop aktif."""
  window.update_idletasks()
  screen_width = window.winfo_screenwidth()
  screen_height = window.winfo_screenheight()
  x = max(0, int((screen_width - width) / 2))
  y = max(0, int((screen_height - height) / 2))
  window.geometry(f"{width}x{height}+{x}+{y}")


class KnobControl(ctk.CTkFrame):
  """Kontrol knob melingkar dengan drag vertikal dan input angka."""

  def __init__(self, master, label, variable, vmin, vmax, fmt_fn):
    super().__init__(master, fg_color="transparent")
    self.variable = variable
    self.vmin = float(vmin)
    self.vmax = float(vmax)
    self.fmt_fn = fmt_fn
    self._drag_start_y = None
    self._drag_start_value = None

    ctk.CTkLabel(
        self, text=label, font=ctk.CTkFont(size=11, weight="bold"),
        wraplength=140,
    ).pack(fill="x", pady=(2, 0))

    self.canvas = tk.Canvas(
        self, width=94, height=78, bg="#2b2b2b", highlightthickness=0
    )
    self.canvas.pack(pady=(2, 0))
    self.canvas.bind("<ButtonPress-1>", self._start_drag)
    self.canvas.bind("<B1-Motion>", self._drag)

    self.entry = ctk.CTkEntry(self, width=92, height=25, justify="center")
    self.entry.pack(pady=(0, 3))
    self.entry.bind("<Return>", self._commit_entry)
    self.entry.bind("<FocusOut>", self._commit_entry)
    self.variable.trace_add("write", self._on_variable_changed)
    self._on_variable_changed()

  def _on_variable_changed(self, *_):
    value = float(self.variable.get())
    normalized = (value - self.vmin) / (self.vmax - self.vmin)
    self.canvas.delete("all")
    cx, cy, radius = 47, 39, 27
    self.canvas.create_oval(
        cx - radius, cy - radius, cx + radius, cy + radius,
        fill="#111827", outline="#4b5563", width=2,
    )
    self.canvas.create_arc(
        cx - radius - 5, cy - radius - 5, cx + radius + 5, cy + radius + 5,
        start=225, extent=-270 * normalized, style="arc",
        outline="#60a5fa", width=4,
    )
    angle = math.radians(225 - 270 * normalized)
    x = cx + math.cos(angle) * (radius - 5)
    y = cy - math.sin(angle) * (radius - 5)
    self.canvas.create_line(cx, cy, x, y, fill="#f9fafb", width=3)
    self.entry.delete(0, "end")
    self.entry.insert(0, self.fmt_fn(value))

  def _set_value(self, value):
    self.variable.set(min(self.vmax, max(self.vmin, float(value))))

  def _start_drag(self, event):
    self._drag_start_y = event.y
    self._drag_start_value = float(self.variable.get())

  def _drag(self, event):
    if self._drag_start_y is None:
      return
    value_range = self.vmax - self.vmin
    self._set_value(
        self._drag_start_value + (self._drag_start_y - event.y) * value_range / 120
    )

  def _commit_entry(self, event=None):
    try:
      self._set_value(float(self.entry.get().strip().replace(",", ".")))
    except ValueError:
      self._on_variable_changed()


def design_shelf_sos(sr, f0, gain_db, slope=0.9, kind="low"):
  """Merancang biquad filter Low-Shelf / High-Shelf (SOS format)."""
  if abs(gain_db) < 0.05:
    return None
  A = 10.0 ** (gain_db / 40.0)
  w0 = 2.0 * math.pi * f0 / sr
  cos_w0 = math.cos(w0)
  sin_w0 = math.sin(w0)
  alpha = sin_w0 / 2.0 * math.sqrt((A + 1.0 / A) * (1.0 / slope - 1.0) + 2.0)
  two_sqrt_A_alpha = 2.0 * math.sqrt(A) * alpha

  if kind == "low":
    b0 = A * ((A + 1) - (A - 1) * cos_w0 + two_sqrt_A_alpha)
    b1 = 2 * A * ((A - 1) - (A + 1) * cos_w0)
    b2 = A * ((A + 1) - (A - 1) * cos_w0 - two_sqrt_A_alpha)
    a0 = (A + 1) + (A - 1) * cos_w0 + two_sqrt_A_alpha
    a1 = -2 * ((A - 1) + (A + 1) * cos_w0)
    a2 = (A + 1) + (A - 1) * cos_w0 - two_sqrt_A_alpha
  else:
    b0 = A * ((A + 1) + (A - 1) * cos_w0 + two_sqrt_A_alpha)
    b1 = -2 * A * ((A - 1) + (A + 1) * cos_w0)
    b2 = A * ((A + 1) + (A - 1) * cos_w0 - two_sqrt_A_alpha)
    a0 = (A + 1) - (A - 1) * cos_w0 + two_sqrt_A_alpha
    a1 = 2 * ((A - 1) - (A + 1) * cos_w0)
    a2 = (A + 1) - (A - 1) * cos_w0 - two_sqrt_A_alpha

  sos = np.array([[b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0]])
  return sos


def soft_limit_tp(audio, ceiling_db=-0.3):
  """Limiter cepat untuk preview real-time agar tidak clipping."""
  ceiling = 10.0 ** (ceiling_db / 20.0)
  scaled = audio / ceiling
  return np.tanh(scaled) * ceiling if np.max(np.abs(scaled)) > 1.0 else audio


class PreviewWindow(ctk.CTkToplevel):

  def __init__(
      self,
      master,
      dry_audio: np.ndarray,
      matched_audio: np.ndarray,
      sr: int,
      default_save_path: str,
      initial_lufs: float = -8.0,
      initial_ceiling: float = -0.3,
      metadata_source: str = None,
      on_save_callback=None,
      on_close_callback=None,
  ):
    super().__init__(master)
    self.title("Eruha Auto Mastering — Real-Time Preview")
    center_window(self, 560, 650)
    self.minsize(460, 590)
    self.transient(master)

    self.dry = dry_audio.astype(np.float32)
    self.matched = matched_audio.astype(np.float32)
    self.sr = sr
    self.total_frames = len(self.dry)
    self.default_save_path = default_save_path
    self.metadata_source = metadata_source
    self.on_save_callback = on_save_callback
    self.on_close_callback = on_close_callback

    # State pemutaran (tanpa threading.Lock untuk mencegah deadlock/Not Responding)
    self.pos = 0
    self.is_playing = False
    self._is_seeking = False
    self.stream = None
    self.bypass_var = tk.BooleanVar(value=False)
    self._filter_zi_low = None
    self._filter_zi_high = None

    # Parameter slider
    self.eq_mix_var = tk.DoubleVar(value=100.0)  # 0 - 100 %
    self.bass_var = tk.DoubleVar(value=0.0)  # -6 - +6 dB
    self.air_var = tk.DoubleVar(value=0.0)  # -6 - +6 dB
    self.width_var = tk.DoubleVar(value=100.0)  # 0 - 150 %
    self.lufs_var = tk.DoubleVar(value=float(np.clip(initial_lufs, -14.0, -6.0)))
    self.ceiling_var = tk.DoubleVar(
        value=float(np.clip(initial_ceiling, -6.0, 0.0))
    )

    rms_m = float(np.sqrt(np.mean(self.matched**2))) + 1e-10
    try:
      self.base_lufs_est = float(
          pyln.Meter(self.sr).integrated_loudness(self.matched)
      )
    except Exception:
      self.base_lufs_est = 20.0 * math.log10(rms_m) - 0.691

    self._build_ui()
    self.bind("<space>", lambda event: self.toggle_play())
    self.bind("<Escape>", lambda event: self._on_close())
    self.bind("<Control-s>", lambda event: self.save_final())
    self.bind("r", lambda event: self.reset_sliders())
    self.protocol("WM_DELETE_WINDOW", self._on_close)

  def _build_ui(self):
    pad = {"padx": 16, "pady": 6}

    ctk.CTkLabel(
        self,
        text="Real-Time Mastering Preview",
        font=ctk.CTkFont(size=18, weight="bold"),
    ).pack(pady=(16, 4))

    ctk.CTkLabel(
        self,
        text="Gunakan knob atau ketik nilai. Space: play/pause • R: reset • Ctrl+S: simpan",
        font=ctk.CTkFont(size=11),
        text_color="#9ca3af",
    ).pack(pady=(0, 10))

    # --- Transport ---
    transport_frame = ctk.CTkFrame(self)
    transport_frame.pack(fill="x", **pad)

    btn_row = ctk.CTkFrame(transport_frame, fg_color="transparent")
    btn_row.pack(fill="x", padx=12, pady=(10, 6))

    self.btn_play = ctk.CTkButton(
        btn_row, text="▶ Play", width=95, command=self.toggle_play
    )
    self.btn_play.pack(side="left", padx=(0, 6))

    self.btn_stop = ctk.CTkButton(
        btn_row,
        text="■ Stop",
        width=80,
        fg_color="#374151",
        hover_color="#4b5563",
        command=self.stop_audio,
    )
    self.btn_stop.pack(side="left", padx=(0, 10))

    self.ab_switch = ctk.CTkSwitch(
        btn_row,
        text="Bypass (Asli)",
        variable=self.bypass_var,
        onvalue=True,
        offvalue=False,
    )
    self.ab_switch.pack(side="right")

    self.time_label = ctk.CTkLabel(
        transport_frame, text=self._format_time(0), font=ctk.CTkFont(size=11)
    )
    self.time_label.pack(pady=(0, 2))

    # Seek bar aman (drag hanya update teks waktu, lepas klik baru memindah posisi audio)
    self.seek_slider = ctk.CTkSlider(
        transport_frame,
        from_=0,
        to=max(1, self.total_frames - 1),
        command=self._on_seek_drag,
    )
    self.seek_slider.set(0)
    self.seek_slider.pack(fill="x", padx=12, pady=(0, 12))
    self.seek_slider.bind("<ButtonPress-1>", self._on_seek_start)
    self.seek_slider.bind("<ButtonRelease-1>", self._on_seek_end)

    # Tombol hasil ditempatkan di area atas agar selalu terlihat.
    self.saved_path = None
    result_frame = ctk.CTkFrame(self, fg_color="transparent")
    result_frame.pack(fill="x", padx=16, pady=(0, 6))
    self.btn_open_file = ctk.CTkButton(
        result_frame, text="Buka File", height=28, state="disabled",
        fg_color="#374151", hover_color="#4b5563",
        command=self.open_saved_file,
    )
    self.btn_open_file.pack(side="left", fill="x", expand=True, padx=(0, 4))
    self.btn_open_folder = ctk.CTkButton(
        result_frame, text="Buka Folder", height=28, state="disabled",
        fg_color="#374151", hover_color="#4b5563",
        command=self.open_saved_folder,
    )
    self.btn_open_folder.pack(side="right", fill="x", expand=True, padx=(4, 0))

    # --- Knob Kustomisasi: tiga kolom dan dua baris ---
    ctrl_frame = ctk.CTkFrame(self)
    ctrl_frame.pack(fill="both", expand=True, **pad)
    knobs = [
        ("EQ Match Intensity", self.eq_mix_var, 0, 100, lambda v: f"{v:.0f}%"),
        ("Bass / Low Shelf (100 Hz)", self.bass_var, -6, 6, lambda v: f"{v:+.1f} dB"),
        ("Air / High Shelf (8.5 kHz)", self.air_var, -6, 6, lambda v: f"{v:+.1f} dB"),
        ("Stereo Width (Mid/Side)", self.width_var, 0, 150, lambda v: f"{v:.0f}%"),
        ("Target Loudness / Drive", self.lufs_var, -14.0, -6.0, lambda v: f"{v:.1f} LUFS"),
        ("True Peak Ceiling", self.ceiling_var, -6.0, 0.0, lambda v: f"{v:.1f} dBTP"),
    ]
    for index, knob in enumerate(knobs):
      ctrl_frame.grid_columnconfigure(index % 3, weight=1)
      ctrl_frame.grid_rowconfigure(index // 3, weight=1)
      KnobControl(ctrl_frame, *knob).grid(
          row=index // 3, column=index % 3, padx=6, pady=6, sticky="nsew"
      )

    # --- Tombol Aksi Bawah ---
    bottom_frame = ctk.CTkFrame(self, fg_color="transparent")
    bottom_frame.pack(fill="x", padx=16, pady=(8, 16))

    ctk.CTkButton(
        bottom_frame,
        text="Reset",
        width=90,
        fg_color="#374151",
        hover_color="#4b5563",
        command=self.reset_sliders,
    ).pack(side="left")

    self.btn_save = ctk.CTkButton(
        bottom_frame,
        text="Simpan WAV (48kHz/24-bit)",
        height=38,
        font=ctk.CTkFont(weight="bold"),
        command=self.save_final,
    )
    self.btn_save.pack(side="right", fill="x", expand=True, padx=(10, 0))

    self._update_seek_ui()

  def reset_sliders(self):
    self.eq_mix_var.set(100.0)
    self.bass_var.set(0.0)
    self.air_var.set(0.0)
    self.width_var.set(100.0)
    self.lufs_var.set(-8.0)
    self.ceiling_var.set(-0.3)

  def _format_time(self, frame):
    cur_s = int(frame / self.sr)
    tot_s = int(self.total_frames / self.sr)
    return (
        f"{cur_s // 60:02d}:{cur_s % 60:02d} / {tot_s // 60:02d}:{tot_s % 60:02d}"
    )

  def _on_seek_start(self, event=None):
    self._is_seeking = True

  def _on_seek_drag(self, val):
    self.time_label.configure(text=self._format_time(int(float(val))))

  def _on_seek_end(self, event=None):
    target_frame = int(float(self.seek_slider.get()))
    self.pos = max(0, min(target_frame, self.total_frames - 1))
    self._reset_filter_state()
    self.time_label.configure(text=self._format_time(self.pos))
    self._is_seeking = False

  def _reset_filter_state(self):
    self._filter_zi_low = None
    self._filter_zi_high = None

  def _process_chunk(self, start, frames, realtime=True):
    end = min(start + frames, self.total_frames)
    if self.bypass_var.get():
      return self.dry[start:end]

    eq_mix = float(self.eq_mix_var.get()) / 100.0
    bass_db = float(self.bass_var.get())
    air_db = float(self.air_var.get())
    width_mul = float(self.width_var.get()) / 100.0
    target_lufs = float(self.lufs_var.get())
    ceiling_db = float(self.ceiling_var.get())

    chunk = (
        self.dry[start:end] * (1.0 - eq_mix) + self.matched[start:end] * eq_mix
    )

    sos_low = design_shelf_sos(self.sr, 100.0, bass_db, kind="low")
    if sos_low is not None:
      if realtime:
        if self._filter_zi_low is None:
          self._filter_zi_low = np.zeros((sos_low.shape[0], 2, 2))
        chunk, self._filter_zi_low = signal.sosfilt(
            sos_low, chunk, axis=0, zi=self._filter_zi_low
        )
      else:
        chunk = signal.sosfilt(sos_low, chunk, axis=0)

    sos_high = design_shelf_sos(self.sr, 8500.0, air_db, kind="high")
    if sos_high is not None:
      if realtime:
        if self._filter_zi_high is None:
          self._filter_zi_high = np.zeros((sos_high.shape[0], 2, 2))
        chunk, self._filter_zi_high = signal.sosfilt(
            sos_high, chunk, axis=0, zi=self._filter_zi_high
        )
      else:
        chunk = signal.sosfilt(sos_high, chunk, axis=0)

    if abs(width_mul - 1.0) > 0.01:
      mid = 0.5 * (chunk[:, 0] + chunk[:, 1])
      side = 0.5 * (chunk[:, 0] - chunk[:, 1]) * width_mul
      chunk = np.stack([mid + side, mid - side], axis=1)

    gain_db = target_lufs - self.base_lufs_est
    chunk = chunk * (10.0 ** (gain_db / 20.0))
    chunk = soft_limit_tp(chunk, ceiling_db=ceiling_db)

    return chunk.astype(np.float32)

  def _audio_callback(self, outdata, frames, time_info, status):
    if not self.is_playing:
      outdata.fill(0)
      return

    pos = self.pos
    if pos >= self.total_frames:
      outdata.fill(0)
      self.is_playing = False
      return

    chunk = self._process_chunk(pos, frames, realtime=True)
    n = len(chunk)
    outdata[:n] = chunk
    if n < frames:
      outdata[n:] = 0
      self.is_playing = False
    self.pos = pos + n

  def toggle_play(self):
    if self.is_playing:
      self.is_playing = False
      self.btn_play.configure(text="▶ Play")
      if self.stream:
        self.stream.stop()
    else:
      if self.pos >= self.total_frames - 1024:
        self.pos = 0
        self._reset_filter_state()
      self.is_playing = True
      self.btn_play.configure(text="⏸ Pause")
      if self.stream is None:
        self.stream = sd.OutputStream(
            samplerate=self.sr,
            channels=2,
            blocksize=2048,
            dtype="float32",
            callback=self._audio_callback,
        )
      self.stream.start()

  def stop_audio(self):
    self.is_playing = False
    if self.stream:
      self.stream.stop()
    self.pos = 0
    self._reset_filter_state()
    self.seek_slider.set(0)
    self.time_label.configure(text=self._format_time(0))
    self.btn_play.configure(text="▶ Play")

  def _update_seek_ui(self):
    if not self.winfo_exists():
      return
    if self.is_playing and not self._is_seeking:
      self.seek_slider.set(self.pos)
      self.time_label.configure(text=self._format_time(self.pos))
    elif not self.is_playing and self.btn_play.cget("text") == "⏸ Pause":
      self.btn_play.configure(text="▶ Play")
    self.after(150, self._update_seek_ui)

  def save_final(self):
    self.stop_audio()
    save_path = filedialog.asksaveasfilename(
        title="Simpan Hasil Mastering",
        initialdir=os.path.dirname(self.default_save_path),
        initialfile=os.path.basename(self.default_save_path),
        defaultextension=".wav",
        filetypes=[
            ("WAV 48kHz / 24-bit", "*.wav"),
            ("FLAC 48kHz / 24-bit", "*.flac"),
            ("Ogg Vorbis", "*.ogg"),
        ],
    )
    if not save_path:
      return

    self.btn_save.configure(state="disabled", text="Menyimpan...")
    self.update()

    try:
      final_audio = self._process_chunk(0, self.total_frames, realtime=False)
      tmp_path = save_path + ".tmp"
      extension = os.path.splitext(save_path)[1].lower()
      if extension == ".flac":
        audio_format, subtype = "FLAC", "PCM_24"
      elif extension == ".ogg":
        audio_format, subtype = "OGG", "VORBIS"
      else:
        audio_format, subtype = "WAV", "PCM_24"
      try:
        sf.write(
            tmp_path,
            final_audio,
            self.sr,
            subtype=subtype,
            format=audio_format,
        )
        file_info = sf.info(tmp_path)
        if file_info.samplerate != 48000 or file_info.channels != 2:
          raise RuntimeError("Validasi output gagal: sample rate/channel tidak sesuai.")
        if extension in (".wav", ".flac") and file_info.subtype != "PCM_24":
          raise RuntimeError("Validasi output gagal: file harus PCM 24-bit.")
        os.replace(tmp_path, save_path)
      finally:
        if os.path.exists(tmp_path):
          os.remove(tmp_path)

      self._copy_metadata(save_path)
      self.saved_path = save_path
      self.btn_open_file.configure(state="normal")
      self.btn_open_folder.configure(state="normal")
      if self.on_save_callback:
        self.on_save_callback(save_path)
      format_label = extension.upper().lstrip(".") or "WAV"
      messagebox.showinfo(
          "Berhasil Disimpan",
          f"Hasil mastering ({format_label}, 48 kHz) tersimpan di:\n{save_path}",
      )
    except Exception as e:
      messagebox.showerror("Gagal Menyimpan", str(e))
    finally:
      self.btn_save.configure(
          state="normal", text="Simpan WAV (48kHz/24-bit)"
      )

  def _open_saved(self, folder=False):
    if not self.saved_path or not os.path.exists(self.saved_path):
      messagebox.showwarning(
          "File Tidak Ada", "Simpan hasil terlebih dahulu atau file sudah dipindahkan."
      )
      return
    try:
      path = os.path.dirname(os.path.abspath(self.saved_path)) if folder else self.saved_path
      if sys.platform == "win32":
        os.startfile(path)
      elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
      else:
        subprocess.Popen(["xdg-open", path])
    except OSError as e:
      messagebox.showerror("Gagal Membuka", str(e))

  def _copy_metadata(self, output_path):
    """Menyalin metadata umum dari file target jika mutagen tersedia."""
    if MutagenFile is None or not self.metadata_source:
      return
    try:
      source = MutagenFile(self.metadata_source, easy=True)
      target = MutagenFile(output_path, easy=True)
      if source is None or target is None or not source.tags:
        return
      if target.tags is None:
        target.add_tags()
      for key in ("title", "artist", "album", "albumartist", "genre", "date", "tracknumber", "copyright"):
        if key in source.tags:
          target[key] = source.tags[key]
      target.save()
    except Exception:
      # Metadata bukan bagian wajib dari audio; jangan menggagalkan export.
      pass

  def open_saved_file(self):
    self._open_saved(folder=False)

  def open_saved_folder(self):
    self._open_saved(folder=True)

  def _on_close(self):
    self.is_playing = False
    if self.stream:
      self.stream.stop()
      self.stream.close()
      self.stream = None
    self.withdraw()
    if self.on_close_callback:
      self.on_close_callback()
