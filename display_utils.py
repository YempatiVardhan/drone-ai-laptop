"""
display_utils.py - big laptop window for the drone video.

Scales the 640x352 drone video up to fill the screen (keeping its shape, black
bars at the sides), maps mouse clicks back to video coordinates, and draws the
status text sharp at screen resolution.

Keys handled here:  v = toggle full screen / window,  Esc = leave full screen
"""
import sys

import cv2
import numpy as np


def screen_size():
    if sys.platform.startswith("win"):
        try:
            import ctypes
            user32 = ctypes.windll.user32
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(1)   # real pixels on scaled displays
            except Exception:
                pass
            return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
        except Exception:
            pass
    return 1280, 720


class BigWindow:
    def __init__(self, name, on_left_click=None, on_right_click=None, fullscreen=True):
        self.name = name
        self.on_left, self.on_right = on_left_click, on_right_click
        self.sw, self.sh = screen_size()
        self.fullscreen = fullscreen
        self.map = (1.0, 0, 0)          # scale, x offset, y offset
        cv2.namedWindow(name, cv2.WINDOW_NORMAL)
        cv2.setMouseCallback(name, self._mouse)
        self._apply_mode()

    def _canvas_size(self):
        if self.fullscreen:
            return self.sw, self.sh
        return int(self.sw * 0.75), int(self.sh * 0.75)

    def _apply_mode(self):
        if self.fullscreen:
            cv2.setWindowProperty(self.name, cv2.WND_PROP_FULLSCREEN, cv2.WINDOW_FULLSCREEN)
        else:
            cv2.setWindowProperty(self.name, cv2.WND_PROP_FULLSCREEN, cv2.WINDOW_NORMAL)
            cw, ch = self._canvas_size()
            cv2.resizeWindow(self.name, cw, ch)

    def _mouse(self, event, x, y, flags, _):
        s, ox, oy = self.map
        vx, vy = int((x - ox) / s), int((y - oy) / s)
        if event == cv2.EVENT_LBUTTONDOWN and self.on_left:
            self.on_left(vx, vy)
        elif event == cv2.EVENT_RBUTTONDOWN and self.on_right:
            self.on_right(vx, vy)

    def show(self, frame, status=None, help_text=None, status_color=(0, 200, 255)):
        """Draw frame scaled to the window. Returns the key pressed (0-255) or 255 for none."""
        cw, ch = self._canvas_size()
        h, w = frame.shape[:2]
        s = min(cw / w, ch / h)
        nw, nh = int(w * s), int(h * s)
        ox, oy = (cw - nw) // 2, (ch - nh) // 2
        canvas = np.zeros((ch, cw, 3), np.uint8)
        canvas[oy:oy + nh, ox:ox + nw] = cv2.resize(frame, (nw, nh), interpolation=cv2.INTER_LINEAR)
        self.map = (s, ox, oy)

        fs = max(0.6, ch / 900)          # text size follows the screen size
        th = max(1, int(fs * 2))
        bar = int(44 * fs)
        if status:
            cv2.rectangle(canvas, (0, ch - bar), (cw, ch), (0, 0, 0), -1)
            cv2.putText(canvas, status, (14, ch - int(bar * 0.3)), cv2.FONT_HERSHEY_SIMPLEX,
                        fs, status_color, th, cv2.LINE_AA)
        if help_text:
            cv2.rectangle(canvas, (0, 0), (cw, int(bar * 0.9)), (0, 0, 0), -1)
            cv2.putText(canvas, help_text, (14, int(bar * 0.62)), cv2.FONT_HERSHEY_SIMPLEX,
                        fs * 0.75, (255, 255, 255), max(1, th - 1), cv2.LINE_AA)

        cv2.imshow(self.name, canvas)
        key = cv2.waitKey(1) & 0xFF
        if key == ord("v"):
            self.fullscreen = not self.fullscreen
            self._apply_mode()
        elif key == 27 and self.fullscreen:          # Esc
            self.fullscreen = False
            self._apply_mode()
        return key
