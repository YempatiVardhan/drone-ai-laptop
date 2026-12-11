"""
gestures.py - arm-gesture flight commands with protection against strangers.

Gestures (seen by the drone camera, body-pose model yolo11n-pose.pt):
    ONE ARM UP     (hold 2 s)  -> no pilot yet: you become the PILOT and the drone follows you
                   (hold 1.5 s) -> pilot only: resume following
    BOTH ARMS UP   (hold 1.5 s) -> pilot only: stop following, hover
    ARMS OUT (T)   (hold 2 s)   -> pilot only: land   (both arms stretched out sideways)

Protection against accidental / other people's gestures:
    1. Gestures are OFF until switched on from the phone (or key g on the laptop).
    2. Only ONE pilot. After someone claims it, everyone else is ignored.
    3. To claim, you must be close to the drone (big in the picture) and hold the pose 2 s.
    4. Every gesture must be held steadily; a progress bar shows it filling up.
    5. 3 s pause after each accepted gesture.
    6. Pilot out of view for 10 s -> pilot released, drone hovers.
    7. There is NO takeoff gesture. The phone / laptop buttons always override gestures.
"""
import time

import numpy as np

NOSE, LS, RS, LE, RE, LW, RW, LH, RH = 0, 5, 6, 7, 8, 9, 10, 11, 12
KP_CONF = 0.4

HOLD = {"claim": 2.0, "follow": 1.5, "hover": 1.5, "land": 2.0}
COOLDOWN = 3.0
PILOT_TIMEOUT = 10.0
MIN_CLAIM_HEIGHT = 0.30      # person box must be >= 30% of the frame height to claim
LABEL = {"claim": "BECOME PILOT", "follow": "FOLLOW", "hover": "HOVER", "land": "LAND"}


def classify(k):
    """k: (17, 3) keypoints x, y, conf  ->  'one_up' | 'both_up' | 'arms_out' | None"""
    def ok(i):
        return k[i, 2] > KP_CONF

    if not (ok(LS) and ok(RS)):
        return None
    sh_y = (k[LS, 1] + k[RS, 1]) / 2
    sw = abs(k[LS, 0] - k[RS, 0]) + 1e-6           # shoulder width = body scale
    head_y = k[NOSE, 1] if ok(NOSE) else sh_y - 0.6 * sw

    def raised(w):
        return ok(w) and k[w, 1] < head_y - 0.1 * sw   # wrist clearly above the head

    l_up, r_up = raised(LW), raised(RW)
    if l_up and r_up:
        return "both_up"
    if l_up != r_up:
        other = RW if l_up else LW
        # the other arm must be clearly down (below the shoulders), not half-raised
        if not ok(other) or k[other, 1] > sh_y:
            return "one_up"
        return None

    if ok(LW) and ok(RW):
        # T-pose: both wrists far out to the sides at about shoulder height.
        # side = +1 when the person faces the camera (their left shoulder is on the
        # right of the picture), -1 from behind - so it works both ways.
        side = 1 if k[LS, 0] > k[RS, 0] else -1
        l_out = (k[LW, 0] - k[LS, 0]) * side > 0.9 * sw
        r_out = (k[RS, 0] - k[RW, 0]) * side > 0.9 * sw
        level = all(abs(k[w, 1] - sh_y) < 0.6 * sw for w in (LW, RW))
        elbows_out = all(not ok(e) or abs(k[e, 1] - sh_y) < 0.6 * sw for e in (LE, RE))
        if l_out and r_out and level and elbows_out:
            return "arms_out"
    return None


def iou(a, b):
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0, x2 - x1) * max(0, y2 - y1)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


class GestureController:
    def __init__(self, model_path="yolo11n-pose.pt"):
        self.model_path = model_path
        self.model = None
        self.enabled = False
        self.pilot_id = None
        self.pilot_seen = 0.0
        self.hold_key = None          # (command, person id)
        self.hold_start = 0.0
        self.cooldown_until = 0.0
        self.progress = 0.0
        self.poses = []

    def set_enabled(self, on):
        self.enabled = on
        if not on:
            self.release()
        elif self.model is None:
            from ultralytics import YOLO
            self.model = YOLO(self.model_path)

    def release(self):
        self.pilot_id = None
        self.hold_key = None
        self.progress = 0.0

    def status(self):
        if not self.enabled:
            return "gestures OFF"
        if self.pilot_id is None:
            s = "gestures ON - raise one arm 2 s to become pilot"
        else:
            s = f"pilot #{self.pilot_id}"
        if self.hold_key:
            s += f" | {LABEL[self.hold_key[0]]} {int(self.progress * 100)}%"
        return s

    def update(self, frame, tracked, frame_h):
        """tracked: list of dicts with id, name, x1, y1, x2, y2, h_frac (from the tracker).
        Returns a list of events: ('claim', id) ('follow', id) ('hover',) ('land',) ('pilot_lost',)"""
        events = []
        self.poses = []
        if not self.enabled or self.model is None:
            return events
        now = time.time()

        res = self.model(frame, conf=0.4, verbose=False)[0]
        people = [b for b in tracked if b["name"] == "person"]
        if res.keypoints is not None and res.boxes is not None and len(res.boxes):
            for box, kp in zip(res.boxes.xyxy.cpu().numpy(), res.keypoints.data.cpu().numpy()):
                best, best_iou = None, 0.4
                for b in people:
                    v = iou(box, (b["x1"], b["y1"], b["x2"], b["y2"]))
                    if v > best_iou:
                        best, best_iou = b, v
                self.poses.append(dict(box=box, kp=kp, g=classify(kp),
                                       id=best["id"] if best else None,
                                       h_frac=(box[3] - box[1]) / frame_h))

        wanted = None
        if self.pilot_id is not None:
            p = next((p for p in self.poses if p["id"] == self.pilot_id), None)
            if p:
                self.pilot_seen = now
                cmd = {"one_up": "follow", "both_up": "hover", "arms_out": "land"}.get(p["g"])
                if cmd:
                    wanted = (cmd, self.pilot_id)
            elif now - self.pilot_seen > PILOT_TIMEOUT:
                events.append(("pilot_lost",))
                self.release()
        else:
            cands = [p for p in self.poses
                     if p["g"] == "one_up" and p["id"] is not None and p["h_frac"] >= MIN_CLAIM_HEIGHT]
            if cands:
                p = max(cands, key=lambda p: p["h_frac"])
                wanted = ("claim", p["id"])

        if wanted is None or now < self.cooldown_until:
            self.hold_key, self.progress = None, 0.0
        elif wanted != self.hold_key:
            self.hold_key, self.hold_start, self.progress = wanted, now, 0.0
        else:
            self.progress = min(1.0, (now - self.hold_start) / HOLD[wanted[0]])
            if self.progress >= 1.0:
                cmd, pid = wanted
                if cmd == "claim":
                    self.pilot_id, self.pilot_seen = pid, now
                    events.append(("claim", pid))
                elif cmd == "follow":
                    events.append(("follow", pid))
                else:
                    events.append((cmd,))
                self.cooldown_until = now + COOLDOWN
                self.hold_key, self.progress = None, 0.0
        return events

    def draw(self, frame, cv2):
        """Pilot skeleton, PILOT tag and the hold progress bar."""
        if not self.enabled:
            return
        pairs = [(LS, RS), (LS, LE), (LE, LW), (RS, RE), (RE, RW), (LS, LH), (RS, RH), (LH, RH)]
        for p in self.poses:
            is_pilot = p["id"] is not None and p["id"] == self.pilot_id
            if not is_pilot and not (self.hold_key and self.hold_key[1] == p["id"]):
                continue
            k = p["kp"]
            color = (255, 0, 255) if is_pilot else (0, 255, 255)
            for a, b in pairs:
                if k[a, 2] > KP_CONF and k[b, 2] > KP_CONF:
                    cv2.line(frame, (int(k[a, 0]), int(k[a, 1])), (int(k[b, 0]), int(k[b, 1])), color, 2)
            x1, y1 = int(p["box"][0]), int(p["box"][1])
            if is_pilot:
                cv2.putText(frame, "PILOT", (x1, max(30, y1 - 22)), cv2.FONT_HERSHEY_SIMPLEX, 0.6, color, 2)
            if self.hold_key and self.hold_key[1] == p["id"]:
                w = int(p["box"][2] - p["box"][0])
                cv2.rectangle(frame, (x1, y1 + 4), (x1 + w, y1 + 16), (60, 60, 60), -1)
                cv2.rectangle(frame, (x1, y1 + 4), (x1 + int(w * self.progress), y1 + 16), (0, 255, 0), -1)
                cv2.putText(frame, LABEL[self.hold_key[0]], (x1, y1 + 32),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 0), 2)
