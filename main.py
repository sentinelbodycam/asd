"""
Sentinel Bodycam - a bodycam-style recorder + overlay for Roblox (Windows).

- Press F5 (or click "Start Bodycam") to start recording the Roblox window.
- Plays a start sound, shows a timestamp/ID overlay on the Roblox window and a
  blinking yellow indicator in the top right.
- Press F5 again (or "Stop Bodycam") to stop. Plays the stop sound and removes
  the overlay.

This app only screen-captures the Roblox window and draws a separate overlay
window on top of it. It does NOT inject into or modify Roblox in any way.
"""

import ctypes
import json
import random
import sys
import threading
import time
import tkinter as tk
from pathlib import Path

import cv2
import keyboard
import mss
import numpy as np
import win32gui
import winsound

# Make sure window coordinates are real pixels on scaled displays.
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

APP_NAME = "Sentinel Bodycam"
APP_DIR = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent
SOUNDS_DIR = APP_DIR / "sounds"
CONFIG_PATH = APP_DIR / "config.json"
OUTPUT_DIR = Path.home() / "Videos" / "SentinelBodycam"
HOTKEY = "f5"
FPS = 30
KEY_COLOR = "#010101"  # transparent color for the overlay window
YELLOW = "#FFD21E"


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #
def load_config():
    cfg = {
        "unit_name": "SENTINEL BODY 1",
        "serial": "X" + "".join(random.choice("0123456789") for _ in range(8)),
        "fps": FPS,
    }
    if CONFIG_PATH.exists():
        try:
            cfg.update(json.loads(CONFIG_PATH.read_text()))
        except Exception:
            pass
    try:
        CONFIG_PATH.write_text(json.dumps(cfg, indent=2))
    except Exception:
        pass
    return cfg


CONFIG = load_config()


def stamp_lines():
    now = time.localtime()
    ts = time.strftime("%m-%d-%Y %H:%M:%S", now)
    tz = time.strftime("%z", now)
    return f"{ts}  {tz}", f"{CONFIG['unit_name']} {CONFIG['serial']}"


# --------------------------------------------------------------------------- #
# Sounds (drop your own start.wav / stop.wav in the sounds folder)
# --------------------------------------------------------------------------- #
def _fallback_beeps(kind):
    try:
        if kind == "start":
            winsound.Beep(1000, 140)
            time.sleep(0.05)
            winsound.Beep(1400, 140)
        else:
            winsound.Beep(1400, 140)
            time.sleep(0.05)
            winsound.Beep(900, 350)
    except Exception:
        pass


def play_sound(kind):
    path = SOUNDS_DIR / f"{kind}.wav"
    if path.exists():
        winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC)
    else:
        threading.Thread(target=_fallback_beeps, args=(kind,), daemon=True).start()


# --------------------------------------------------------------------------- #
# Roblox window helpers
# --------------------------------------------------------------------------- #
def find_roblox():
    found = []

    def cb(hwnd, _):
        if win32gui.IsWindowVisible(hwnd) and win32gui.GetWindowText(hwnd) == "Roblox":
            found.append(hwnd)

    win32gui.EnumWindows(cb, None)
    return found[0] if found else None


def client_rect(hwnd):
    """Returns (x, y, w, h) of the Roblox client area in screen pixels."""
    _, _, r, b = win32gui.GetClientRect(hwnd)
    x, y = win32gui.ClientToScreen(hwnd, (0, 0))
    return x, y, r, b


# --------------------------------------------------------------------------- #
# Recorder (burns the overlay into the video)
# --------------------------------------------------------------------------- #
def burn_overlay(img, blink_on):
    h, w = img.shape[:2]
    s = max(h / 1080.0, 0.5)
    font = cv2.FONT_HERSHEY_DUPLEX
    scale = 0.9 * s
    thick = max(1, int(round(2 * s)))
    line1, line2 = stamp_lines()
    x, y1 = int(40 * s), int(80 * s)
    y2 = y1 + int(45 * s)
    for text, y in ((line1, y1), (line2, y2)):
        cv2.putText(img, text, (x, y), font, scale, (0, 0, 0), thick + 3, cv2.LINE_AA)
        cv2.putText(img, text, (x, y), font, scale, (255, 255, 255), thick, cv2.LINE_AA)
    if blink_on:
        ox, oy = w - int(140 * s), int(30 * s)
        pts = np.array(
            [(0, 0), (76, 12), (96, 76), (20, 65)], dtype=np.float32
        ) * s + np.array([ox, oy], dtype=np.float32)
        cv2.polylines(img, [pts.astype(np.int32)], True, (30, 210, 255), max(2, int(4 * s)), cv2.LINE_AA)


class Recorder(threading.Thread):
    def __init__(self, hwnd, path):
        super().__init__(daemon=True)
        self.hwnd = hwnd
        self.path = path
        self._stop = threading.Event()
        self.error = None

    def stop(self):
        self._stop.set()

    def run(self):
        writer = None
        try:
            x, y, w, h = client_rect(self.hwnd)
            w -= w % 2
            h -= h % 2
            fps = int(CONFIG.get("fps", FPS))
            writer = cv2.VideoWriter(
                str(self.path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h)
            )
            interval = 1.0 / fps
            nxt = time.perf_counter()
            start = time.perf_counter()
            with mss.mss() as sct:
                while not self._stop.is_set():
                    try:
                        x, y, _, _ = client_rect(self.hwnd)
                    except Exception:
                        break
                    shot = sct.grab({"left": x, "top": y, "width": w, "height": h})
                    frame = np.ascontiguousarray(np.array(shot)[:, :, :3])
                    blink = int((time.perf_counter() - start) * 2) % 2 == 0
                    burn_overlay(frame, blink)
                    writer.write(frame)
                    nxt += interval
                    delay = nxt - time.perf_counter()
                    if delay > 0:
                        time.sleep(delay)
                    else:
                        nxt = time.perf_counter()
        except Exception as e:  # noqa: BLE001
            self.error = str(e)
        finally:
            if writer is not None:
                writer.release()


# --------------------------------------------------------------------------- #
# On-screen overlay (click-through, sits on top of the Roblox window)
# --------------------------------------------------------------------------- #
class Overlay:
    def __init__(self, master, hwnd):
        self.hwnd = hwnd
        self.win = tk.Toplevel(master)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.configure(bg=KEY_COLOR)
        self.win.attributes("-transparentcolor", KEY_COLOR)
        self.canvas = tk.Canvas(self.win, bg=KEY_COLOR, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.blink = True
        self._last_blink = time.time()
        self.reposition()
        self.win.update_idletasks()
        self._make_click_through()

    def _make_click_through(self):
        user32 = ctypes.windll.user32
        hwnd = user32.GetParent(self.win.winfo_id()) or self.win.winfo_id()
        GWL_EXSTYLE = -20
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        # layered | transparent (click-through) | toolwindow (no taskbar button)
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | 0x80000 | 0x20 | 0x80)
        try:
            # Keep the overlay out of other capture software so it isn't doubled
            # (the recorder burns its own copy into the video).
            user32.SetWindowDisplayAffinity(hwnd, 0x11)
        except Exception:
            pass

    def reposition(self):
        try:
            x, y, w, h = client_rect(self.hwnd)
        except Exception:
            return
        if w < 100 or h < 100:
            return
        self.w, self.h = w, h
        self.win.geometry(f"{w}x{h}+{x}+{y}")

    def draw(self):
        self.reposition()
        c = self.canvas
        c.delete("all")
        s = max(self.h / 1080.0, 0.6)
        size = max(10, int(22 * s))
        line1, line2 = stamp_lines()
        x, y = int(40 * s), int(40 * s)
        font = ("Consolas", size, "bold")
        for i, text in enumerate((line1, line2)):
            ty = y + i * int(size * 2.2)
            c.create_text(x + 2, ty + 2, text=text, anchor="nw", fill="black", font=font)
            c.create_text(x, ty, text=text, anchor="nw", fill="white", font=font)
        if time.time() - self._last_blink >= 0.5:
            self.blink = not self.blink
            self._last_blink = time.time()
        if self.blink:
            ox, oy = self.w - int(140 * s), int(30 * s)
            pts = [(0, 0), (76, 12), (96, 76), (20, 65)]
            flat = []
            for px, py in pts:
                flat += [ox + px * s, oy + py * s]
            c.create_polygon(*flat, outline=YELLOW, fill="", width=max(2, int(4 * s)))

    def destroy(self):
        try:
            self.win.destroy()
        except Exception:
            pass


# --------------------------------------------------------------------------- #
# Main control window
# --------------------------------------------------------------------------- #
class App:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title(APP_NAME)
        self.root.geometry("300x170")
        self.root.resizable(False, False)
        self.root.configure(bg="#14161a")
        self.root.attributes("-topmost", True)

        tk.Label(self.root, text="SENTINEL BODYCAM", fg="white", bg="#14161a",
                 font=("Consolas", 14, "bold")).pack(pady=(14, 2))
        self.status = tk.Label(self.root, text="Idle - open Roblox, then press F5",
                               fg="#9aa0a6", bg="#14161a", font=("Segoe UI", 9))
        self.status.pack()
        self.button = tk.Button(self.root, text="Start Bodycam (F5)", width=22, height=2,
                                bg="#FFD21E", fg="black", relief="flat",
                                font=("Segoe UI", 10, "bold"), command=self.toggle)
        self.button.pack(pady=14)

        self.recorder = None
        self.overlay = None
        self.hwnd = None

        keyboard.add_hotkey(HOTKEY, lambda: self.root.after(0, self.toggle))
        self.root.protocol("WM_DELETE_WINDOW", self.quit)
        self.tick()

    @property
    def recording(self):
        return self.recorder is not None

    def toggle(self):
        self.stop() if self.recording else self.start()

    def start(self):
        hwnd = find_roblox()
        if not hwnd:
            self.status.config(text="Roblox window not found - open Roblox first", fg="#ff6b6b")
            return
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        name = time.strftime("Sentinel_%Y-%m-%d_%H-%M-%S.mp4")
        path = OUTPUT_DIR / name
        self.hwnd = hwnd
        play_sound("start")
        self.overlay = Overlay(self.root, hwnd)
        self.recorder = Recorder(hwnd, path)
        self.recorder.start()
        self.button.config(text="Stop Bodycam (F5)", bg="#ff4d4d")
        self.status.config(text=f"RECORDING -> {name}", fg="#ff6b6b")

    def stop(self):
        if not self.recording:
            return
        self.recorder.stop()
        self.recorder.join(timeout=5)
        err = self.recorder.error
        self.recorder = None
        if self.overlay:
            self.overlay.destroy()
            self.overlay = None
        play_sound("stop")
        self.button.config(text="Start Bodycam (F5)", bg="#FFD21E")
        if err:
            self.status.config(text=f"Stopped (error: {err})", fg="#ff6b6b")
        else:
            self.status.config(text=f"Saved to {OUTPUT_DIR}", fg="#9aa0a6")

    def tick(self):
        if self.recording:
            if not win32gui.IsWindow(self.hwnd) or not self.recorder.is_alive():
                self.stop()  # Roblox closed or the recorder died
            elif self.overlay:
                if win32gui.IsIconic(self.hwnd):
                    self.overlay.win.withdraw()
                else:
                    self.overlay.win.deiconify()
                    self.overlay.draw()
        self.root.after(100, self.tick)

    def quit(self):
        self.stop()
        try:
            keyboard.unhook_all()
        except Exception:
            pass
        self.root.destroy()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    App().run()
