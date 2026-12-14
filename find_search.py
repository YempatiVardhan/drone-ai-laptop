"""
find_search.py - Find Person: the drone searches the room for one known person.

Pick a name and press Find. The drone then, on its own:
  1. Scan     turns about 30 deg, waits for the late video to settle, looks; repeats for a full turn
  2. Approach (off by default) a person whose face is too small to judge: turn to them, fly slowly closer
  3. Verify   a person whose face is big enough: hover until faces.py confirms or rules them out
  4. Forward  after a full turn with no match: a short move forward, then scan again (a few rounds)
  5. Found    lock onto the person and follow them; lost for a while -> search for them again
Stops at the time limit or after the last round (hover, and land only with auto-land on).
Emergency stop, Land, Hover, the joysticks, Unlock and locking something else stop it at once.

This file only decides; it never talks to the drone. drone_web.py calls tick() every video
frame with what the camera sees and does what it answers (or only shows it, in Dry run).

Limits it is built for: 640x352 video arriving 0.3-0.7 s late, a drone that drifts indoors and
has no obstacle sensors, no heading and no battery reading. So every turn is timed, not
measured (measure turn_rate_dps once, see README), every stick is capped by max_speed, and
time limits stand in for the battery.

    python find_search.py      self-test (no drone, camera or models needed)
"""
import json
import math
import os
import time

# key: (default, min, max, step). Every number is adjustable from the page; 0/1 = off/on.
SETTINGS = {
    "turn_step_deg": (30, 10, 90, 5),           # one scan step
    "turn_rate_dps": (90, 20, 360, 5),          # how fast it turns at turn_speed: measure it (Test turn)
    "turn_speed": (0.3, 0.1, 0.6, 0.05),        # turn stick while scanning (still capped by max_speed)
    "settle_sec": (1.2, 0.3, 4.0, 0.1),         # wait after a turn: the video is up to 0.7 s late
    "look_sec": (1.5, 0.3, 5.0, 0.1),           # then look for this long before the next turn
    "approach": (0, 0, 1, 1),                   # fly towards people whose face is too small (off: just note them)
    "approach_speed": (0.2, 0.1, 0.4, 0.05),    # forward stick while approaching
    "approach_turn_speed": (0.15, 0.05, 0.4, 0.05),
    "approach_max_sec": (3.0, 0.5, 8.0, 0.5),   # longest single approach
    "approach_stop_frac": (0.6, 0.3, 0.9, 0.05),  # stop once the person fills this share of the picture height
    "verify_sec": (2.5, 0.5, 6.0, 0.5),         # longest hover to confirm or rule out one person
    "forward_sec": (1.0, 0.0, 4.0, 0.5),        # move after a full turn without a match (0 = never move)
    "forward_speed": (0.2, 0.1, 0.4, 0.05),
    "rounds": (3, 1, 6, 1),                     # full turns before giving up
    "time_limit_sec": (120, 20, 600, 10),       # the whole Find, following included (no battery reading)
    "lost_sec": (3.0, 1.0, 15.0, 0.5),          # found person out of sight this long -> search again
    "max_speed": (0.3, 0.1, 0.5, 0.05),         # cap on every stick Find sends (0.3 = 30 %)
    "auto_land": (0, 0, 1, 1),                  # land at the time limit / last round instead of hovering
    "min_face_px": (24, 12, 80, 2),             # smaller faces are "too small", never "not a match"
    # face similarity needed for a match (faces.py); setx DRONE_FACE_MATCH changes the default
    "match_threshold": (min(0.60, max(0.30, float(os.environ.get("DRONE_FACE_MATCH") or 0.40))),
                        0.30, 0.60, 0.01),
    "confirm_hits": (2, 1, 6, 1),               # matches over several frames before a name counts
}
BOOL_SETTINGS = {"approach", "auto_land"}
INT_SETTINGS = {"turn_step_deg", "rounds", "time_limit_sec", "min_face_px", "confirm_hits"}

FRESH_SEC = 1.0          # a face seen this recently still counts as "seen"
MISSING_SEC = 1.0        # a candidate out of the picture this long is given up
CENTRED = 0.25           # approach flies forward only when the person is this close to the centre
ACTIVE = {"scanning", "approaching", "verifying", "found", "test_turn"}


def clean_settings(values, base=None):
    """Settings clamped to their ranges; unknown keys and bad values are dropped."""
    out = dict(base) if base else {k: v[0] for k, v in SETTINGS.items()}
    for key, raw in (values or {}).items():
        if key not in SETTINGS:
            continue
        try:
            v = float(raw)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(v):
            continue
        _, lo, hi, _ = SETTINGS[key]
        v = max(lo, min(hi, v))
        out[key] = int(round(v)) if key in INT_SETTINGS or key in BOOL_SETTINGS else round(v, 3)
    return out


def load_settings(path):
    try:
        with open(path, encoding="utf-8") as f:
            return clean_settings(json.load(f))
    except (OSError, ValueError):
        return clean_settings({})


def save_settings(path, values):
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(values, f, indent=1)
    except OSError:
        pass


def settings_spec(values):
    """For the page: every setting with its value and range."""
    return {k: dict(value=values[k], min=lo, max=hi, step=step, bool=k in BOOL_SETTINGS)
            for k, (_, lo, hi, step) in SETTINGS.items()}


def _clamp(v, m):
    return max(-m, min(m, v))


class Move:
    """What the drone should do this frame. kind: hover | move | follow."""
    __slots__ = ("kind", "yaw", "pitch", "throttle")

    def __init__(self, kind="hover", yaw=0.0, pitch=0.0, throttle=0.0):
        self.kind, self.yaw, self.pitch, self.throttle = kind, yaw, pitch, throttle

    def __repr__(self):
        return f"Move({self.kind} yaw={self.yaw:+.2f} pitch={self.pitch:+.2f})"


HOVER = Move()


class FindSearch:
    """One Find at a time. start() -> tick() every frame -> stop() or it ends by itself.
    Events (state changes, scores, verdicts) collect in self.events for the caller to log."""

    def __init__(self, settings=None):
        self.s = clean_settings(settings or {})
        self.events = []
        self._reset("idle", None)

    # ------------------------------------------------------------ control
    def _reset(self, state, name):
        self.state, self.name = state, name
        self.phase, self.phase_end = "look", 0.0
        self.step = self.round = 0
        self.t0 = 0.0
        self.candidate = None            # track id being approached / verified
        self.cand_seen = 0.0
        self.cand_until = 0.0
        self.tracks = {}                 # track id -> hits, misses, clear_at, small_at, score
        self.rejected = set()            # clearly not them
        self.tried = set()               # looked at, could not tell: don't chase them again
        self.noted_small = set()
        self.lost_since = None
        self.found_id = None
        self.found_at = 0.0
        self.result = None               # why it ended: found is not an end; timed_out / gave_up / stopped
        self.message = ""

    @property
    def active(self):
        return self.state in ACTIVE

    @property
    def steps_per_round(self):
        return max(1, math.ceil(360.0 / self.s["turn_step_deg"] - 1e-6))

    def start(self, name, now):
        self._reset("scanning", name)
        self.t0 = now
        self.round = 1
        self._phase("look", now)
        self._event(f"searching for {name}: {self.steps_per_round} steps of {self.s['turn_step_deg']} deg, "
                    f"{self.s['rounds']} rounds, {self.s['time_limit_sec']} s at most")

    def start_test_turn(self, now):
        """One scan step only, to measure turn_rate_dps (count steps for a full turn)."""
        self._reset("test_turn", None)
        self.t0 = now
        self._phase("turn", now)
        self._event(f"test turn: {self.s['turn_step_deg']} deg at {self.s['turn_rate_dps']} deg/s "
                    f"= {self._turn_sec():.2f} s")

    def stop(self, why, now=None):
        if self.active:
            self._event(f"find stopped - {why}")
            self.state, self.result = "stopped", "stopped"

    def expire(self, now):
        """Ends the Find at its time limit. Also called while there is no video, when tick() isn't."""
        if self.active and self.state != "test_turn" and now - self.t0 > self.s["time_limit_sec"]:
            self._end("timed_out", f"time limit {self.s['time_limit_sec']} s reached - "
                      + ("landing" if self.s["auto_land"] else "hovering"))
            return True
        return False

    def _end(self, result, text):
        self.state, self.result = result, result
        self._event(text)

    def _event(self, text):
        self.message = text
        self.events.append(text)

    def take_events(self):
        ev, self.events = self.events, []
        return ev

    def _turn_sec(self):
        return self.s["turn_step_deg"] / max(1e-3, self.s["turn_rate_dps"])

    def _phase(self, phase, now):
        self.phase = phase
        self.phase_end = now + {"look": self.s["look_sec"], "turn": self._turn_sec(),
                                "settle": self.s["settle_sec"], "forward": self.s["forward_sec"]}[phase]

    def _back_to_scan(self, now, why=""):
        if why:
            self._event(why)
        self.state, self.candidate = "scanning", None
        self._phase("settle", now)

    # ------------------------------------------------------------ the decision, every frame
    def tick(self, now, W, H, people, observations, target_visible):
        """people: [{id, x1, y1, x2, y2, h_frac, who}] person boxes, who = confirmed name or None.
        observations: [(track id, small, name, target score)] face checks made this frame.
        target_visible: the locked (found) person is in the picture.
        Returns a Move. Ended or stopped -> HOVER."""
        if not self.active:
            return HOVER
        s = self.s
        moving = self.state == "scanning" and self.phase in ("turn", "settle", "forward")

        if self.state == "test_turn":
            if now >= self.phase_end:
                self._end("idle", "test turn done - count the steps a full turn takes, then set the turn rate")
                return HOVER
            return Move("move", yaw=_clamp(s["turn_speed"], s["max_speed"]))

        if self.expire(now):
            return HOVER

        # face checks: blurry ones while turning would wrongly rule people out, so skip them
        if not moving:
            for tid, small, name, score in observations:
                if tid is None:
                    continue
                t = self.tracks.setdefault(tid, dict(hits=0, misses=0, clear_at=-1e9, small_at=-1e9,
                                                         score=0.0))
                if small:
                    t["small_at"] = now
                    continue
                t["clear_at"], t["score"] = now, score
                if name == self.name:
                    t["hits"] += 1
                else:
                    t["misses"] += 1
                    if (tid not in self.rejected and t["misses"] >= max(2, s["confirm_hits"] + 1)
                            and t["misses"] > t["hits"]):
                        self.rejected.add(tid)
                        self._event(f"#{tid} is not {self.name} (score {score:.2f}) - ignoring them")

        found = next((p for p in people if p.get("who") == self.name), None)
        if found and self.state != "found":
            self.state, self.found_id, self.found_at = "found", found["id"], now
            self.lost_since, self.candidate = None, None
            self._event(f"FOUND {self.name} (#{found['id']}, score {self.tracks.get(found['id'], {}).get('score', 0):.2f})"
                        " - locked on, following")
            return Move("follow")

        if self.state == "found":
            if target_visible:
                self.lost_since = None
                return Move("follow")
            self.lost_since = self.lost_since or now
            if now - self.lost_since > s["lost_sec"]:
                self.state, self.round, self.step, self.found_id = "scanning", 1, 0, None
                self._phase("look", now)
                self._event(f"lost {self.name} for {s['lost_sec']:g} s - searching again")
                return HOVER
            return Move("follow")         # the follow controller hovers while the target is out of view

        by_id = {p["id"]: p for p in people}
        fresh = lambda tid, key: now - self.tracks.get(tid, {}).get(key, -99) < FRESH_SEC
        open_people = [p for p in people if p["id"] not in self.rejected and p["id"] not in self.tried]

        if self.state == "verifying":
            p = by_id.get(self.candidate)
            if self.candidate in self.rejected:
                self._back_to_scan(now)
                return HOVER
            if p is not None:
                self.cand_seen = now
            elif now - self.cand_seen > MISSING_SEC:
                self.tried.add(self.candidate)
                self._back_to_scan(now, f"#{self.candidate} went out of view - scanning on")
                return HOVER
            if now > self.cand_until:
                self.tried.add(self.candidate)
                self._back_to_scan(now, f"could not tell whether #{self.candidate} is {self.name} - scanning on")
            return HOVER

        if self.state == "approaching":
            p = by_id.get(self.candidate)
            if p is None:
                if now - self.cand_seen > MISSING_SEC:
                    self.tried.add(self.candidate)
                    self._back_to_scan(now, f"#{self.candidate} went out of view - scanning on")
                return HOVER
            self.cand_seen = now
            if fresh(p["id"], "clear_at"):
                self.state, self.cand_until = "verifying", now + s["verify_sec"]
                self._event(f"#{p['id']}: face big enough now - checking")
                return HOVER
            if p["h_frac"] >= s["approach_stop_frac"] or now > self.cand_until:
                self.tried.add(p["id"])
                self._back_to_scan(now, f"#{p['id']}: still can't see the face well enough - scanning on")
                return HOVER
            ex = ((p["x1"] + p["x2"]) / 2 - W / 2) / (W / 2)
            cap = s["max_speed"]
            yaw = _clamp(ex * 2 * s["approach_turn_speed"], min(cap, s["approach_turn_speed"]))
            pitch = min(cap, s["approach_speed"]) if abs(ex) < CENTRED else 0.0
            return Move("move", yaw=yaw, pitch=pitch)

        # ---- scanning
        if self.phase == "look":
            clear = [p for p in open_people if fresh(p["id"], "clear_at")]
            if clear:
                p = max(clear, key=lambda b: b["h_frac"])
                self.state, self.candidate = "verifying", p["id"]
                self.cand_seen, self.cand_until = now, now + s["verify_sec"]
                self._event(f"#{p['id']}: face visible - checking if it is {self.name}")
                return HOVER
            # no usable face yet; flying closer only helps people who are not close already
            unclear = [p for p in open_people if not fresh(p["id"], "clear_at")]
            closer = [p for p in unclear if p["h_frac"] < s["approach_stop_frac"]]
            if closer and s["approach"]:
                p = max(closer, key=lambda b: b["h_frac"])
                self.state, self.candidate = "approaching", p["id"]
                self.cand_seen, self.cand_until = now, now + s["approach_max_sec"]
                self._event(f"#{p['id']}: face too small - flying slowly closer")
                return HOVER
            for p in unclear:
                if p["id"] not in self.noted_small and fresh(p["id"], "small_at"):
                    self.noted_small.add(p["id"])
                    self._event(f"#{p['id']}: face too small to tell"
                                + ("" if s["approach"] else " (Approach is off)"))

        if now < self.phase_end:
            cap = s["max_speed"]
            if self.phase == "turn":
                return Move("move", yaw=_clamp(s["turn_speed"], cap))
            if self.phase == "forward":
                return Move("move", pitch=min(cap, s["forward_speed"]))
            return HOVER

        # phase finished: next one
        if self.phase == "look":
            if self.step >= self.steps_per_round:
                if self.round >= s["rounds"]:
                    self._end("gave_up", f"no sign of {self.name} after {s['rounds']} rounds - "
                              + ("landing" if s["auto_land"] else "hovering"))
                    return HOVER
                if s["forward_sec"] > 0:
                    self._phase("forward", now)
                    self._event(f"round {self.round} done - moving forward a little")
                else:
                    self._next_round(now)
            else:
                self._phase("turn", now)
        elif self.phase == "turn":
            self.step += 1
            self._phase("settle", now)
        elif self.phase == "settle":
            self._phase("look", now)
        elif self.phase == "forward":
            self._next_round(now)
        return HOVER

    def _next_round(self, now):
        self.round += 1
        self.step = 0
        self.tried.clear()                # from a new spot, people deserve a second look
        self._phase("settle", now)
        self._event(f"round {self.round} of {self.s['rounds']}")

    # ------------------------------------------------------------ for the page and the video
    def info(self, now):
        left = max(0, self.s["time_limit_sec"] - (now - self.t0)) if self.active else 0
        return dict(state=self.state, phase=self.phase if self.state == "scanning" else "",
                    name=self.name or "", step=self.step, steps=self.steps_per_round,
                    round=self.round, rounds=self.s["rounds"], left_sec=round(left),
                    candidate=self.candidate, found_at=self.found_at, result=self.result or "",
                    message=self.message)

    def label(self, now):
        """One line for the video."""
        i = self.info(now)
        if self.state == "scanning":
            return (f"FIND {i['name']}: {self.phase.upper()} step {i['step']}/{i['steps']} "
                    f"round {i['round']}/{i['rounds']}  {i['left_sec']} s left")
        if self.state in ("approaching", "verifying"):
            return f"FIND {i['name']}: {self.state.upper()} #{self.candidate}  {i['left_sec']} s left"
        if self.state == "found":
            return f"FOUND {i['name']}" + ("  (lost - looking)" if self.lost_since else "")
        if self.state == "test_turn":
            return "TEST TURN"
        return ""


class SearchLog:
    """Every state change, match score and command of a Find, one file per Find, in drone_media."""

    def __init__(self, folder):
        self.folder, self.f, self.last_cmd, self.last_cmd_t = folder, None, None, 0.0

    def open(self, name):
        self.close()
        try:
            os.makedirs(self.folder, exist_ok=True)
            safe = "".join(ch if ch.isalnum() else "_" for ch in (name or "test"))[:30]
            self.f = open(os.path.join(self.folder, time.strftime(f"find_%Y%m%d_%H%M%S_{safe}.log")),
                          "a", encoding="utf-8")
        except OSError:
            self.f = None

    def write(self, text):
        if self.f:
            self.f.write(time.strftime("%H:%M:%S ") + f"{time.time() % 1:.2f}"[1:] + " " + text + "\n")
            self.f.flush()

    def command(self, move, dry_run, now):
        """Logs a command when it changes, or every 2 s while it stays the same."""
        cmd = (move.kind, round(move.yaw, 2), round(move.pitch, 2), round(move.throttle, 2))
        if cmd != self.last_cmd or now - self.last_cmd_t > 2.0:
            self.last_cmd, self.last_cmd_t = cmd, now
            self.write(("WOULD SEND " if dry_run else "SEND ")
                       + f"{move.kind} yaw={move.yaw:+.2f} pitch={move.pitch:+.2f} thr={move.throttle:+.2f}")

    def close(self):
        if self.f:
            self.f.close()
            self.f = None


# ================================================================ self-test
def _self_test():
    W, H = 640, 352
    fast = dict(turn_step_deg=90, turn_rate_dps=90, settle_sec=0.5, look_sec=0.5, verify_sec=1.0,
                forward_sec=1.0, rounds=2, time_limit_sec=60, lost_sec=2.0, confirm_hits=2)

    def person(tid, who=None, h=0.4, cx=320):
        return dict(id=tid, name="person", x1=cx - 40, y1=50, x2=cx + 40, y2=50 + int(h * H), h_frac=h, who=who)

    def run(fs, t, until, people=(), obs=(), visible=False, dt=0.1):
        moves = []
        while t < until - 1e-9:
            moves.append(fs.tick(t, W, H, list(people), list(obs), visible))
            t += dt
        return t, moves

    # settings: clamped, unknown keys dropped, ints stay ints
    c = clean_settings({"turn_step_deg": 999, "max_speed": "0.05", "nope": 1, "rounds": 2.6, "approach": True})
    assert c["turn_step_deg"] == 90 and c["max_speed"] == 0.1 and "nope" not in c and c["rounds"] == 3
    assert c["approach"] == 1 and clean_settings({"look_sec": "abc"})["look_sec"] == 1.5
    assert clean_settings({"look_sec": float("nan")})["look_sec"] == 1.5

    # empty room: look, turn x4 (90 deg), forward, round 2, give up; never faster than max_speed
    fs = FindSearch(fast)
    fs.start("Ravi", 0.0)
    assert fs.steps_per_round == 4
    t, moves = run(fs, 0.0, 40.0)
    assert fs.state == "gave_up" and fs.result == "gave_up", fs.state
    turns = [m for m in moves if m.kind == "move" and m.yaw]
    fwd = [m for m in moves if m.kind == "move" and m.pitch]
    assert turns and fwd and all(abs(m.yaw) <= 0.3 and abs(m.pitch) <= 0.3 for m in moves)
    assert any("round 2" in e for e in fs.take_events())
    assert fs.tick(t, W, H, [], [], False) is HOVER                     # ended: hover

    # forward_sec 0: never moves forward
    fs = FindSearch(dict(fast, forward_sec=0))
    fs.start("Ravi", 0.0)
    _, moves = run(fs, 0.0, 40.0)
    assert fs.state == "gave_up" and not any(m.pitch for m in moves)

    # time limit
    fs = FindSearch(dict(fast, time_limit_sec=20, rounds=6))
    fs.start("Ravi", 0.0)
    run(fs, 0.0, 25.0)
    assert fs.state == "timed_out"
    fs.start("Ravi", 0.0)                                                # no video: tick() never runs
    assert not fs.expire(10.0) and fs.expire(21.0) and fs.state == "timed_out" and not fs.expire(30.0)

    # a confirmed name -> found + follow; out of sight > lost_sec -> scanning again
    fs = FindSearch(fast)
    fs.start("Ravi", 0.0)
    m = fs.tick(0.1, W, H, [person(5, who="Ravi")], [], False)
    assert m.kind == "follow" and fs.state == "found" and fs.found_id == 5
    assert fs.tick(0.2, W, H, [person(5, who="Ravi")], [], True).kind == "follow"
    assert fs.tick(1.0, W, H, [], [], False).kind == "follow"            # briefly gone: follow hovers
    assert fs.tick(3.5, W, H, [], [], False) is HOVER and fs.state == "scanning"

    # someone else's face, seen clearly a few times -> ruled out, scanning goes on
    fs = FindSearch(fast)
    fs.start("Ravi", 0.0)
    other = person(7)
    fs.tick(0.1, W, H, [other], [(7, False, "Priya", 0.2)], False)
    assert fs.state == "verifying" and fs.candidate == 7
    fs.tick(0.2, W, H, [other], [(7, False, "Priya", 0.2)], False)
    fs.tick(0.3, W, H, [other], [(7, False, None, 0.25)], False)
    assert 7 in fs.rejected
    fs.tick(0.4, W, H, [other], [], False)
    assert fs.state == "scanning" and fs.candidate is None
    _, moves = run(fs, 0.5, 3.0, people=[other])
    assert fs.state == "scanning" and any(m.yaw for m in moves)          # ignores #7 and keeps turning

    # a face too small: Approach off -> noted, not chased, never ruled out
    fs = FindSearch(fast)
    fs.start("Ravi", 0.0)
    far = person(9, h=0.15)
    fs.tick(0.1, W, H, [far], [(9, True, None, 0.0)], False)
    assert fs.state == "scanning" and 9 not in fs.rejected
    assert any("too small" in e for e in fs.take_events())

    # Approach on: turns towards them, flies forward only when centred, stops at the size limit
    fs = FindSearch(dict(fast, approach=1))
    fs.start("Ravi", 0.0)
    off_centre = person(9, h=0.2, cx=600)
    fs.tick(0.1, W, H, [off_centre], [(9, True, None, 0.0)], False)
    assert fs.state == "approaching"
    m = fs.tick(0.2, W, H, [off_centre], [], False)
    assert m.yaw > 0 and m.pitch == 0 and m.yaw <= 0.15
    m = fs.tick(0.3, W, H, [person(9, h=0.25)], [], False)
    assert m.pitch == 0.2 and abs(m.yaw) < 0.01
    fs.tick(0.4, W, H, [person(9, h=0.65)], [], False)                   # big enough, still no clear face
    assert fs.state == "scanning" and 9 in fs.tried
    # approach then a clear face -> verifying -> confirmed -> found
    fs = FindSearch(dict(fast, approach=1))
    fs.start("Ravi", 0.0)
    fs.tick(0.1, W, H, [person(4, h=0.2)], [(4, True, None, 0.0)], False)
    fs.tick(0.2, W, H, [person(4, h=0.3)], [(4, False, "Ravi", 0.5)], False)
    assert fs.state == "verifying"
    assert fs.tick(0.3, W, H, [person(4, h=0.3, who="Ravi")], [], False).kind == "follow"

    # verify that can't decide -> tried, back to scanning
    fs = FindSearch(fast)
    fs.start("Ravi", 0.0)
    p = person(3)
    fs.tick(0.1, W, H, [p], [(3, False, "Ravi", 0.42)], False)
    assert fs.state == "verifying"
    run(fs, 0.2, 1.5, people=[p])
    assert fs.state == "scanning" and 3 in fs.tried

    # blurry faces during a turn are ignored
    fs = FindSearch(fast)
    fs.start("Ravi", 0.0)
    run(fs, 0.0, 0.65)                                                   # look done, now turning
    assert fs.phase == "turn"
    fs.tick(0.7, W, H, [person(8)], [(8, False, "Priya", 0.1)] * 3, False)
    assert 8 not in fs.rejected and 8 not in fs.tracks

    # stop and test turn
    fs.stop("you pressed Hover")
    assert fs.state == "stopped" and not fs.active and fs.tick(1.0, W, H, [], [], False) is HOVER
    fs.start_test_turn(0.0)
    assert fs.tick(0.5, W, H, [], [], False).yaw == 0.3
    assert fs.tick(1.1, W, H, [], [], False) is HOVER and fs.state == "idle"
    assert settings_spec(clean_settings({}))["approach"]["bool"] is True
    print("find_search.py self-test OK")


if __name__ == "__main__":
    _self_test()
