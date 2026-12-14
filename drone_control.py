"""
drone_control.py - fly the DW-M3 (KY UFO app) drone from Python over WiFi.

Protocol decoded from the KY UFO app (com.cooingdv.kyufo):
  * UDP to 192.168.1.1:7099
  * heartbeat  [0x01, 0x01]  every 1 s  -> drone replies; reply[0] = camera/board id
  * control    [0x03] + packet  every 50 ms while WiFi control is on
  * WiFi control off  [0x08, 0x01]
  * packet, "GL" boards (optical-flow / FLOW-UFO, 20 bytes):
        66 14 RR PP TT YY F1 F2 00*10 CS 99
  * packet, older "non-GL" boards (8 bytes):
        66 RR PP TT YY F CS 99
    RR roll, PP pitch, TT throttle, YY yaw : 1..255, 128 = centre
       roll  >128 = right,  pitch >128 = forward,
       throttle >128 = up,  yaw >128 = turn right
    CS = XOR of the bytes between the stick bytes and the checksum
  * Takeoff / land: one flag bit held for 1 s (the app's one-key button).
  * Lens switch: [0x06, 0x02] = second camera, [0x06, 0x01] = main camera
  * Not in the app (remote only): camera tilt, 360 flip, lights.

Usage:
    from drone_control import Drone
    d = Drone(); d.start()
    d.takeoff(); d.set_sticks(yaw=0.3); d.hover(); d.land(); d.stop()
"""
import socket
import threading
import time

DRONE_IP, DRONE_PORT = "192.168.1.1", 7099

# board ids (first byte of the heartbeat reply) that use the 8-byte packet
NO_GL_IDS = {5, 9, 12, 19, 20, 21, 23, 24, 31, 45, 51, 63, 64, 65, 66, 67, 72}

# max roll/pitch deflection per app speed setting (30% / 60% / 100%)
SPEED_HALF_LEN = {1: 45, 2: 60, 3: 127}


def _b(v):
    return max(1, min(255, int(round(v))))


class Drone:
    def __init__(self, ip=DRONE_IP, port=DRONE_PORT, speed=1, verbose=True):
        self.addr = (ip, port)
        self.speed = speed
        self.half_len = SPEED_HALF_LEN.get(speed, 45)
        self.lens_alt = False
        self.verbose = verbose
        self.on_log = None            # optional callback(msg): e.g. show refusals on the web page
        self.sock = None
        self.board_id = None          # filled from the drone's reply
        self.last_reply = 0.0         # time of the drone's last answer
        self.pairing = False          # True while pair() runs
        self.running = False
        self.control_on = False
        self.lock = threading.Lock()
        # stick values in -1..1
        self.roll = self.pitch = self.throttle = self.yaw = 0.0
        self.last_stick_update = time.time()
        self.stick_timeout = 0.6      # failsafe: centre sticks if not refreshed
        # one-shot flags (held for a duration then cleared)
        self._flags_until = {}
        self._flags_from = {}
        self.control_since = 0.0     # flags wait LEAD_IN s after taking control (the drone
        self.LEAD_IN = 0.6           # only reacts to a flag switching ON, not one set from the start)
        self.flying = False           # our own record: True after takeoff(), False after land()
        self.headless = False
        self.fixed_height = True      # altitude hold (the app always uses it on GL boards)

    # ---------------- connection ----------------
    def start(self, wait_reply=3.0):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.settimeout(0.5)
        self.running = True
        threading.Thread(target=self._recv_loop, daemon=True).start()
        threading.Thread(target=self._heartbeat_loop, daemon=True).start()
        t0 = time.time()
        while self.board_id is None and time.time() - t0 < wait_reply:
            time.sleep(0.05)
        if not self.connected:
            self._log("WARNING: no reply from drone on UDP 7099 (is the laptop on the drone WiFi?)")
        else:
            self._log(f"Drone replied, board id {self.board_id} -> "
                      f"{'8-byte' if self.short_packets else '20-byte'} control packets")
        return self.connected

    @property
    def short_packets(self):
        return self.board_id in NO_GL_IDS

    def enable_control(self):
        """Take over flight control from the phone-app path (like the app's control switch)."""
        if not self.control_on:
            self.hover()
            self.control_since = time.time()
            self.control_on = True
            threading.Thread(target=self._control_loop, daemon=True).start()
            self._log("WiFi control ON")

    def disable_control(self):
        if self.control_on:
            self.control_on = False
            time.sleep(0.1)
            self._send(bytes([0x08, 0x01]))
            self._log("WiFi control OFF")

    def stop(self):
        self.disable_control()
        self.running = False
        time.sleep(0.2)
        if self.sock:
            self.sock.close()

    # ---------------- commands ----------------
    def set_sticks(self, roll=0.0, pitch=0.0, throttle=0.0, yaw=0.0, full_range=False):
        """All in -1..1. roll+ = right, pitch+ = forward, throttle+ = up, yaw+ = turn right.
        full_range=True ignores the speed setting for roll/pitch (used by follow mode,
        so forward/back is strong enough to get past the drone's stick dead zone)."""
        with self.lock:
            self.roll, self.pitch = roll, pitch
            self.throttle, self.yaw = throttle, yaw
            self.full_range = full_range
            self.last_stick_update = time.time()

    def hover(self):
        self.set_sticks(0, 0, 0, 0)

    # NOTE: on GL boards takeoff and land are the SAME bit (a one-key toggle),
    # exactly like the app's single takeoff/land button. We track the state so
    # "land" can never be sent while on the ground (which would take off).
    @property
    def connected(self):
        """The drone answered in the last 3 s (commands are reaching it)."""
        return time.time() - self.last_reply < 3.0

    def takeoff(self):
        """Takes control if needed and sends the one-key takeoff. Returns True if sent."""
        if self._busy("fast_fly") or self._busy("fast_drop"):
            return False
        if not self.connected:
            self._log("no drone connection - takeoff not sent (laptop on FLOW-UFO?)"); return False
        if self.flying:
            self._log("already flying according to the app - use 'fix status' if it is on the ground")
            return False
        self.enable_control()
        self.hover(); self._pulse("fast_fly", 1.0); self.flying = True; self._log("TAKEOFF")
        return True

    def land(self):
        if self._busy("fast_fly") or self._busy("fast_drop"):
            return
        if not self.connected:
            self._log("no drone connection - land not sent"); return False
        if not self.flying:
            self._log("not flying according to the app - land ignored ('fix status' if it is flying)")
            return False
        self.hover(); self._pulse("fast_drop", 1.0); self.flying = False; self._log("LAND")
        return True

    def reset_flying(self, now_flying):
        """Correct the app's flying/landed state when it is wrong."""
        self.flying = now_flying
        self._log("marked as " + ("flying" if now_flying else "on the ground"))

    def pair(self):
        """Pair the drone with the laptop like the physical remote does (throttle full up, then
        full down). Use when the drone's lights keep blinking. Ground only - motors stay off."""
        if self.flying:
            self._log("pair only on the ground"); return False
        if not self.connected:
            self._log("no drone connection - laptop on FLOW-UFO?"); return False
        if self.pairing:
            return False
        self.pairing = True
        self.enable_control()

        def run():
            try:
                self._log("pairing... watch the drone's lights")
                time.sleep(self.LEAD_IN + 0.1)
                for thr in (1.0, -1.0):          # full up, then full down, 1.2 s each
                    end = time.time() + 1.2
                    while time.time() < end:
                        self.set_sticks(throttle=thr)
                        time.sleep(0.04)
                self.hover()
                self._log("pairing sent - the lights should now be steady")
            finally:
                self.pairing = False
        threading.Thread(target=run, daemon=True).start()
        return True

    def emergency_stop(self):
        """Cuts the motors - the drone will DROP. Only for real emergencies."""
        self.hover(); self._pulse("estop", 1.0); self.flying = False; self._log("EMERGENCY STOP")

    def set_speed(self, level):
        """1 = 30%, 2 = 60%, 3 = 100% (like the app's speed button)."""
        if level in SPEED_HALF_LEN:
            self.speed, self.half_len = level, SPEED_HALF_LEN[level]
            self._log(f"speed {level} ({[30, 60, 100][level - 1]}%)")

    def toggle_headless(self):
        self.headless = not self.headless
        self._log("headless " + ("ON" if self.headless else "OFF"))
        return self.headless

    def switch_lens(self):
        """Front <-> second camera. The video stream may pause ~1 s while it switches."""
        self.lens_alt = not self.lens_alt
        self._send(bytes([0x06, 0x02 if self.lens_alt else 0x01]))
        self._log("lens " + ("2" if self.lens_alt else "1"))
        return self.lens_alt

    def _busy(self, name):
        # a takeoff/land pulse is still being sent; ignore repeated key presses
        return self._flags_until.get(name, 0) > time.time()

    def calibrate(self):
        """Gyro calibration - drone must be flat and still on the ground."""
        self._pulse("gyro", 2.0); self._log("GYRO CALIBRATION")

    # ---------------- internals ----------------
    def _pulse(self, name, seconds):
        with self.lock:
            start = max(time.time(), self.control_since + self.LEAD_IN)
            self._flags_from[name] = start
            self._flags_until[name] = start + seconds

    def _flag(self, name):
        now = time.time()
        return self._flags_from.get(name, 0) <= now < self._flags_until.get(name, 0)

    def _build_packet(self):
        with self.lock:
            stale = time.time() - self.last_stick_update > self.stick_timeout
            r, p, t, y = (0, 0, 0, 0) if stale else (self.roll, self.pitch, self.throttle, self.yaw)
            span = 127 if getattr(self, "full_range", False) else self.half_len
        R = _b(128 + max(-1, min(1, r)) * span)
        P = _b(128 + max(-1, min(1, p)) * span)
        T = _b(128 + max(-1, min(1, t)) * 127)
        Y = _b(128 + max(-1, min(1, y)) * 127)
        fly, drop, estop, gyro = (self._flag(n) for n in ("fast_fly", "fast_drop", "estop", "gyro"))

        if self.short_packets:
            f = (1 if fly else 0) | (2 if drop else 0) | (4 if estop else 0) | \
                (16 if self.headless else 0) | (128 if gyro else 0)
            cs = R ^ P ^ T ^ Y ^ f
            pkt = bytes([0x66, R, P, T, Y, f, cs & 0xFF, 0x99])
        else:
            f1 = (1 if (fly or drop) else 0) | (2 if estop else 0) | (4 if gyro else 0)
            f2 = (1 if self.headless else 0) | (2 if self.fixed_height else 0)
            cs = R ^ P ^ T ^ Y ^ f1 ^ f2
            pkt = bytes([0x66, 0x14, R, P, T, Y, f1, f2] + [0] * 10 + [cs & 0xFF, 0x99])
        return bytes([0x03]) + pkt

    def _control_loop(self):
        while self.running and self.control_on:
            self._send(self._build_packet())
            time.sleep(0.05)

    def _heartbeat_loop(self):
        while self.running:
            self._send(bytes([0x01, 0x01]))
            time.sleep(1.0)

    def _recv_loop(self):
        while self.running:
            try:
                data, _ = self.sock.recvfrom(1024)
            except (socket.timeout, OSError):
                continue
            if data:
                self.last_reply = time.time()
                if self.board_id is None and data[0] != 0x66:
                    self.board_id = data[0]

    def _send(self, data):
        try:
            self.sock.sendto(data, self.addr)
        except OSError:
            pass

    def _log(self, msg):
        if self.on_log is not None:
            self.on_log(msg)
        elif self.verbose:
            print(f"[drone] {msg}")
