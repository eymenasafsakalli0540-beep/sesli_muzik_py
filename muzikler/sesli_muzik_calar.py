"""
SESLİ MÜZİK ÇALAR (Python / Görsel Pencere + Dönen Plak)
============================================================
Mikrofonunu SÜREKLİ dinler (sabit 4 saniye beklemez, konuşmayı bitirir
bitirmez işler), Türkçe sesli komutları algılar ve müzik çalarını
kontrol eder. Konuşurken müzik otomatik kısılır ki seni daha net duysun.

Pencerede dönen bir plak (vinil) görünür; şarkı ile aynı isimde bir
resim dosyası (ör. "Altaylardan Tunaya.jpg") 'muzikler' klasörüne
koyarsan, o resim plağın etiketi olarak görünür. İğneyi (tonearm)
fare ile sürükleyerek şarkı içinde ileri/geri sarabilirsin (format
destekliyorsa).

Notlar:
- Ses tanıma için internet bağlantısı gerekir (Google'ın ücretsiz
  konuşma tanıma servisini kullanır, API anahtarı gerekmez).
- Mikrofon kaydı için 'sounddevice' kullanılır.
- Şarkı çalmak için 'pygame' kullanılır.
- Albüm kapağı için 'Pillow', şarkı süresi için 'mutagen' kullanılır.

Çalıştırmak için:
    pip install -r requirements.txt
    python sesli_muzik_calar.py
"""

import os
import io
import re
import json
import math
import queue
import difflib
import threading
import time
import urllib.request
import urllib.parse
import tkinter as tk
from tkinter import ttk, filedialog

import numpy as np
import sounddevice as sd
import speech_recognition as sr
import pygame
from PIL import Image, ImageDraw, ImageFont, ImageTk

try:
    from mutagen import File as MutagenFile
except ImportError:
    MutagenFile = None

SAMPLE_RATE = 16000
FRAME_MS = 30                          # her ham ses karesi kaç ms
FRAME_SAMPLES = int(SAMPLE_RATE * FRAME_MS / 1000)
SILENCE_MS = 550                       # bu kadar sessizlikten sonra konuşma biter say
SILENCE_FRAMES = max(1, int(SILENCE_MS / FRAME_MS))
MIN_SPEECH_FRAMES = int(250 / FRAME_MS)  # çok kısa gürültüleri komut sayma
LANGUAGE = "tr-TR"
SUPPORTED_EXTS = (".mp3", ".wav", ".ogg")
IMAGE_EXTS = (".jpg", ".jpeg", ".png")

DISC_SIZE = 230
LABEL_SIZE = 108
ART_CACHE_DIRNAME = ".kapak_onbellek"


def fetch_album_art_online(track_name, dest_folder):
    """iTunes'un ücretsiz, herkese açık arama API'sinden albüm kapağını
    indirir ve diske kaydeder. Şarkının kendisini İNDİRMEZ, sadece
    kapak resmini çeker. İnternet yoksa/eşleşme bulunamazsa None döner."""
    try:
        query = urllib.parse.quote(track_name)
        url = f"https://itunes.apple.com/search?term={query}&media=music&limit=1"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=6) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        results = data.get("results", [])
        if not results:
            return None
        art_url = results[0].get("artworkUrl100")
        if not art_url:
            return None
        art_url_hi = art_url.replace("100x100bb", "600x600bb")
        req2 = urllib.request.Request(art_url_hi, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req2, timeout=6) as resp:
            img_bytes = resp.read()

        os.makedirs(dest_folder, exist_ok=True)
        safe_name = re.sub(r'[\\/:*?"<>|]', "_", track_name)[:80]
        dest_path = os.path.join(dest_folder, safe_name + ".jpg")
        with open(dest_path, "wb") as f:
            f.write(img_bytes)
        return dest_path
    except Exception:
        return None


# ------------------------------- ÇALAR -------------------------------

class Player:
    """Müzik çalma mantığı. Olay/log mesajlarını bir kuyruğa (event_queue)
    yazar, arayüz onu okuyup gösterir."""

    def __init__(self, folder, event_queue):
        self.folder = folder
        self.event_queue = event_queue
        self.tracks = self._scan(folder)
        self.index = -1
        self.volume = 0.7
        self.muted = False
        self.ducked = False
        self.resume_after_duck = False
        self.currently_playing = False
        self.duration = 0.0
        self.play_start_wall = None   # time.time() değeri: çalma neyin üstüne başladı
        self.play_start_offset = 0.0  # o an şarkının kaçıncı saniyesinden başladı
        self.paused_at = 0.0

        try:
            pygame.mixer.init()
            pygame.mixer.music.set_volume(self.volume)
        except pygame.error as e:
            self._emit("log", f"Ses aygıtı açılamadı: {e}")

        if self.tracks:
            self.load(0, autoplay=False)
        else:
            self._emit("log", f"'{folder}' klasöründe mp3/wav/ogg bulunamadı.")

    def _scan(self, folder):
        if not os.path.isdir(folder):
            return []
        files = [f for f in sorted(os.listdir(folder)) if f.lower().endswith(SUPPORTED_EXTS)]
        return [os.path.join(folder, f) for f in files]

    def _emit(self, kind, payload):
        self.event_queue.put((kind, payload))

    def _find_album_art(self, track_path):
        base = os.path.splitext(track_path)[0]
        for ext in IMAGE_EXTS:
            candidate = base + ext
            if os.path.exists(candidate):
                return candidate
        return None

    def _fetch_art_async(self, track_name, request_index):
        cache_dir = os.path.join(self.folder, ART_CACHE_DIRNAME)
        art_path = fetch_album_art_online(track_name, cache_dir)
        # Kullanıcı bu arada başka şarkıya geçmiş olabilir, hâlâ aynı
        # şarkı çalıyorsa güncelle
        if art_path and self.index == request_index:
            self._emit("art_update", {"name": track_name, "art": art_path})

    def _read_duration(self, path):
        if MutagenFile is None:
            return 0.0
        try:
            audio = MutagenFile(path)
            if audio is not None and audio.info is not None:
                return float(audio.info.length)
        except Exception:
            pass
        return 0.0

    def load(self, index, autoplay=True):
        if not self.tracks:
            self._emit("log", "Playlist boş, çalınacak şarkı yok.")
            return
        self.index = index % len(self.tracks)
        path = self.tracks[self.index]
        pygame.mixer.music.load(path)
        name = os.path.splitext(os.path.basename(path))[0]
        self.duration = self._read_duration(path)
        art_path = self._find_album_art(path)
        self.play_start_offset = 0.0
        self.paused_at = 0.0
        self._emit("track", {"name": name, "art": art_path, "duration": self.duration})

        if not art_path:
            # Yerelde kapak yok -> arka planda internetten çekmeyi dene
            # (şarkının kendisi indirilmez, sadece kapak resmi)
            request_index = self.index
            threading.Thread(
                target=self._fetch_art_async, args=(name, request_index), daemon=True
            ).start()

        if autoplay:
            pygame.mixer.music.play()
            self.play_start_wall = time.time()
            self.currently_playing = True
            self._emit("playing", True)
        else:
            self.currently_playing = False

    def play(self):
        if not self.tracks:
            self._emit("log", "Playlist boş, önce 'muzikler' klasörüne şarkı ekle.")
            return
        if self.index == -1:
            self.load(0, autoplay=True)
            return
        if pygame.mixer.music.get_busy():
            pygame.mixer.music.unpause()
        else:
            pygame.mixer.music.play(start=self.paused_at if self.paused_at else 0)
        self.play_start_wall = time.time() - self.paused_at
        self.currently_playing = True
        self._emit("playing", True)

    def pause(self):
        self.paused_at = self.get_position()
        pygame.mixer.music.pause()
        self.currently_playing = False
        self._emit("playing", False)

    def next(self):
        self.load(self.index + 1, autoplay=True)

    def prev(self):
        self.load(self.index - 1, autoplay=True)

    def play_index(self, index):
        """Belirli bir şarkıyı doğrudan çalar (isimle bulunduğunda kullanılır)."""
        self.load(index, autoplay=True)

    def seek(self, seconds):
        """İğneyi sürükleyince ya da butonla şarkı içinde ileri/geri sarmayı dener."""
        if self.duration <= 0:
            self._emit("log", "Bu şarkının süresi bilinmiyor, sarma yapılamıyor.")
            return
        seconds = max(0.0, min(seconds, max(self.duration - 0.5, 0.0)))
        try:
            pygame.mixer.music.play(start=seconds)
            self.play_start_wall = time.time() - seconds
            self.paused_at = seconds
            self.currently_playing = True
            self._emit("playing", True)
        except Exception:
            self._emit("log", "Bu dosya formatı için sarma (seek) desteklenmiyor.")

    def seek_by(self, delta_seconds):
        """Şu anki konumdan göreceli olarak ileri (+) / geri (-) sarar."""
        self.seek(self.get_position() + delta_seconds)

    def get_position(self):
        if self.play_start_wall is None:
            return self.paused_at
        if not pygame.mixer.music.get_busy():
            return self.paused_at
        pos = time.time() - self.play_start_wall
        if self.duration:
            pos = min(pos, self.duration)
        return max(0.0, pos)

    def set_volume(self, v):
        self.volume = max(0.0, min(1.0, v))
        self.muted = False
        pygame.mixer.music.set_volume(self.volume)
        self._emit("volume", self.volume)

    def volume_up(self):
        self.set_volume(self.volume + 0.15)

    def volume_down(self):
        self.set_volume(self.volume - 0.15)

    def mute(self):
        self.muted = True
        pygame.mixer.music.set_volume(0)
        self._emit("volume", 0.0)

    def unmute(self):
        self.muted = False
        pygame.mixer.music.set_volume(self.volume)
        self._emit("volume", self.volume)

    def duck(self):
        """Konuşma algılanınca müziği (ses kısmak yerine) tamamen duraklatır."""
        if self.ducked:
            return
        self.ducked = True
        self.resume_after_duck = self.currently_playing
        if self.currently_playing:
            self.paused_at = self.get_position()
            pygame.mixer.music.pause()
            self.currently_playing = False
            self._emit("playing", False)

    def unduck(self):
        """Konuşma bitince, dinlemeden önce çalıyorduysa kaldığı yerden devam eder."""
        if not self.ducked:
            return
        self.ducked = False
        if self.resume_after_duck:
            pygame.mixer.music.unpause()
            self.play_start_wall = time.time() - self.paused_at
            self.currently_playing = True
            self._emit("playing", True)
        self.resume_after_duck = False


# --------------------------- KOMUT EŞLEME -------------------------------

def turkish_normalize(s):
    """Karşılaştırma için metni sadeleştirir (küçük harf, Türkçe karakterleri
    sadeleştir, noktalama/boşluk temizle)."""
    s = s.lower()
    s = s.translate(str.maketrans("çğıöşü", "cgiosu"))
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def find_track_by_name(text, tracks):
    """Söylenen metne en çok benzeyen şarkı adını bulur (tam telaffuz
    gerekmez, bulanık/kısmi eşleşme de kabul edilir)."""
    text_norm = turkish_normalize(text)
    if len(text_norm) < 3:
        return None

    best_idx, best_score = None, 0.0
    for i, path in enumerate(tracks):
        name = os.path.splitext(os.path.basename(path))[0]
        name_norm = turkish_normalize(name)
        if not name_norm:
            continue
        if name_norm in text_norm or text_norm in name_norm:
            score = 0.9
        else:
            score = difflib.SequenceMatcher(None, name_norm, text_norm).ratio()
        if score > best_score:
            best_score, best_idx = score, i

    return best_idx if best_score >= 0.5 else None


def handle_command(text, player):
    t = text.lower()
    if "sonraki" in t:
        player.next(); return "Sonraki şarkı"
    if "önceki" in t or "onceki" in t:
        player.prev(); return "Önceki şarkı"
    if "sesi art" in t or "ses art" in t or "sesi yüksel" in t or "sesi yukselt" in t:
        player.volume_up(); return "Ses arttırıldı"
    if "sesi kıs" in t or "sesi kis" in t or "ses kıs" in t or "sesi azalt" in t:
        player.volume_down(); return "Ses kısıldı"
    if "sustur" in t or "sessiz" in t:
        player.mute(); return "Sessize alındı"
    if "sesi aç" in t or "sesi ac" in t:
        player.unmute(); return "Ses açıldı"
    if "durdur" in t or "duraklat" in t or "dur dur" in t or t.strip() == "dur":
        player.pause(); return "Duraklatıldı"
    if "devam et" in t or "başlat" in t or "baslat" in t or t.strip() in ("çal", "cal"):
        player.play(); return "Çalmaya başladı"
    if "ileri sar" in t or "ileri al" in t:
        player.seek_by(10); return "10 saniye ileri sarıldı"
    if "geri sar" in t or "geri al" in t:
        player.seek_by(-10); return "10 saniye geri sarıldı"
    if "baştan" in t or "bastan" in t:
        player.seek(0); return "Baştan başladı"

    # Hiçbir sabit komutla eşleşmedi -> belki bir şarkı ismi söylendi
    idx = find_track_by_name(text, player.tracks)
    if idx is not None:
        player.play_index(idx)
        name = os.path.splitext(os.path.basename(player.tracks[idx]))[0]
        return f"'{name}' şarkısına geçildi"

    return None


# --------------------------- SES TANIMA (VAD) -------------------------------
# Sabit 4 saniye beklemek yerine: sürekli dinler, konuşma başlayınca yakalar,
# ~0.55 saniye sessizlik olunca konuşmanın bittiğini anlar ve hemen işler.
# Bu şekilde tepki süresi konuşma uzunluğu + ~0.5-1 saniyeye iner.

def listen_loop(player, stop_event, event_queue):
    frame_queue = queue.Queue()

    def audio_callback(indata, frames, time_info, status):
        frame_queue.put(indata.copy())

    try:
        stream = sd.InputStream(
            samplerate=SAMPLE_RATE, channels=1, dtype="int16",
            blocksize=FRAME_SAMPLES, callback=audio_callback,
        )
        stream.start()
    except Exception as e:
        event_queue.put(("log", f"Mikrofon açılamadı: {e}"))
        return

    event_queue.put(("mic", True))
    recognizer = sr.Recognizer()

    # --- Ortam gürültüsüne göre kısa bir kalibrasyon ---
    calib_samples = []
    calib_deadline = time.time() + 0.8
    while time.time() < calib_deadline:
        try:
            frame = frame_queue.get(timeout=0.2)
            calib_samples.append(float(np.sqrt(np.mean(frame.astype(np.float32) ** 2))))
        except queue.Empty:
            break
    noise_floor = float(np.mean(calib_samples)) if calib_samples else 80.0
    threshold = max(noise_floor * 2.6, 120.0)

    speech_frames = []
    is_speaking = False
    silence_run = 0

    def process_utterance(frames):
        raw = b"".join(f.tobytes() for f in frames)
        audio_data = sr.AudioData(raw, SAMPLE_RATE, 2)
        try:
            text = recognizer.recognize_google(audio_data, language=LANGUAGE)
            result = handle_command(text, player)
            if result:
                event_queue.put(("log", f'"{text}" -> {result}'))
            else:
                event_queue.put(("log", f'"{text}" -> tanınmadı'))
        except sr.UnknownValueError:
            pass
        except sr.RequestError as e:
            event_queue.put(("log", f"Ses tanıma servisine ulaşılamadı: {e}"))
        except Exception as e:
            event_queue.put(("log", f"Hata: {e}"))

    while not stop_event.is_set():
        try:
            frame = frame_queue.get(timeout=0.2)
        except queue.Empty:
            continue

        rms = float(np.sqrt(np.mean(frame.astype(np.float32) ** 2)))

        if rms > threshold:
            if not is_speaking:
                is_speaking = True
                speech_frames = []
                player.duck()
            speech_frames.append(frame)
            silence_run = 0
        else:
            if is_speaking:
                speech_frames.append(frame)
                silence_run += 1
                if silence_run >= SILENCE_FRAMES:
                    is_speaking = False
                    player.unduck()
                    if len(speech_frames) >= MIN_SPEECH_FRAMES:
                        utter = speech_frames
                        threading.Thread(target=process_utterance, args=(utter,), daemon=True).start()
                    speech_frames = []
                    silence_run = 0

    try:
        stream.stop()
        stream.close()
    except Exception:
        pass
    player.unduck()
    event_queue.put(("mic", False))


# --------------------------------- PLAK GÖRSELİ --------------------------------

def build_disc_image(size, label_size, album_art_path, track_name):
    """Dönen plak dokusunu (oluklar + etiket) tek bir PIL görseli olarak üretir."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    center = size / 2

    # Vinil gövdesi
    draw.ellipse([2, 2, size - 2, size - 2], fill=(26, 24, 34, 255))
    # Oluklar (konsantrik daireler)
    r = size / 2 - 6
    while r > label_size / 2 + 4:
        draw.ellipse([center - r, center - r, center + r, center + r],
                     outline=(48, 44, 60, 255), width=1)
        r -= 6

    # Etiket (albüm kapağı ya da şarkı adı)
    label_r = label_size / 2
    if album_art_path:
        try:
            art = Image.open(album_art_path).convert("RGB")
            side = min(art.size)
            left = (art.size[0] - side) / 2
            top = (art.size[1] - side) / 2
            art = art.crop((left, top, left + side, top + side)).resize((label_size, label_size))
            mask = Image.new("L", (label_size, label_size), 0)
            ImageDraw.Draw(mask).ellipse([0, 0, label_size, label_size], fill=255)
            img.paste(art, (int(center - label_r), int(center - label_r)), mask)
        except Exception:
            album_art_path = None

    if not album_art_path:
        draw.ellipse([center - label_r, center - label_r, center + label_r, center + label_r],
                     fill=(201, 131, 75, 255))
        try:
            font = ImageFont.truetype("arial.ttf", 12)
        except Exception:
            font = ImageFont.load_default()
        text = track_name[:16] + ("…" if len(track_name) > 16 else "")
        bbox = draw.textbbox((0, 0), text, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        draw.text((center - tw / 2, center - th / 2), text, fill=(20, 18, 28, 255), font=font)

    # Orta iğne deliği
    draw.ellipse([center - 4, center - 4, center + 4, center + 4], fill=(15, 14, 20, 255))
    return img


# --------------------------------- ARAYÜZ --------------------------------

class App:
    def __init__(self, root):
        self.root = root
        self.root.title("Sesli Müzik Çalar")
        self.root.geometry("560x700")
        self.root.minsize(500, 640)

        self.FG = "#ede8de"
        self.BG = "#14121c"
        self.PANEL = "#221f30"
        self.ACCENT = "#c9834b"
        self.PERI = "#8891c9"
        self.root.configure(bg=self.BG)

        self.event_queue = queue.Queue()
        self.stop_event = threading.Event()
        self.player = None
        self.listener_thread = None

        self.disc_base_image = None      # PIL Image (dönmemiş)
        self.disc_photo = None            # ImageTk.PhotoImage (canvas'ta gösterilen)
        self.disc_angle = 0.0
        self.is_playing = False
        self.current_track_name = None
        self.duration = 0.0

        self.tonearm_dragging = False
        self.tonearm_min_angle = -28
        self.tonearm_max_angle = 18

        self._build_ui()
        self._start_player_and_listener()
        self.root.after(150, self._poll_events)
        self.root.after(40, self._animate_disc)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # ---------- Arayüz kurulumu ----------

    def _build_ui(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        style.configure("TFrame", background=self.BG)
        style.configure("Panel.TFrame", background=self.PANEL)
        style.configure("TLabel", background=self.BG, foreground=self.FG, font=("Segoe UI", 10))
        style.configure("Panel.TLabel", background=self.PANEL, foreground=self.FG, font=("Segoe UI", 10))
        style.configure("Title.TLabel", background=self.BG, foreground=self.FG, font=("Segoe UI", 16, "bold"))
        style.configure("Track.TLabel", background=self.BG, foreground=self.ACCENT, font=("Segoe UI", 13, "italic"))
        style.configure("TButton", font=("Segoe UI", 10))

        main = ttk.Frame(self.root, padding=14)
        main.pack(fill="both", expand=True)

        ttk.Label(main, text="Sesli Müzik Çalar", style="Title.TLabel").pack(anchor="w")

        # ---- Plak (canvas) ----
        disc_wrap = ttk.Frame(main)
        disc_wrap.pack(pady=(10, 4))
        canvas_size = DISC_SIZE + 60
        self.canvas = tk.Canvas(disc_wrap, width=canvas_size, height=canvas_size,
                                 bg=self.BG, highlightthickness=0)
        self.canvas.pack()
        self.canvas_center = (canvas_size / 2, canvas_size / 2)
        self.disc_image_id = self.canvas.create_image(*self.canvas_center, image=None)

        # Tonearm (iğne kolu): pivot sağ üstte, uç kısmı sürüklenebilir
        pivot = (canvas_size - 26, 26)
        self.tonearm_pivot = pivot
        self.tonearm_arm_len = 92
        self.tonearm_line_id = self.canvas.create_line(*pivot, *pivot, width=4,
                                                         fill="#3a3548", capstyle="round")
        self.tonearm_head_id = self.canvas.create_oval(0, 0, 0, 0, fill=self.ACCENT, outline="")
        self.canvas.tag_bind(self.tonearm_head_id, "<Button-1>", self._on_tonearm_press)
        self.canvas.tag_bind(self.tonearm_head_id, "<B1-Motion>", self._on_tonearm_drag)
        self.canvas.tag_bind(self.tonearm_head_id, "<ButtonRelease-1>", self._on_tonearm_release)
        self._set_tonearm_angle(self.tonearm_min_angle)

        self.track_label = ttk.Label(main, text="Şarkı bekleniyor...", style="Track.TLabel", wraplength=500)
        self.track_label.pack(anchor="w", pady=(8, 2))

        self.status_label = ttk.Label(main, text="Durum: -  |  0:00 / 0:00")
        self.status_label.pack(anchor="w")

        self.volume_label = ttk.Label(main, text="Ses: 70")
        self.volume_label.pack(anchor="w", pady=(0, 8))

        btn_row = ttk.Frame(main)
        btn_row.pack(anchor="w", pady=(0, 8))
        ttk.Button(btn_row, text="Önceki", command=lambda: self.player and self.player.prev()).pack(side="left", padx=(0, 6))
        ttk.Button(btn_row, text="◀ 10sn", command=lambda: self.player and self.player.seek_by(-10)).pack(side="left", padx=(0, 6))
        ttk.Button(btn_row, text="Çal/Duraklat", command=self._toggle_play).pack(side="left", padx=(0, 6))
        ttk.Button(btn_row, text="10sn ▶", command=lambda: self.player and self.player.seek_by(10)).pack(side="left", padx=(0, 6))
        ttk.Button(btn_row, text="Sonraki", command=lambda: self.player and self.player.next()).pack(side="left")

        # Klavye kısayolları: sol/sağ ok = 10sn geri/ileri sar, boşluk = çal/duraklat
        self.root.bind("<Left>", lambda e: self.player and self.player.seek_by(-10))
        self.root.bind("<Right>", lambda e: self.player and self.player.seek_by(10))
        self.root.bind("<space>", lambda e: self._toggle_play())

        vol_row = ttk.Frame(main)
        vol_row.pack(anchor="w", fill="x", pady=(0, 8))
        ttk.Button(vol_row, text="Sesi Kıs", command=lambda: self.player and self.player.volume_down()).pack(side="left", padx=(0, 6))
        ttk.Button(vol_row, text="Sesi Arttır", command=lambda: self.player and self.player.volume_up()).pack(side="left", padx=(0, 6))
        ttk.Button(vol_row, text="Farklı Klasör Seç", command=self._choose_folder).pack(side="left")

        self.mic_label = ttk.Label(main, text="Mikrofon: kapalı", font=("Segoe UI", 10, "bold"))
        self.mic_label.pack(anchor="w", pady=(2, 8))

        info = ttk.Frame(main, style="Panel.TFrame", padding=10)
        info.pack(fill="x", pady=(0, 8))
        commands_text = (
            "Söyleyebileceğin komutlar:\n"
            "\"sonraki şarkı\"  \"önceki şarkı\"  \"sesi arttır\"  \"sesi kıs\"\n"
            "\"durdur\" / \"duraklat\"  \"çal\" / \"devam et\"  \"sustur\"  \"sesi aç\"\n"
            "\"ileri sar\"  \"geri sar\"  \"baştan\"\n"
            "Bir şarkının adını söylersen direkt ona geçer (tam telaffuz gerekmez).\n"
            "Klavye: ← → 10sn sar, boşluk çal/duraklat.\n"
            "İpucu: yerelde resim yoksa kapak internetten otomatik aranır."
        )
        ttk.Label(info, text=commands_text, style="Panel.TLabel", justify="left").pack(anchor="w")

        ttk.Label(main, text="Komut Geçmişi:").pack(anchor="w")
        log_frame = ttk.Frame(main)
        log_frame.pack(fill="both", expand=True, pady=(4, 0))
        self.log_box = tk.Listbox(log_frame, bg=self.PANEL, fg=self.FG, borderwidth=0,
                                   highlightthickness=0, font=("Consolas", 9))
        self.log_box.pack(side="left", fill="both", expand=True)
        scrollbar = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_box.yview)
        self.log_box.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")

    def _toggle_play(self):
        if not self.player:
            return
        if pygame.mixer.music.get_busy() and self.is_playing:
            self.player.pause()
        else:
            self.player.play()

    # ---------- Tonearm (iğne) ----------

    def _set_tonearm_angle(self, angle_deg):
        px, py = self.tonearm_pivot
        rad = math.radians(angle_deg + 90)
        hx = px + self.tonearm_arm_len * math.cos(rad) * -1
        hy = py + self.tonearm_arm_len * math.sin(rad)
        # basit sabit yön: aşağı-sol yönünde sallanır
        rad2 = math.radians(200 + angle_deg)
        hx = px + self.tonearm_arm_len * math.cos(rad2)
        hy = py + self.tonearm_arm_len * math.sin(rad2)
        self.canvas.coords(self.tonearm_line_id, px, py, hx, hy)
        self.canvas.coords(self.tonearm_head_id, hx - 7, hy - 7, hx + 7, hy + 7)
        self._tonearm_head_pos = (hx, hy)

    def _on_tonearm_press(self, event):
        self.tonearm_dragging = True

    def _on_tonearm_drag(self, event):
        if not self.tonearm_dragging:
            return
        px, py = self.tonearm_pivot
        dx, dy = event.x - px, event.y - py
        angle = math.degrees(math.atan2(dy, dx)) - 200
        angle = max(self.tonearm_min_angle, min(self.tonearm_max_angle, angle))
        self._set_tonearm_angle(angle)

    def _on_tonearm_release(self, event):
        if not self.tonearm_dragging or not self.player:
            self.tonearm_dragging = False
            return
        self.tonearm_dragging = False
        px, py = self.tonearm_pivot
        dx, dy = event.x - px, event.y - py
        angle = math.degrees(math.atan2(dy, dx)) - 200
        angle = max(self.tonearm_min_angle, min(self.tonearm_max_angle, angle))
        frac = (angle - self.tonearm_min_angle) / (self.tonearm_max_angle - self.tonearm_min_angle)
        frac = max(0.0, min(1.0, frac))
        if self.duration > 0:
            self.player.seek(frac * self.duration)

    def _update_tonearm_from_position(self):
        if self.tonearm_dragging or self.duration <= 0 or not self.player:
            return
        pos = self.player.get_position()
        frac = max(0.0, min(1.0, pos / self.duration))
        angle = self.tonearm_min_angle + frac * (self.tonearm_max_angle - self.tonearm_min_angle)
        self._set_tonearm_angle(angle)

    # ---------- Plak animasyonu ----------

    def _animate_disc(self):
        if self.is_playing and self.disc_base_image is not None:
            self.disc_angle = (self.disc_angle + 5) % 360
            rotated = self.disc_base_image.rotate(self.disc_angle, resample=Image.BICUBIC)
            self.disc_photo = ImageTk.PhotoImage(rotated)
            self.canvas.itemconfig(self.disc_image_id, image=self.disc_photo)
        self._update_tonearm_from_position()
        if self.player and self.duration > 0:
            pos = self.player.get_position()
            self.status_label.config(
                text=f"Durum: {'Çalıyor' if self.is_playing else 'Duraklatıldı'}  |  "
                     f"{self._fmt_time(pos)} / {self._fmt_time(self.duration)}"
            )
        self.root.after(40, self._animate_disc)

    @staticmethod
    def _fmt_time(seconds):
        seconds = max(0, int(seconds))
        return f"{seconds // 60}:{seconds % 60:02d}"

    # ---------- Başlangıç ----------

    def _start_player_and_listener(self):
        default_folder = os.path.join(os.path.dirname(os.path.abspath(__file__)), "muzikler")
        os.makedirs(default_folder, exist_ok=True)
        self.player = Player(default_folder, self.event_queue)

        self.listener_thread = threading.Thread(
            target=listen_loop, args=(self.player, self.stop_event, self.event_queue), daemon=True
        )
        self.listener_thread.start()

    def _choose_folder(self):
        folder = filedialog.askdirectory(title="Müzik klasörünü seç")
        if not folder:
            return
        self.player = Player(folder, self.event_queue)

    # ---------- Kuyruktan gelen olayları arayüze işleme ----------

    def _poll_events(self):
        try:
            while True:
                kind, payload = self.event_queue.get_nowait()
                if kind == "track":
                    name = payload["name"]
                    self.current_track_name = name
                    self.track_label.config(text=f"Çalıyor: {name}")
                    self.duration = payload.get("duration", 0.0)
                    self.disc_base_image = build_disc_image(DISC_SIZE, LABEL_SIZE, payload.get("art"), name)
                    self.disc_angle = 0.0
                    self._set_tonearm_angle(self.tonearm_min_angle)
                elif kind == "art_update":
                    # İnternetten kapak indirme tamamlandı; hâlâ aynı şarkı
                    # görüntüleniyorsa plağı bu kapakla yeniden çiz
                    if payload.get("name") == getattr(self, "current_track_name", None):
                        self.disc_base_image = build_disc_image(
                            DISC_SIZE, LABEL_SIZE, payload.get("art"), payload.get("name", "")
                        )
                        self.log_box.insert(0, f"[{time.strftime('%H:%M:%S')}] Albüm kapağı internetten bulundu")
                elif kind == "playing":
                    self.is_playing = bool(payload)
                elif kind == "volume":
                    self.volume_label.config(text=f"Ses: {int(round(payload * 100))}")
                elif kind == "mic":
                    self.mic_label.config(text=f"Mikrofon: {'dinliyor (sürekli)' if payload else 'kapalı'}")
                elif kind == "log":
                    ts = time.strftime("%H:%M:%S")
                    self.log_box.insert(0, f"[{ts}] {payload}")
        except queue.Empty:
            pass
        self.root.after(120, self._poll_events)

    def _on_close(self):
        self.stop_event.set()
        pygame.mixer.music.stop()
        self.root.after(300, self.root.destroy)


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
