"""
faces.py - recognise people you have given photos of, on this laptop only.

Give it photos: one folder per person, named after them.
    %USERPROFILE%\\drone_faces\\Ravi\\1.jpg, 2.jpg, ...
    %USERPROFILE%\\drone_faces\\Priya\\front.png, ...
3-10 clear photos per person (face visible, one face per photo, different days and light)
is plenty. Another folder can be used with   setx DRONE_FACES_DIR "D:\\some\\folder".

There is no training step. When the helper starts (or Reload photos), every photo becomes a
face "fingerprint" (128 numbers, SFace); faces the drone sees are compared with those.
Retraining a network on a few photos per person would be slower and recognise worse.

A name sticks to a tracked person once their face matched twice, and stays while the
tracker keeps them - also when they turn their back to the drone.

Privacy: the photos stay in that folder. Fingerprints live only in memory and are gone
when the helper stops. Nothing is uploaded; the app page only gets the names.

Models (downloaded once, like YOLO's): OpenCV Zoo YuNet face detector (MIT licence)
and SFace face recogniser (Apache 2.0).

    python faces.py             self-test (no models needed)
    python faces.py --download  download the two models now
    python faces.py --check     load the photos and print what was found
"""
import os
import re
import shutil
import sys
import threading
import time
import urllib.request

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
FACES_DIR = os.environ.get("DRONE_FACES_DIR") or os.path.join(os.path.expanduser("~"), "drone_faces")
MODELS = {
    "det": ("face_detection_yunet_2023mar.onnx",
            "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/"
            "face_detection_yunet_2023mar.onnx"),
    "rec": ("face_recognition_sface_2021dec.onnx",
            "https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/"
            "face_recognition_sface_2021dec.onnx"),
}
PHOTO_TYPES = (".jpg", ".jpeg", ".png", ".bmp", ".webp")

# Cosine similarity of two SFace fingerprints. OpenCV's own "same person" line is 0.363;
# a little stricter here, because a wrong name makes the drone chase the wrong child.
MATCH = float(os.environ.get("DRONE_FACE_MATCH") or 0.40)
MARGIN = 0.05            # best name must beat the next name by this much, or it counts as unknown
CONFIRM_HITS = 2         # matches needed before a tracked person gets a name
FORGET_SEC = 10.0        # forget a tracked person not seen for this long
EVERY_N_FRAMES = 3       # face check every 3rd video frame (keeps the laptop's CPU free)
MIN_FACE_PX = 24         # smaller faces (person far away) are too blurry to recognise
DET_SCORE = 0.8
MAX_UPLOAD_BYTES = 12 * 1024 * 1024
NAME_MAX = 40


# ================================================================ pure logic (tested below)
def normalise(v):
    v = np.asarray(v, dtype=np.float32).ravel()
    n = float(np.linalg.norm(v))
    return v / n if n > 0 else v


def best_match(feature, gallery, threshold=MATCH, margin=MARGIN):
    """feature: normalised fingerprint. gallery: {name: (k, d) array of normalised fingerprints}.
    Returns (name or None, best score). None when nobody is close enough, or two names are too close."""
    scores = sorted(((float(np.max(feats @ feature)), name) for name, feats in gallery.items()
                     if len(feats)), reverse=True)
    if not scores:
        return None, 0.0
    best, name = scores[0]
    if best < threshold:
        return None, best
    if len(scores) > 1 and best - scores[1][0] < margin:
        return None, best
    return name, best


def face_owner(face_xywh, boxes):
    """The person box a face belongs to: the face centre must be in the top 60% of the box.
    The smallest such box wins (someone standing in front of someone else)."""
    x, y, w, h = face_xywh
    cx, cy = x + w / 2, y + h / 2
    hits = [b for b in boxes if b["name"] == "person"
            and b["x1"] <= cx <= b["x2"] and b["y1"] <= cy <= b["y1"] + 0.6 * (b["y2"] - b["y1"])]
    if not hits:
        return None
    return min(hits, key=lambda b: (b["x2"] - b["x1"]) * (b["y2"] - b["y1"]))


class IdentityMemory:
    """Who each tracked person is. Votes per track ID; a name needs CONFIRM_HITS matches,
    and one name belongs to one track at a time (the latest one confirmed)."""

    def __init__(self, confirm_hits=CONFIRM_HITS, forget_sec=FORGET_SEC):
        self.confirm_hits, self.forget_sec = confirm_hits, forget_sec
        self.tracks = {}

    def clear(self):
        self.tracks = {}

    def seen(self, track_id, now):
        self.tracks.setdefault(track_id, dict(votes={}, name=None, at=0.0, seen=now))["seen"] = now

    def observe(self, track_id, name, now):
        self.seen(track_id, now)
        if name is None:
            return
        t = self.tracks[track_id]
        t["votes"][name] = t["votes"].get(name, 0) + 1
        leader = max(t["votes"], key=t["votes"].get)
        if t["votes"][leader] >= self.confirm_hits and leader != t["name"]:
            t["name"], t["at"] = leader, now
        elif leader == t["name"]:
            t["at"] = now
        if t["name"]:
            for other_id, o in self.tracks.items():     # the name moves to this track
                if other_id != track_id and o["name"] == t["name"] and o["at"] <= t["at"]:
                    o["name"], o["votes"] = None, {}

    def carry(self, old_id, new_id, now):
        """The tracker gave the same person a new ID (relock): keep their name."""
        old = self.tracks.pop(old_id, None)
        if old and old["name"] and not (self.tracks.get(new_id) or {}).get("name"):
            old["seen"] = now
            self.tracks[new_id] = old

    def names(self, now):
        for tid in [tid for tid, t in self.tracks.items() if now - t["seen"] > self.forget_sec]:
            del self.tracks[tid]
        return {tid: t["name"] for tid, t in self.tracks.items() if t["name"]}


def clean_name(name):
    """A person's name as a folder name, or None when it can't be one.
    Letters of any language, digits, spaces and . - ' are fine; nothing that could
    leave the photos folder ('..', slashes, drive letters) or that Windows refuses."""
    name = re.sub(r"\s+", " ", (name or "").strip())
    if not name or len(name) > NAME_MAX or name.startswith(".") or name.endswith("."):
        return None
    if re.search(r'[\\/:*?"<>|\x00-\x1f]', name):
        return None
    if name.upper().split(".")[0] in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                                       *(f"LPT{i}" for i in range(1, 10))}:
        return None
    return name


def label_ascii(name):
    """OpenCV can only draw ASCII on the video; the app page shows the real name."""
    return name.encode("ascii", "replace").decode("ascii")


# ================================================================ models and photos
def ensure_models(log=print):
    """Paths of the two models, downloading any that are missing (needs internet once)."""
    paths = {}
    for key, (fname, url) in MODELS.items():
        path = os.path.join(HERE, fname)
        if not os.path.exists(path) or os.path.getsize(path) < 50_000:
            log(f"downloading face model {fname} ...")
            tmp = path + ".part"
            urllib.request.urlretrieve(url, tmp)
            if os.path.getsize(tmp) < 50_000:       # an error page or a git-lfs pointer
                os.remove(tmp)
                raise RuntimeError(f"download of {fname} failed")
            os.replace(tmp, path)
        paths[key] = path
    return paths


def read_image(path):
    return decode_image(np.fromfile(path, dtype=np.uint8))   # works with non-English folder names on Windows


def decode_image(data):
    import cv2
    data = np.frombuffer(data, dtype=np.uint8) if isinstance(data, (bytes, bytearray)) else data
    img = cv2.imdecode(data, cv2.IMREAD_COLOR) if data.size else None
    if img is None:
        return None
    h, w = img.shape[:2]
    if max(h, w) > 1280:
        s = 1280 / max(h, w)
        img = cv2.resize(img, (int(w * s), int(h * s)))
    return img


class FaceID:
    """Recognition for drone_web.py. update() is called with every frame and the tracker's boxes."""

    def __init__(self, faces_dir=FACES_DIR):
        self.faces_dir = faces_dir
        self.enabled = False
        self.det = self.rec = None
        self.gallery = {}            # name -> (k, 128) normalised fingerprints
        self.photos = 0
        self.skipped = []            # photos with no usable face
        self.problem = None          # why recognition can't run
        self.memory = IdentityMemory()
        self.match = MATCH           # adjustable from the page (Find Person settings)
        self.min_face_px = MIN_FACE_PX
        self.target = None           # Find Person: also score every face against this person
        self.frame_no = 0
        self.faces = []              # last face check: ((x, y, w, h), name, score, small), for drawing
        self.observed = []           # this frame's face checks: (track id, small, name, target score)
        self._upload_models = None   # the web thread's copy, for photos sent from the app
        self._upload_lock = threading.Lock()

    @property
    def names(self):
        return sorted(self.gallery)

    @property
    def counts(self):
        return {name: len(feats) for name, feats in self.gallery.items()}

    def add_photo(self, name, data, log=print):
        """A photo sent from the app: check it has a face, save it in the person's folder
        (re-encoded, so camera details such as location are dropped) and start recognising
        them at once. Returns (ok, message)."""
        import cv2
        name = clean_name(name)
        if name is None:
            return False, "use a name of up to 40 letters, without / \\ : * ? \" < > |"
        if not data or len(data) > MAX_UPLOAD_BYTES:
            return False, "photo missing or bigger than 12 MB"
        img = decode_image(data)
        if img is None:
            return False, "not a photo this laptop can read (use JPG or PNG)"
        with self._upload_lock:
            try:
                if self._upload_models is None:
                    self._upload_models = self._new_models(log)
                if self.det is None:
                    self.det, self.rec = self._new_models(log)
            except Exception as e:
                return False, f"face models missing ({e}) - run Drone AI once with internet"
            det, rec = self._upload_models
            faces = self._detect(det, img)
            if len(faces) == 0:
                return False, "no face found - use a clear photo where the face is visible"
            biggest = max(faces, key=lambda f: f[2] * f[3])
            if min(biggest[2], biggest[3]) < 40:
                return False, "the face is too small - use a closer photo"
            feat = self._fingerprint(rec, img, biggest)
            folder = os.path.join(self.faces_dir, name)
            os.makedirs(folder, exist_ok=True)
            fname = time.strftime("app_%Y%m%d_%H%M%S") + f"_{int(time.time() * 1000) % 1000:03d}.jpg"
            ok, jpg = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 92])
            if not ok:
                return False, "could not save the photo"
            jpg.tofile(os.path.join(folder, fname))
            gallery = dict(self.gallery)                 # swap, never change the one being read
            gallery[name] = np.vstack([gallery[name], feat[None]]) if name in gallery else feat[None]
            first = not self.gallery
            self.gallery, self.photos, self.problem = gallery, self.photos + 1, None
            if first:
                self.enabled = True
        note = f"{len(faces)} faces - used the biggest" if len(faces) > 1 else "face found"
        return True, note

    def remove_person(self, name):
        """Forget a person and delete their photos folder. Returns (ok, message)."""
        name = clean_name(name)
        if name is None:
            return False, "no such person"
        root = os.path.realpath(self.faces_dir)
        folder = os.path.realpath(os.path.join(root, name))
        if os.path.dirname(folder) != root:
            return False, "no such person"
        with self._upload_lock:
            gallery = {n: f for n, f in self.gallery.items() if n != name}
            had = name in self.gallery or os.path.isdir(folder)
            self.gallery = gallery
            self.photos = sum(len(f) for f in gallery.values())
            for t in self.memory.tracks.values():
                if t["name"] == name:
                    t["name"], t["votes"] = None, {}
            if os.path.isdir(folder):
                shutil.rmtree(folder)
        if not gallery:
            self.problem = f"no photos yet - put them in {self.faces_dir}\\<name>\\"
        return (True, "removed") if had else (False, "no such person")

    @staticmethod
    def _new_models(log):
        import cv2
        paths = ensure_models(log)
        return (cv2.FaceDetectorYN.create(paths["det"], "", (320, 320), DET_SCORE, 0.3, 50),
                cv2.FaceRecognizerSF.create(paths["rec"], ""))

    @staticmethod
    def _detect(det, img):
        h, w = img.shape[:2]
        det.setInputSize((w, h))
        _, faces = det.detect(img)
        return faces if faces is not None else np.zeros((0, 15), np.float32)

    @staticmethod
    def _fingerprint(rec, img, face_row):
        return normalise(rec.feature(rec.alignCrop(img, face_row)))

    def load(self, log=print):
        """(Re)read the photo folder. Returns True when at least one person was found.
        Runs on the web server's thread, so it uses its own copy of the models: the video
        loop keeps going (and keeps steering) while the photos are read."""
        self.problem = None
        try:
            det, rec = self._new_models(log)
            if self.det is None:
                self.det, self.rec = self._new_models(log)     # the video loop's own copy
        except Exception as e:
            self.problem = f"face models missing ({e}) - run Drone AI once with internet"
            self.enabled = False
            return False
        os.makedirs(self.faces_dir, exist_ok=True)
        gallery, photos, skipped = {}, 0, []
        for person in sorted(os.listdir(self.faces_dir)):
            folder = os.path.join(self.faces_dir, person)
            if not os.path.isdir(folder):
                continue
            feats = []
            for fname in sorted(os.listdir(folder)):
                if not fname.lower().endswith(PHOTO_TYPES):
                    continue
                img = read_image(os.path.join(folder, fname))
                faces = self._detect(det, img) if img is not None else []
                if len(faces) == 0:
                    skipped.append(f"{person}/{fname}")
                    continue
                biggest = max(faces, key=lambda f: f[2] * f[3])
                feats.append(self._fingerprint(rec, img, biggest))
                photos += 1
            if feats:
                gallery[person.strip()] = np.stack(feats)
        self.gallery, self.photos, self.skipped = gallery, photos, skipped
        self.memory.clear()
        if not gallery:
            self.problem = f"no photos yet - put them in {self.faces_dir}\\<name>\\"
        self.enabled = bool(gallery)
        for s in skipped:
            log(f"faces: no face found in {s} - skipped")
        return bool(gallery)

    def status(self):
        if self.problem:
            return self.problem
        if not self.enabled:
            return f"face recognition OFF ({len(self.gallery)} people)"
        return f"{len(self.gallery)} people, {self.photos} photos" + (
            f", {len(self.skipped)} photos without a face" if self.skipped else "")

    def update(self, frame, boxes):
        """Returns {track id: name} for the tracked people recognised so far."""
        now = time.time()
        self.observed = []
        if not self.enabled or not self.gallery:
            self.faces = []
            return {}
        for b in boxes:
            if b["name"] == "person":
                self.memory.seen(b["id"], now)
        self.frame_no += 1
        if self.frame_no % EVERY_N_FRAMES == 0:
            self.faces = []
            gallery, target = self.gallery, self.target
            for row in self._detect(self.det, frame):
                x, y, w, h = (float(v) for v in row[:4])
                owner = face_owner((x, y, w, h), boxes)
                oid = owner["id"] if owner is not None else None
                if min(w, h) < self.min_face_px:
                    # too small to judge: "unknown", never "not a match"
                    self.faces.append(((x, y, w, h), None, 0.0, True))
                    self.observed.append((oid, True, None, 0.0))
                    continue
                feat = self._fingerprint(self.rec, frame, row)
                name, score = best_match(feat, gallery, threshold=self.match)
                if target in gallery:
                    score = float(np.max(gallery[target] @ feat))   # how close to the one being searched for
                self.faces.append(((x, y, w, h), name, score, False))
                self.observed.append((oid, False, name, score))
                if oid is not None:
                    self.memory.observe(oid, name, now)
        return self.memory.names(now)

    def draw(self, frame, cv2):
        """Face boxes with the name and score, or "too small"."""
        for (x, y, w, h), name, score, small in self.faces:
            hit = name is not None and (self.target is None or name == self.target)
            color = (0, 255, 0) if hit else (0, 200, 255) if small else (160, 160, 160)
            cv2.rectangle(frame, (int(x), int(y)), (int(x + w), int(y + h)), color, 1)
            label = "too small" if small else f"{label_ascii(name) if name else '?'} {score:.2f}"
            cv2.putText(frame, label, (int(x), int(y + h) + 12), cv2.FONT_HERSHEY_SIMPLEX, 0.4, color, 1)


# ================================================================ self-test
def _self_test():
    rng = np.random.default_rng(1)
    ravi, priya = normalise(rng.normal(size=128)), normalise(rng.normal(size=128))
    gallery = {"Ravi": np.stack([ravi, normalise(ravi + 0.2 * rng.normal(size=128))]),
               "Priya": np.stack([priya])}
    assert best_match(normalise(ravi + 0.1 * rng.normal(size=128)), gallery)[0] == "Ravi"
    assert best_match(normalise(rng.normal(size=128)), gallery)[0] is None          # stranger
    both = {"A": np.stack([ravi]), "B": np.stack([normalise(ravi + 0.01 * rng.normal(size=128))])}
    assert best_match(ravi, both)[0] is None                                          # too close to call
    assert best_match(ravi, {})[0] is None

    person = dict(id=1, name="person", x1=100, y1=50, x2=200, y2=300)
    child = dict(id=2, name="person", x1=140, y1=120, x2=190, y2=290)
    chair = dict(id=3, name="chair", x1=0, y1=0, x2=640, y2=352)
    assert face_owner((130, 60, 30, 30), [person, chair])["id"] == 1
    assert face_owner((150, 130, 20, 20), [person, child])["id"] == 2                 # smaller box
    assert face_owner((130, 260, 30, 30), [person]) is None                           # at the feet
    assert face_owner((400, 60, 30, 30), [person, chair]) is None                     # not a person

    m = IdentityMemory(confirm_hits=2, forget_sec=10)
    m.observe(7, "Ravi", 0)
    assert m.names(0) == {}                                     # one match is not enough
    m.observe(7, None, 1)
    m.observe(7, "Ravi", 2)
    assert m.names(2) == {7: "Ravi"}
    m.observe(7, None, 3)                                       # back turned: name stays
    assert m.names(3) == {7: "Ravi"}
    m.observe(9, "Ravi", 4); m.observe(9, "Ravi", 5)            # same name on a new track
    assert m.names(5) == {9: "Ravi"}
    m.carry(9, 12, 6)
    assert m.names(6) == {12: "Ravi"}
    m.seen(13, 6)
    assert m.names(20) == {}                                    # all forgotten
    m.observe(1, "Priya", 30); m.observe(1, "Ravi", 31); m.observe(1, "Ravi", 32)
    assert m.names(32) == {1: "Ravi"}
    assert label_ascii("Ravi") == "Ravi" and label_ascii("रवि") == "???"
    assert clean_name("  Mayur   Kale ") == "Mayur Kale" and clean_name("रवि") == "रवि"
    assert clean_name("O'Neil-Jr.x") == "O'Neil-Jr.x"
    for bad in ("", " ", "..", "../x", "a/b", "a\\b", "C:x", "con", "CON.txt", ".hidden", "x" * 41, "a\x00b"):
        assert clean_name(bad) is None, bad
    print("faces.py self-test OK")


if __name__ == "__main__":
    if "--download" in sys.argv:
        print(ensure_models())
    elif "--check" in sys.argv:
        f = FaceID()
        f.load()
        print(f.status())
        for n in f.names:
            print(f"  {n}: {len(f.gallery[n])} photos")
    else:
        _self_test()
