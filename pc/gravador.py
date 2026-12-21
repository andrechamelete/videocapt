# -*- coding: utf-8 -*-
"""
Gravador de Tela + Câmera (Windows)

Como funciona
- A câmera é uma janela flutuante sem borda (círculo / quadrado / quadrado arredondado)
  que fica sempre por cima de tudo. Clique nela para trocar o formato, arraste para mover,
  use a rodinha do mouse para mudar o tamanho, botão direito para mais opções.
- A gravação é feita pelo ffmpeg (gdigrab), que captura a tela inteira COM o cursor do mouse
  e, portanto, já grava a câmera onde você a posicionou.
- A janela de controle é excluída da captura (não aparece no vídeo).
- Atalhos globais funcionam mesmo com outro programa em foco (veja HOTKEYS abaixo).
"""
import ctypes
import os
import re
import subprocess
import sys
import threading
import time
import traceback
from ctypes import wintypes
from datetime import datetime
from pathlib import Path

if os.name != "nt":
    sys.exit("Este programa foi feito para Windows.")

import cv2
import imageio_ffmpeg
from PySide6.QtCore import QRectF, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QApplication, QColorDialog, QComboBox, QHBoxLayout, QLabel,
                               QMenu, QPushButton, QSlider, QVBoxLayout, QWidget)

# --------------------------------------------------------------------------------------
# Configurações
# --------------------------------------------------------------------------------------
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
OUT_DIR = Path.home() / "Videos" / "GravadorTela"
LOG_PATH = OUT_DIR / "ffmpeg-log.txt"
NO_WINDOW = 0x08000000  # evita piscar janela de console ao chamar o ffmpeg

MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x4000
WM_HOTKEY, WM_QUIT = 0x0312, 0x0012
VK_F9, VK_F10, VK_F11 = 0x78, 0x79, 0x7A

# id: (modificadores, tecla virtual, texto do atalho, descrição)
# Ctrl+Shift+F-tecla evita conflito com o AltGr do teclado ABNT2.
HOTKEYS = {
    1: (MOD_CONTROL | MOD_SHIFT, VK_F9, "Ctrl+Shift+F9", "gravar / parar"),
    2: (MOD_CONTROL | MOD_SHIFT, VK_F10, "Ctrl+Shift+F10", "trocar formato da câmera"),
    3: (MOD_CONTROL | MOD_SHIFT, VK_F11, "Ctrl+Shift+F11", "mostrar / ocultar câmera"),
}

SHAPES = ["circle", "square", "rounded"]
SHAPE_NAMES = {"circle": "Círculo", "square": "Quadrado", "rounded": "Quadrado arredondado"}

STYLE = """
QWidget#panel { background:#171a21; border:1px solid #2c3140; }
QLabel { color:#e8eaf0; }
QLabel#muted { color:#8b93a5; font-size:11px; }
QComboBox { background:#0f1115; color:#e8eaf0; border:1px solid #2c3140; padding:4px 6px; border-radius:6px; }
QComboBox QAbstractItemView { background:#0f1115; color:#e8eaf0; selection-background-color:#4f8cff; }
QPushButton { background:#232836; color:#e8eaf0; border:1px solid #2c3140; border-radius:6px; padding:7px 10px; }
QPushButton:hover { border-color:#4f8cff; }
QPushButton#rec { background:#ef4444; border-color:#ef4444; color:white; font-weight:600; padding:10px; }
QPushButton#close { background:transparent; border:none; color:#8b93a5; padding:2px 8px; }
QSlider::groove:horizontal { height:4px; background:#2c3140; border-radius:2px; }
QSlider::handle:horizontal { background:#4f8cff; width:14px; margin:-5px 0; border-radius:7px; }
"""


# --------------------------------------------------------------------------------------
# Utilidades
# --------------------------------------------------------------------------------------
def list_dshow():
    """Lista câmeras e microfones DirectShow usando o próprio ffmpeg."""
    video, audio = [], []
    try:
        r = subprocess.run(
            [FFMPEG, "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=20, creationflags=NO_WINDOW)
    except Exception:
        return video, audio

    section = None
    for line in r.stderr.splitlines():
        low = line.lower()
        if "directshow video devices" in low:
            section = "video"
            continue
        if "directshow audio devices" in low:
            section = "audio"
            continue
        if "alternative name" in low:
            continue
        m = re.search(r'"([^"]+)"\s*\((video|audio|none)\)', line)  # formato novo do ffmpeg
        if m:
            name, kind = m.groups()
            if kind == "video":
                video.append(name)
            elif kind == "audio":
                audio.append(name)
            continue
        m = re.search(r'\]\s+"([^"]+)"\s*$', line)  # formato antigo (usa cabeçalhos de seção)
        if m and section:
            (video if section == "video" else audio).append(m.group(1))

    dedupe = lambda items: list(dict.fromkeys(items))
    return dedupe(video), dedupe(audio)


def physical_rect(screen):
    """Retângulo da tela em pixels físicos (o que o ffmpeg/gdigrab precisa)."""
    g = screen.geometry()
    ratio = screen.devicePixelRatio()
    return g.x(), g.y(), round(g.width() * ratio), round(g.height() * ratio)


def exclude_from_capture(widget):
    """Faz a janela não aparecer em gravações/prints (Windows 10 2004+)."""
    try:
        fn = ctypes.windll.user32.SetWindowDisplayAffinity
        fn.argtypes = [wintypes.HWND, wintypes.DWORD]
        fn.restype = wintypes.BOOL
        return bool(fn(int(widget.winId()), 0x11))  # WDA_EXCLUDEFROMCAPTURE
    except Exception:
        return False


# --------------------------------------------------------------------------------------
# Atalhos globais (RegisterHotKey)
# --------------------------------------------------------------------------------------
class HotkeyThread(QThread):
    pressed = Signal(int)
    failed = Signal(str)

    def __init__(self):
        super().__init__()
        self._tid = None

    def run(self):
        user32 = ctypes.windll.user32
        self._tid = ctypes.windll.kernel32.GetCurrentThreadId()
        failed = []
        for hid, (mod, vk, label, _) in HOTKEYS.items():
            if not user32.RegisterHotKey(None, hid, mod | MOD_NOREPEAT, vk):
                failed.append(label)
        if failed:
            self.failed.emit(", ".join(failed))
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY:
                self.pressed.emit(int(msg.wParam))
        for hid in HOTKEYS:
            user32.UnregisterHotKey(None, hid)

    def stop(self):
        if self._tid:
            ctypes.windll.user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
        self.wait(1500)


# --------------------------------------------------------------------------------------
# Câmera (thread de leitura)
# --------------------------------------------------------------------------------------
class Camera(QThread):
    """Lê a webcam numa thread própria e avisa (frameReady) a cada quadro novo."""
    frameReady = Signal()

    def __init__(self):
        super().__init__()
        self.frame = None
        self.error = None
        self.fps = 0.0
        self._index = 0
        self._running = False
        self._lock = threading.Lock()

    def start_camera(self, index):
        self.stop()
        self.frame = None
        self.error = None
        self.fps = 0.0
        self._index = index
        self._running = True
        self.start()

    def run(self):
        cap = cv2.VideoCapture(self._index, cv2.CAP_DSHOW)
        if not cap.isOpened():
            self.error = "Não foi possível abrir a câmera (ela pode estar em uso por outro programa)."
            self._running = False
            return
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
        cap.set(cv2.CAP_PROP_FPS, 30)
        n, t0 = 0, time.perf_counter()
        while self._running:
            ok, frame = cap.read()
            if not ok:
                time.sleep(0.02)
                continue
            with self._lock:
                self.frame = frame
            self.frameReady.emit()
            n += 1
            dt = time.perf_counter() - t0
            if dt >= 2.0:
                self.fps = n / dt
                n, t0 = 0, time.perf_counter()
        cap.release()

    def stop(self):
        self._running = False
        if self.isRunning():
            self.wait(3000)

    def latest(self):
        with self._lock:
            return self.frame


# --------------------------------------------------------------------------------------
# Janela flutuante da câmera
# --------------------------------------------------------------------------------------
class CameraBubble(QWidget):
    shapeChanged = Signal(str)
    sizeChanged = Signal(int)
    hideRequested = Signal()

    def __init__(self, camera):
        super().__init__(None, Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.Tool
                         | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.camera = camera
        self.shape = 0
        self.mirror = True
        self.show_border = True
        self.border_color = QColor("white")
        self._qimg = None
        self._press = None
        self._moved = False
        self.resize(220, 220)

        # a imagem é atualizada a cada quadro novo da webcam (sem timer), para ficar fluida
        self.camera.frameReady.connect(self._on_frame)

    # ---- formato / tamanho
    def cycle_shape(self):
        self.shape = (self.shape + 1) % len(SHAPES)
        self.shapeChanged.emit(SHAPES[self.shape])
        self.update()

    def set_diameter(self, d):
        d = max(80, min(700, int(d)))
        if d == self.width():
            return
        c = self.geometry().center()
        self.resize(d, d)
        self.move(c.x() - d // 2, c.y() - d // 2)
        self.sizeChanged.emit(d)

    # ---- imagem
    def clear(self):
        self._qimg = None
        self.update()

    def _on_frame(self):
        if not self.isVisible():
            return
        f = self.camera.latest()
        if f is None:
            return
        h, w = f.shape[:2]
        s = min(h, w)
        y0, x0 = (h - s) // 2, (w - s) // 2
        px = max(2, int(self.width() * self.devicePixelRatioF()))
        sq = cv2.resize(f[y0:y0 + s, x0:x0 + s], (px, px), interpolation=cv2.INTER_AREA)
        if self.mirror:
            sq = cv2.flip(sq, 1)
        self._qimg = QImage(sq.data, px, px, sq.strides[0], QImage.Format.Format_BGR888).copy()
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        bw = max(3.0, self.width() * 0.025) if self.show_border else 0.0
        r = QRectF(self.rect()).adjusted(bw / 2, bw / 2, -bw / 2, -bw / 2)

        path = QPainterPath()
        shape = SHAPES[self.shape]
        if shape == "circle":
            path.addEllipse(r)
        elif shape == "square":
            path.addRect(r)
        else:
            rad = r.width() * 0.22
            path.addRoundedRect(r, rad, rad)

        if self._qimg is not None:
            p.setClipPath(path)
            p.drawImage(self.rect(), self._qimg)
            p.setClipping(False)
        else:
            p.fillPath(path, QColor(35, 38, 48))
            p.setPen(QColor(160, 165, 180))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Sem câmera")

        if bw > 0:
            p.setPen(QPen(self.border_color, bw))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)

    # ---- mouse: clique troca formato, arrastar move, rodinha redimensiona
    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._press = (e.globalPosition().toPoint(), self.pos())
            self._moved = False
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, e):
        if not self._press:
            return
        delta = e.globalPosition().toPoint() - self._press[0]
        if not self._moved and delta.manhattanLength() > 5:
            self._moved = True
        if self._moved:
            self.move(self._press[1] + delta)

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton or not self._press:
            return
        if not self._moved:
            self.cycle_shape()
        self._press = None
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def wheelEvent(self, e):
        self.set_diameter(self.width() + (12 if e.angleDelta().y() > 0 else -12))

    def contextMenuEvent(self, e):
        menu = QMenu(self)
        menu.addAction("Trocar formato", self.cycle_shape)
        a = menu.addAction("Espelhar imagem")
        a.setCheckable(True)
        a.setChecked(self.mirror)
        a.triggered.connect(lambda v: setattr(self, "mirror", v))
        b = menu.addAction("Mostrar borda")
        b.setCheckable(True)
        b.setChecked(self.show_border)
        b.triggered.connect(lambda v: (setattr(self, "show_border", v), self.update()))
        menu.addAction("Cor da borda…", self._pick_color)
        menu.addSeparator()
        menu.addAction("Ocultar câmera", self.hideRequested.emit)
        menu.exec(e.globalPos())

    def _pick_color(self):
        c = QColorDialog.getColor(self.border_color, None, "Cor da borda")
        if c.isValid():
            self.border_color = c
            self.update()


# --------------------------------------------------------------------------------------
# Painel de controle
# --------------------------------------------------------------------------------------
class Panel(QWidget):
    def __init__(self):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self.setObjectName("panel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setWindowTitle("Gravador de Tela")
        self.setFixedWidth(310)
        self.setStyleSheet(STYLE)

        self.proc = None
        self.log = None
        self.out_path = None
        self.last_path = None
        self.t0 = 0.0
        self.t_stop = 0.0
        self.stopping = False
        self.excluded = False
        self._drag = None

        self.video_names, self.audio_names = list_dshow()
        primary = QGuiApplication.primaryScreen()
        self.screens = sorted(QGuiApplication.screens(), key=lambda s: s.name() != primary.name())

        self.camera = Camera()
        self.bubble = CameraBubble(self.camera)
        self._build_ui()

        self.bubble.shapeChanged.connect(self._on_shape)
        self.bubble.sizeChanged.connect(self._on_bubble_size)
        self.bubble.hideRequested.connect(self.toggle_camera)

        self.clock = QTimer(self)
        self.clock.timeout.connect(self._tick_clock)
        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self._poll_finish)

        self.hotkeys = HotkeyThread()
        self.hotkeys.pressed.connect(self._on_hotkey)
        self.hotkeys.failed.connect(lambda s: self.status(f"Atalho(s) já em uso por outro programa: {s}"))
        self.hotkeys.start()

    # ---- interface
    def _combo(self):
        cb = QComboBox()
        cb.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        cb.setMinimumContentsLength(18)
        return cb

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 10, 14, 12)
        root.setSpacing(8)

        head = QHBoxLayout()
        title = QLabel("Gravador de Tela")
        title.setStyleSheet("font-weight:600;")
        self.lblTime = QLabel("00:00")
        self.lblTime.setObjectName("muted")
        btnClose = QPushButton("✕")
        btnClose.setObjectName("close")
        btnClose.clicked.connect(self.close)
        head.addWidget(title)
        head.addStretch()
        head.addWidget(self.lblTime)
        head.addWidget(btnClose)
        root.addLayout(head)

        self.settings = QWidget()
        sl = QVBoxLayout(self.settings)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.setSpacing(4)

        def add(text, widget):
            lab = QLabel(text)
            lab.setObjectName("muted")
            sl.addWidget(lab)
            sl.addWidget(widget)

        self.cbScreen = self._combo()
        for i, s in enumerate(self.screens):
            _, _, w, h = physical_rect(s)
            self.cbScreen.addItem(f"Tela {i + 1} — {w}×{h}")
        add("Tela a gravar", self.cbScreen)

        self.cbCam = self._combo()
        if self.video_names:
            self.cbCam.addItems(self.video_names)
        else:
            self.cbCam.addItem("Nenhuma câmera encontrada")
            self.cbCam.setEnabled(False)
        add("Câmera", self.cbCam)

        self.cbMic = self._combo()
        self.cbMic.addItem("Sem áudio")
        self.cbMic.addItems(self.audio_names)
        self.cbMic.setCurrentIndex(1 if self.audio_names else 0)
        add("Microfone", self.cbMic)

        self.cbQuality = self._combo()
        self.cbQuality.addItems(["Resolução original", "Limitar a 1080p", "Limitar a 720p"])
        add("Qualidade", self.cbQuality)

        self.cbFps = self._combo()
        self.cbFps.addItems(["30 fps", "60 fps", "24 fps"])
        add("Quadros por segundo", self.cbFps)

        self.slSize = QSlider(Qt.Orientation.Horizontal)
        self.slSize.setRange(80, 600)
        self.slSize.setValue(220)
        add("Tamanho da câmera (ou use a rodinha do mouse sobre ela)", self.slSize)
        root.addWidget(self.settings)

        self.btnShape = QPushButton("Formato: Círculo")
        self.btnShape.clicked.connect(self.bubble.cycle_shape)
        self.btnCam = QPushButton("Ocultar câmera")
        self.btnCam.clicked.connect(self.toggle_camera)
        root.addWidget(self.btnShape)
        root.addWidget(self.btnCam)

        self.btnRec = QPushButton()
        self.btnRec.setObjectName("rec")
        self.btnRec.clicked.connect(self.toggle_record)
        root.addWidget(self.btnRec)

        self.lblStatus = QLabel("Pronto.")
        self.lblStatus.setObjectName("muted")
        self.lblStatus.setWordWrap(True)
        root.addWidget(self.lblStatus)

        self.btnFolder = QPushButton("Mostrar último vídeo na pasta")
        self.btnFolder.clicked.connect(self.open_folder)
        self.btnFolder.hide()
        root.addWidget(self.btnFolder)

        hints = "\n".join(f"{label} — {desc}" for _, _, label, desc in HOTKEYS.values())
        lblHints = QLabel("Atalhos globais:\n" + hints)
        lblHints.setObjectName("muted")
        root.addWidget(lblHints)

        self.cbScreen.currentIndexChanged.connect(lambda i: self.move_bubble_to_corner(self.screens[i]))
        self.cbCam.currentIndexChanged.connect(lambda _: self.start_camera())
        self.slSize.valueChanged.connect(self.bubble.set_diameter)
        self._set_recording_ui(False)

    def status(self, text):
        self.lblStatus.setText(text)

    # ---- posicionamento inicial
    def start_up(self):
        self.show()
        primary = self.screens[0]
        g = primary.availableGeometry()
        self.move(g.right() - self.width() - 24, g.top() + 24)
        self.move_bubble_to_corner(primary)
        self.bubble.show()
        self.start_camera()
        QTimer.singleShot(400, self._apply_exclusion)

    def move_bubble_to_corner(self, screen):
        g = screen.availableGeometry()
        d = self.bubble.width()
        self.bubble.move(g.right() - d - 40, g.bottom() - d - 40)

    def _apply_exclusion(self):
        self.excluded = exclude_from_capture(self)
        if not self.excluded:
            self.status("Aviso: este Windows não permite ocultar o painel da gravação. "
                        "Ele será minimizado ao gravar; use os atalhos para parar.")

    # ---- câmera
    def start_camera(self):
        if not self.video_names:
            self.camera.error = "Nenhuma câmera encontrada."
            return
        self.bubble.clear()
        self.camera.start_camera(self.cbCam.currentIndex())
        QTimer.singleShot(4500, self._check_camera)

    def _check_camera(self):
        if self.proc:
            return
        if self.camera.error:
            self.status(self.camera.error)
        elif self.camera.fps:
            msg = f"Câmera a ~{self.camera.fps:.0f} fps."
            if self.camera.fps < 24:
                msg += " Pouca luz costuma derrubar os fps da webcam: tente iluminar mais o ambiente."
            self.status(msg)

    def toggle_camera(self):
        if self.bubble.isVisible():
            self.bubble.hide()
            self.camera.stop()
            self.btnCam.setText("Mostrar câmera")
        else:
            self.bubble.show()
            self.start_camera()
            self.btnCam.setText("Ocultar câmera")

    def _on_shape(self, shape):
        self.btnShape.setText(f"Formato: {SHAPE_NAMES[shape]}")

    def _on_bubble_size(self, d):
        self.slSize.blockSignals(True)
        self.slSize.setValue(d)
        self.slSize.blockSignals(False)

    # ---- atalhos
    def _on_hotkey(self, hid):
        if hid == 1:
            self.toggle_record()
        elif hid == 2:
            self.bubble.cycle_shape()
        elif hid == 3:
            self.toggle_camera()

    # ---- gravação
    def toggle_record(self):
        if self.proc:
            self.stop_recording()
        else:
            self.start_recording()

    def _set_recording_ui(self, rec):
        self.settings.setVisible(not rec)
        key = HOTKEYS[1][2]
        self.btnRec.setText(f"■ Parar  ({key})" if rec else f"● Gravar  ({key})")
        self.btnRec.setStyleSheet("background:#232836;border:1px solid #ef4444;" if rec else "")
        self.lblTime.setStyleSheet("color:#ef4444;font-weight:600;" if rec else "")
        self.adjustSize()

    def start_recording(self):
        if self.proc:
            return
        screen = self.screens[self.cbScreen.currentIndex()]
        x, y, w, h = physical_rect(screen)
        fps = int(self.cbFps.currentText().split()[0])
        max_h = {0: None, 1: 1080, 2: 720}[self.cbQuality.currentIndex()]
        mic = self.cbMic.currentIndex()

        OUT_DIR.mkdir(parents=True, exist_ok=True)
        self.out_path = OUT_DIR / f"gravacao-{datetime.now():%Y%m%d-%H%M%S}.mp4"

        cmd = [FFMPEG, "-y", "-hide_banner", "-loglevel", "warning",
               "-f", "gdigrab", "-framerate", str(fps), "-draw_mouse", "1",
               "-offset_x", str(x), "-offset_y", str(y), "-video_size", f"{w}x{h}", "-i", "desktop"]
        if mic > 0:
            cmd += ["-f", "dshow", "-use_wallclock_as_timestamps", "1",
                    "-thread_queue_size", "1024", "-i", f"audio={self.audio_names[mic - 1]}"]
        vf = f"scale=-2:{max_h}" if max_h and h > max_h else "crop=trunc(iw/2)*2:trunc(ih/2)*2"
        cmd += ["-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
                "-pix_fmt", "yuv420p", "-r", str(fps)]
        if mic > 0:
            cmd += ["-c:a", "aac", "-b:a", "160k", "-af", "aresample=async=1:first_pts=0"]
        cmd += ["-movflags", "+faststart", str(self.out_path)]

        env = os.environ.copy()
        env["__COMPAT_LAYER"] = "HIGHDPIAWARE"  # gdigrab capturar a tela toda em telas com escala > 100%
        self.log = open(LOG_PATH, "wb")
        try:
            self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                         stderr=self.log, env=env, creationflags=NO_WINDOW)
        except Exception as ex:
            self.log.close()
            self.log = None
            self.status(f"Não foi possível iniciar o ffmpeg: {ex}")
            return

        self.stopping = False
        self.t0 = time.time()
        self.clock.start(500)
        self._set_recording_ui(True)
        self.btnFolder.hide()
        self.status("Gravando…")
        QTimer.singleShot(1500, self._check_started)
        if not self.excluded:
            QTimer.singleShot(300, self.showMinimized)

    def _check_started(self):
        if self.proc and self.proc.poll() is not None:  # morreu logo no início
            self._finish(early_error=True)

    def stop_recording(self):
        if not self.proc or self.stopping:
            return
        self.stopping = True
        self.status("Finalizando o vídeo…")
        try:
            self.proc.stdin.write(b"q")
            self.proc.stdin.flush()
        except Exception:
            pass
        self.t_stop = time.time()
        self.poll_timer.start(250)

    def _poll_finish(self):
        if self.proc is None:
            self.poll_timer.stop()
            return
        if self.proc.poll() is None:
            if time.time() - self.t_stop > 20:
                self.proc.kill()
            return
        self.poll_timer.stop()
        self._finish()

    def _finish(self, early_error=False):
        self.proc = None
        self.stopping = False
        self.clock.stop()
        if self.log:
            self.log.close()
            self.log = None
        self._set_recording_ui(False)
        self.lblTime.setText("00:00")
        if self.isMinimized():
            self.showNormal()

        ok = self.out_path and self.out_path.exists() and self.out_path.stat().st_size > 1000
        if ok and not early_error:
            self.last_path = self.out_path
            self.status(f"Salvo: {self.out_path.name}")
            self.btnFolder.show()
        else:
            tail = ""
            try:
                tail = LOG_PATH.read_text(encoding="utf-8", errors="replace")[-300:].strip()
            except Exception:
                pass
            self.status("A gravação falhou." + (f"\n{tail}" if tail else ""))
        self.adjustSize()

    def _tick_clock(self):
        s = int(time.time() - self.t0)
        self.lblTime.setText(f"{s // 60:02d}:{s % 60:02d}")

    def open_folder(self):
        if self.last_path and self.last_path.exists():
            subprocess.Popen(f'explorer /select,"{self.last_path}"')
        else:
            os.startfile(OUT_DIR)

    # ---- arrastar o painel
    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._drag = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):
        if self._drag is not None:
            self.move(e.globalPosition().toPoint() - self._drag)

    def mouseReleaseEvent(self, _):
        self._drag = None

    # ---- encerrar
    def closeEvent(self, e):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.stdin.write(b"q")
                self.proc.stdin.flush()
                self.proc.wait(timeout=10)
            except Exception:
                self.proc.kill()
        self.hotkeys.stop()
        self.camera.stop()
        self.bubble.close()
        e.accept()
        QApplication.quit()


def main():
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    panel = Panel()
    panel.start_up()
    sys.exit(app.exec())


if __name__ == "__main__":
    try:
        main()
    except Exception:
        Path(__file__).with_name("gravador-erro.log").write_text(traceback.format_exc(), encoding="utf-8")
        raise
