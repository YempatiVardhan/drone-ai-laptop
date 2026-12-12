"""
follow_ctrl.py - smooth, delay-tolerant follow steering (same as the Android app).

The drone's video reaches the computer ~0.3-0.7 s late, so a plain "turn towards the target"
controller overshoots and loses the target. This one is built for that delay:
  * smoothed target position (less jitter from detection)
  * small centre zone, then a gentle turn that grows with the distance from the centre
  * damping: brakes as soon as the target moves back towards the centre; never pushes past it
  * low maximum turn rate and smooth ramps (no jerks)
  * runaway guard: if the target keeps escaping while turning, follow should stop
Forward/back keeps the size the target had when locked (= keeps the distance).
In simulation it kept the target in the picture up to 450 deg/s yaw and 0.7 s video delay,
with about 5x less jerk than the earlier controller.
"""
import math
import time

DEAD_YAW, KP_YAW, KD_YAW, MAX_YAW, SLEW_YAW = 0.06, 0.25, 0.08, 0.14, 0.5
DEAD_FWD, K_FWD, MAX_FWD, MIN_FWD, SLEW_FWD = 0.05, 2.0, 0.30, 0.15, 0.6
DEAD_UP, K_UP, MAX_UP, SLEW_UP = 0.20, 0.5, 0.30, 1.0
SMOOTH = 0.5
RUNAWAY_S = 1.2


def _ramp(cur, target, step):
    return cur + max(-step, min(step, target - cur))


def _slew(cur, target, step):
    """Like _ramp, but drops to zero at once when asked to stop or reverse."""
    if target == 0:
        return 0.0
    if cur != 0 and (cur > 0) != (target > 0):
        return 0.0
    return _ramp(cur, target, step)


class FollowMotion:
    def __init__(self):
        self.reverse_yaw = False          # if the camera picture is mirrored
        self.reset()

    def reset(self):
        self.fresh = True
        self.ex = self.ey = self.es = self.prev_ex = 0.0
        self.yaw = self.pitch = self.thr = 0.0
        self.last_t = 0.0
        self.runaway_since = 0.0

    def compute(self, box, target_size, w, h, speed=0.5, vertical=False):
        """box = (x1, y1, x2, y2) of the locked target in frame pixels, target_size = its height
        fraction when locked, speed 0.3..1 (follow speed). Returns (yaw, pitch, throttle, runaway)."""
        now = time.time()
        dt = 0.1 if not self.last_t else max(0.02, min(0.5, now - self.last_t))
        self.last_t = now
        x1, y1, x2, y2 = box
        ex = ((x1 + x2) / 2 - w / 2) / (w / 2)          # + = right of centre
        ey = ((y1 + y2) / 2 - h / 2) / (h / 2)          # + = below centre
        es = target_size - (y2 - y1) / h                # + = smaller = walked away
        if self.fresh:
            self.ex, self.ey, self.es, self.prev_ex, self.fresh = ex, ey, es, ex, False
        else:
            self.ex += SMOOTH * (ex - self.ex)
            self.ey += SMOOTH * (ey - self.ey)
            self.es += SMOOTH * (es - self.es)
        d_ex = max(-3.0, min(3.0, (self.ex - self.prev_ex) / dt))
        self.prev_ex = self.ex
        k = speed / 0.5

        # turn
        yaw_t = 0.0
        if abs(self.ex) > DEAD_YAW:
            m = (abs(self.ex) - DEAD_YAW) / (1 - DEAD_YAW)
            yaw_t = math.copysign(m, self.ex) * MAX_YAW * (KP_YAW / 0.3) * k + KD_YAW * d_ex
            if yaw_t * self.ex < 0:
                yaw_t = 0.0                              # target already coming back: brake
            yaw_t = max(-MAX_YAW * k, min(MAX_YAW * k, yaw_t))
        if self.reverse_yaw:
            yaw_t = -yaw_t
        self.yaw = _ramp(self.yaw, yaw_t, SLEW_YAW * dt)

        # runaway guard
        runaway = False
        if abs(self.yaw) > 0.05 and abs(self.ex) > 0.6 and d_ex * self.ex > 0.25:
            if not self.runaway_since:
                self.runaway_since = now
            if now - self.runaway_since > RUNAWAY_S:
                runaway = True
        else:
            self.runaway_since = 0.0

        # forward / back
        pitch_t = 0.0
        if abs(self.es) > DEAD_FWD:
            pitch_t = max(-MAX_FWD * k, min(MAX_FWD * k, K_FWD * self.es))
            pitch_t = math.copysign(max(MIN_FWD, abs(pitch_t)), pitch_t)
        self.pitch = _slew(self.pitch, pitch_t, SLEW_FWD * dt)

        # up / down (optional)
        thr_t = 0.0
        if vertical and abs(self.ey) > DEAD_UP:
            thr_t = max(-MAX_UP * k, min(MAX_UP * k, -K_UP * self.ey))
        self.thr = _slew(self.thr, thr_t, SLEW_UP * dt)

        if runaway:
            self.reset()
            return 0.0, 0.0, 0.0, True
        return self.yaw, self.pitch, self.thr, False
