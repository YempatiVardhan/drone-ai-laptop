"""
drone_follow.py - lock on to a person/object and make the DW-M3 drone follow it.

Needs drone_control.py and yolo11n.pt in the same folder.
Laptop on the drone's FLOW-UFO WiFi, KY UFO app closed.

    set OPENCV_FFMPEG_CAPTURE_OPTIONS=rtsp_transport;udp
    python drone_follow.py --person

KEYS (click the video window first so it has keyboard focus)
    t       takeoff
    l       land
    f       FOLLOW on/off (only moves the drone while a target is locked)
    space   stop following + hover
    x       EMERGENCY STOP - cuts the motors, the drone drops
    q       land and quit
    s       snapshot
MOUSE
    left-click   lock on to an object
    right-click  unlock (drone hovers)

Safety built in:
    * the drone only moves when FOLLOW is on AND a target is locked
    * target lost / video frozen  -> sticks centred (drone hovers in place)
    * if this script stops sending, the drone centres its sticks within 0.6 s
    * smooth, delay-tolerant steering from follow_ctrl.py (FOLLOW_SPEED below; --reverse flips turning)
"""
import sys
import threading
import time

import cv2
import numpy as np
from ultralytics import YOLO

from drone_control import Drone
from follow_ctrl import FollowMotion

URL = "rtsp://192.168.1.1:7070/webcam"
ONLY_PEOPLE = "--person" in sys.argv
VERTICAL = "--vertical" in sys.argv     # also move up/down to keep target centred
FOLLOW_SPEED = 0.5                      # 0.3 .. 1.0
FM = FollowMotion()
FM.reverse_yaw = "--reverse" in sys.argv  # if the drone turns away from the target
for a in sys.argv[1:]:
    if a.startswith("rtsp://") or a.startswith("http"):
        URL = a

CONF = 0.4
LOST_AFTER = 15
DEADZONE = 0.12
FREEZE_SEC = 0.7                            # no new video for this long -> hover


class LatestFrame:
    def __init__(self, url):
        self.cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG)
        self.cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        if not self.cap.isOpened():
            sys.exit(f"Could not open stream: {url}")
        self.frame, self.t, self.running = None, 0.0, True
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while self.running:
            ok, f = self.cap.read()
            if ok:
                self.frame, self.t = f, time.time()
            else:
                time.sleep(0.01)

    def stop(self):
        self.running = False
        self.cap.release()


def clamp(v, m):
    return max(-m, min(m, v))


def dz(v):
    return 0.0 if abs(v) < DEADZONE else v


state = {"boxes": [], "target_id": None, "target_size": None, "lost": 0}


def on_mouse(event, x, y, flags, _):
    if event == cv2.EVENT_LBUTTONDOWN:
        hits = [b for b in state["boxes"] if b["x1"] <= x <= b["x2"] and b["y1"] <= y <= b["y2"]]
        if hits:
            b = min(hits, key=lambda b: (b["x2"] - b["x1"]) * (b["y2"] - b["y1"]))
            state["target_id"], state["target_size"], state["lost"] = b["id"], b["h_frac"], 0
            print(f"LOCKED on #{b['id']} ({b['name']})")
    elif event == cv2.EVENT_RBUTTONDOWN:
        state["target_id"] = None
        print("Unlocked")


def wait_screen(msg):
    img = np.zeros((352, 640, 3), dtype=np.uint8)
    cv2.putText(img, msg, (20, 176), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1)
    cv2.imshow("drone follow", img)
    return cv2.waitKey(30) & 0xFF


def main():
    print("Loading YOLO model...")
    model = YOLO("yolo11n.pt")
    cv2.namedWindow("drone follow")
    cv2.setMouseCallback("drone follow", on_mouse)

    wait_screen("Connecting to drone...")
    drone = Drone(speed=1)
    if not drone.start():
        print("No reply from drone control port - check WiFi / close the phone app.")
    drone.enable_control()

    wait_screen("Connecting to video...")
    stream = LatestFrame(URL)
    follow = False
    fps, frames, t0 = 0.0, 0, time.time()

    try:
        while True:
            frame = stream.frame
            if frame is None:
                drone.hover()
                if wait_screen("Waiting for video...") == ord("q"):
                    break
                continue
            frame = frame.copy()
            H, W = frame.shape[:2]
            frozen = time.time() - stream.t > FREEZE_SEC

            res = model.track(frame, persist=True, conf=CONF, verbose=False,
                              tracker="bytetrack.yaml", classes=[0] if ONLY_PEOPLE else None)[0]
            boxes = []
            if res.boxes is not None and res.boxes.id is not None:
                for xyxy, tid, cls in zip(res.boxes.xyxy.tolist(), res.boxes.id.int().tolist(),
                                          res.boxes.cls.int().tolist()):
                    x1, y1, x2, y2 = map(int, xyxy)
                    boxes.append(dict(id=tid, name=model.names[cls], x1=x1, y1=y1, x2=x2, y2=y2,
                                      h_frac=(y2 - y1) / H))
            state["boxes"] = boxes
            target = next((b for b in boxes if b["id"] == state["target_id"]), None)
            if state["target_id"] is not None:
                state["lost"] = 0 if target else state["lost"] + 1

            for b in boxes:
                locked = target is not None and b["id"] == target["id"]
                color = (0, 0, 255) if locked else (0, 200, 0)
                cv2.rectangle(frame, (b["x1"], b["y1"]), (b["x2"], b["y2"]), color, 3 if locked else 1)
                cv2.putText(frame, f"#{b['id']} {b['name']}", (b["x1"], max(15, b["y1"] - 5)),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 2 if locked else 1)
            cv2.drawMarker(frame, (W // 2, H // 2), (255, 255, 255), cv2.MARKER_CROSS, 20, 1)

            yaw = pitch = thr = 0.0
            if target:
                cx, cy = (target["x1"] + target["x2"]) / 2, (target["y1"] + target["y2"]) / 2
                cv2.line(frame, (W // 2, H // 2), (int(cx), int(cy)), (0, 0, 255), 2)
            if follow and target and not frozen:
                yaw, pitch, thr, runaway = FM.compute(
                    (target["x1"], target["y1"], target["x2"], target["y2"]),
                    state["target_size"], W, H, FOLLOW_SPEED, VERTICAL)
                if runaway:
                    follow = False
                    print("target keeps escaping - follow stopped (try --reverse if it turns the wrong way)")
            else:
                FM.reset()

            if follow and target and not frozen:
                drone.set_sticks(pitch=pitch, throttle=thr, yaw=yaw, full_range=True)
                mode = f"FOLLOWING #{target['id']}  yaw {yaw:+.2f} fwd {pitch:+.2f} up {thr:+.2f}"
                mcolor = (0, 0, 255)
            else:
                drone.hover()
                if frozen:
                    mode = "VIDEO FROZEN - hovering"
                elif follow and state["target_id"] is not None:
                    mode = f"TARGET #{state['target_id']} LOST - hovering"
                elif follow:
                    mode = "FOLLOW ON - click a target"
                elif target:
                    mode = f"LOCKED #{target['id']} (press f to follow)"
                else:
                    mode = "HOVER (click target, f = follow)"
                mcolor = (0, 200, 255)

            frames += 1
            if time.time() - t0 >= 1:
                fps, frames, t0 = frames / (time.time() - t0), 0, time.time()
            cv2.rectangle(frame, (0, H - 28), (W, H), (0, 0, 0), -1)
            cv2.putText(frame, f"{mode}  [{fps:.0f} FPS]", (6, H - 9),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.45, mcolor, 1)
            cv2.putText(frame, "t takeoff  l land  f follow  space hover  x E-STOP  q quit",
                        (6, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (255, 255, 255), 1)
            cv2.imshow("drone follow", frame)

            key = cv2.waitKey(1) & 0xFF
            if key == ord("q"):
                break
            elif key == ord("t"):
                drone.takeoff()
            elif key == ord("l"):
                follow = False
                drone.land()
            elif key == ord("f"):
                follow = not follow
                print("FOLLOW", "ON" if follow else "OFF")
            elif key == ord(" "):
                follow = False
                drone.hover()
                print("HOVER")
            elif key == ord("x"):
                follow = False
                drone.emergency_stop()
            elif key == ord("s"):
                cv2.imwrite(f"follow_{int(time.time())}.jpg", frame)
    finally:
        print("Landing and shutting down...")
        drone.land()
        time.sleep(1.5)
        drone.stop()
        stream.stop()
        cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
