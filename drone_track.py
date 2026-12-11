"""
drone_track.py - multi-object tracking + click-to-lock "follow" on the drone feed.

Every object gets a persistent ID. LEFT-CLICK an object to lock on to it,
RIGHT-CLICK to unlock. While locked, the script calculates the steering the
drone would need (yaw / forward-back / up-down) to keep the target centred
and at the same size, and shows it on screen.

Flight commands are NOT sent yet (DRY RUN) - send_control() is a stub until
the drone's WiFi control protocol is decoded.

One-time setup (needs internet):
    python -m pip install lap

Run (on the drone's WiFi):
    set OPENCV_FFMPEG_CAPTURE_OPTIONS=rtsp_transport;udp
    python drone_track.py                    # track every object type
    python drone_track.py --person           # track only people

Keys: q = quit, s = snapshot, u = unlock
"""
import sys
import threading
import time

import cv2
import numpy as np
from ultralytics import YOLO

from display_utils import BigWindow

URL = "rtsp://192.168.1.1:7070/webcam"
ONLY_PEOPLE = "--person" in sys.argv
for a in sys.argv[1:]:
    if a.startswith("rtsp://") or a.startswith("http"):
        URL = a

CONF = 0.4
LOST_AFTER = 15          # frames without the target before we call it lost
DEADZONE = 0.12          # ignore small offsets (fraction of half-frame)
K_YAW, K_FWD, K_UP = 1.0, 3.0, 1.0   # steering gains (tune later)


# ---------- video reader that always gives the newest frame ----------
class LatestFrame:
    def __init__(self, url):
        self.cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG)
        self.cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        if not self.cap.isOpened():
            sys.exit(f"Could not open stream: {url}")
        self.frame, self.running = None, True
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while self.running:
            ok, f = self.cap.read()
            if ok:
                self.frame = f
            else:
                time.sleep(0.01)

    def read(self):
        return self.frame

    def stop(self):
        self.running = False
        self.cap.release()


# ---------- flight control (placeholder) ----------
def send_control(yaw, pitch, throttle):
    """yaw/pitch/throttle in -1..1.  DRY RUN: nothing is sent to the drone yet.
    Once the KY UFO UDP protocol is decoded, this will send the packet."""
    pass


def clamp(v, lo=-1.0, hi=1.0):
    return max(lo, min(hi, v))


def dz(v):
    return 0.0 if abs(v) < DEADZONE else v


# ---------- state shared with the mouse callback ----------
state = {"boxes": [], "target_id": None, "target_size": None, "lost": 0}


def on_mouse(event, x, y, flags, _):
    if event == cv2.EVENT_LBUTTONDOWN:
        # pick the smallest box under the click (handles overlapping boxes)
        hits = [b for b in state["boxes"] if b["x1"] <= x <= b["x2"] and b["y1"] <= y <= b["y2"]]
        if hits:
            b = min(hits, key=lambda b: (b["x2"] - b["x1"]) * (b["y2"] - b["y1"]))
            state["target_id"], state["target_size"], state["lost"] = b["id"], b["h_frac"], 0
            print(f"LOCKED on #{b['id']} ({b['name']})")
    elif event == cv2.EVENT_RBUTTONDOWN:
        state["target_id"] = None
        print("Unlocked")


WIN = None
HELP = "left-click lock   right-click / u unlock   s snapshot   v window/full screen   q quit"


def wait_screen(msg):
    """Keep the window responsive while there is no video yet."""
    img = np.zeros((352, 640, 3), dtype=np.uint8)
    key = WIN.show(img, msg, HELP)
    time.sleep(0.03)
    return key


def _click(event):
    return lambda x, y: on_mouse(event, x, y, 0, None)


def main():
    print("Loading YOLO model...")
    model = YOLO("yolo11n.pt")
    global WIN
    WIN = BigWindow("drone track", on_left_click=_click(cv2.EVENT_LBUTTONDOWN),
                    on_right_click=_click(cv2.EVENT_RBUTTONDOWN))
    wait_screen("Connecting to drone video...")
    print(f"Connecting to {URL} ...")
    stream = LatestFrame(URL)
    print("Stream opened, waiting for first frame...")
    fps, frames, t0 = 0.0, 0, time.time()
    start, got_first = time.time(), False

    while True:
        frame = stream.read()
        if frame is None:
            waited = time.time() - start
            if wait_screen(f"Waiting for video... {waited:.0f}s") == ord("q"):
                break
            if waited > 15 and int(waited) % 5 == 0:
                print("No video yet - is the laptop on the drone WiFi and the phone app closed?")
            continue
        if not got_first:
            got_first = True
            print("Video OK - first frame received. Running detection (first frame can take a few seconds)...")
        frame = frame.copy()
        H, W = frame.shape[:2]

        res = model.track(
            frame, persist=True, conf=CONF, verbose=False,
            tracker="bytetrack.yaml", classes=[0] if ONLY_PEOPLE else None,
        )[0]

        boxes = []
        if res.boxes is not None and res.boxes.id is not None:
            for xyxy, tid, cls in zip(res.boxes.xyxy.tolist(), res.boxes.id.int().tolist(), res.boxes.cls.int().tolist()):
                x1, y1, x2, y2 = map(int, xyxy)
                boxes.append(dict(id=tid, name=model.names[cls], x1=x1, y1=y1, x2=x2, y2=y2,
                                  h_frac=(y2 - y1) / H))
        state["boxes"] = boxes

        target = next((b for b in boxes if b["id"] == state["target_id"]), None)
        if state["target_id"] is not None:
            state["lost"] = 0 if target else state["lost"] + 1

        # draw all objects
        for b in boxes:
            locked = target is not None and b["id"] == target["id"]
            color = (0, 0, 255) if locked else (0, 200, 0)
            cv2.rectangle(frame, (b["x1"], b["y1"]), (b["x2"], b["y2"]), color, 3 if locked else 1)
            cv2.putText(frame, f"#{b['id']} {b['name']}", (b["x1"], max(15, b["y1"] - 5)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 2 if locked else 1)

        # steering for the locked target
        cv2.drawMarker(frame, (W // 2, H // 2), (255, 255, 255), cv2.MARKER_CROSS, 20, 1)
        status, yaw, pitch, thr = "No target (left-click an object)", 0.0, 0.0, 0.0
        if state["target_id"] is not None:
            if target:
                cx, cy = (target["x1"] + target["x2"]) / 2, (target["y1"] + target["y2"]) / 2
                ex = dz((cx - W / 2) / (W / 2))          # + = target is right of centre
                ey = dz((cy - H / 2) / (H / 2))          # + = target is below centre
                es = state["target_size"] - target["h_frac"]  # + = target got smaller (further)
                yaw, thr = clamp(K_YAW * ex), clamp(-K_UP * ey)
                pitch = clamp(K_FWD * es) if abs(es) > 0.04 else 0.0
                cv2.line(frame, (W // 2, H // 2), (int(cx), int(cy)), (0, 0, 255), 2)
                words = []
                if yaw: words.append(f"YAW {'RIGHT' if yaw > 0 else 'LEFT'} {abs(yaw):.2f}")
                if pitch: words.append(f"{'FORWARD' if pitch > 0 else 'BACK'} {abs(pitch):.2f}")
                if thr: words.append(f"{'UP' if thr > 0 else 'DOWN'} {abs(thr):.2f}")
                status = f"LOCKED #{target['id']} {target['name']}: " + (", ".join(words) or "HOLD")
            elif state["lost"] > LOST_AFTER:
                status = f"TARGET #{state['target_id']} LOST - hovering"
            else:
                status = f"Searching for #{state['target_id']}..."
        send_control(yaw, pitch, thr)   # dry run

        frames += 1
        if time.time() - t0 >= 1:
            fps, frames, t0 = frames / (time.time() - t0), 0, time.time()
        key = WIN.show(frame, f"{status}   [{fps:.0f} FPS]  - detection only, the remote flies", HELP)
        if key == ord("q"):
            break
        if key == ord("u"):
            state["target_id"] = None
        if key == ord("s"):
            cv2.imwrite(f"track_{int(time.time())}.jpg", frame)

    stream.stop()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
