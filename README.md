# Drone AI helper – laptop version (DW-M3)

Object detection, lock-on, follow and arm gestures for the DW-M3 toy drone (KY UFO app),
running on a Windows laptop. It is controlled from the AI Ready School **Drone** tool
(`/tools/drone`) in Chrome on the same laptop, or from a phone via the helper's own web page.
Copied from [drone-ai-laptop](https://github.com/YempatiVardhan/drone-ai-laptop) at commit `6d4b37f`
("Bring the Android app's fixes to the laptop version"), then changed for the app
(`web_access.py`, launcher option 1). The phone-only version lives in
[drone-ai-android](https://github.com/YempatiVardhan/drone-ai-android).

## Download the app (no Python)
The ready-to-run Windows app is **DroneAI-Windows.zip** on this repository's
[Releases](https://github.com/YempatiVardhan/drone-ai-laptop/releases) page
([latest download](https://github.com/YempatiVardhan/drone-ai-laptop/releases/latest/download/DroneAI-Windows.zip)).
Unzip it and double-click `DroneAI.exe`. This repository holds the source the app is built from
(`build_app.bat`, see below).

## Licence
This repository's code and the Drone AI app are licensed under the
**GNU Affero General Public License v3.0** – see [LICENSE](LICENSE).

The app and this code use [Ultralytics](https://github.com/ultralytics/ultralytics) (YOLO11 models
and library), which is licensed under **AGPL-3.0**; the zip bundles it, and this repository is the
matching source. Other bundled parts: PyTorch (BSD-3-Clause), OpenCV (Apache 2.0), lap (BSD-2-Clause),
NumPy (BSD-3-Clause), and the OpenCV Zoo face models YuNet (MIT) and SFace (Apache 2.0).

```
AI Ready School page (Chrome, same laptop) ──http://127.0.0.1:8000──┐
Phone (browser) ──────────────── hotspot :8000 ─────────────────────┤
                                                                     ▼
                       Laptop helper (YOLO11 + tracking + follow) ──FLOW-UFO WiFi──▶ Drone
```

The app's servers never talk to the drone: the drone is only reachable from a laptop on its
WiFi, so this helper must run on that laptop, and the page talks to it directly.

## Internet and the drone at the same time
One WiFi card joins one network, so the laptop needs a second connection to open the site:
a **USB WiFi adapter** (recommended), an **ethernet cable**, or **phone USB tethering**.
- Two WiFi adapters: tell the launcher which one joins the drone, once: `setx DRONE_WIFI "Wi-Fi"`
  (the adapter name from `netsh wlan show interfaces`).
- The drone uses `192.168.1.x`. If the school/home network also uses `192.168.1.x`, the laptop
  cannot tell the drone from the router – use a phone hotspot/tethering or change the router range.
- If the internet stops once FLOW-UFO is joined, Windows is sending traffic to the drone: raise the
  drone adapter's metric, e.g. `netsh interface ipv4 set interface "Wi-Fi" metric=500`.

## Who may connect
`web_access.py` refuses other websites: only the helper's own page and the app's sites
(aireadyschool.com, learnia.ai, `localhost:3000` for development) get answers, and only through an
IP-address or `localhost` host name. Add a staging site with `setx DRONE_APP_ORIGINS https://staging.example.com`.
`python web_access.py` runs its self-test.

## Drone AI app for teachers (no Python)
Teachers don't set up Python: they download **DroneAI-Windows.zip**, unzip it and double-click
**DroneAI.exe** (the Drone page's instructions walk them through it). The app is launcher
option 1 packed with Python, the packages and all four models, so it works offline after the
download. Differences from running `drone_web.py`:
- it answers only this laptop (`127.0.0.1`, flag `--local-only`): no firewall prompt, and no
  phone controller (that is launcher option 2)
- it joins FLOW-UFO by itself if Windows has the network saved, like `DroneAI.bat`
- its console stays open after an error so the message can be read

Build it on a Windows laptop with Python 3.11 and internet:
```
build_app.bat
```
It makes a clean environment in `build\` from the pinned `requirements-app.txt` (about 1 GB the
first time), packs `app_main.py` with PyInstaller, and writes `dist\DroneAI-Windows.zip`.
`build\` and `dist\` are never committed. Publish the zip, named `DroneAI-Windows.zip`, as a file
of a new release of the public [drone-ai-laptop](https://github.com/YempatiVardhan/drone-ai-laptop/releases)
repository: the Drone instructions page links to `releases/latest/download/DroneAI-Windows.zip`, so
teachers always get the newest release (`NEXT_PUBLIC_DRONE_APP_URL` overrides the link). If the size
changes, update `DRONE_APP_SIZE` in `app/tools/drone/instructions/page.tsx`. The exe is not code-signed, so Windows SmartScreen asks
"More info → Run anyway" the first time.

## Setup from source (once)
1. Install Python 3.11 and the packages (needs internet):
   ```
   python -m pip install -r requirements.txt
   python -c "from ultralytics import YOLO; YOLO('yolo11n.pt'); YOLO('yolo11n-pose.pt')"
   python faces.py --download
   ```
   If `pip` isn't recognised, always use `python -m pip`. If OpenCV windows fail with
   "The function is not implemented", run `python -m pip uninstall -y opencv-python-headless`
   and reinstall `opencv-python`.
2. Double-click `install_DroneAI.bat` → copies everything to `%USERPROFILE%\DroneAI` and puts a
   **Drone AI** shortcut on the Desktop. (`Drone AI (Desktop).bat` is the plain Desktop launcher
   that also copies updates from `Downloads\DroneAI_setup`.)
3. First run: click **Yes** on the Windows firewall prompt (opens port 8000 for the phone).

## Every flight
1. Drone on, flat on the ground. KY UFO app closed.
2. Double-click **Drone AI** → menu (option 1 starts after 10 s):

| Option | Starts | Who flies |
|---|---|---|
| 1 | AI Ready School app: helper for the Drone tool (`drone_web.py`, no hotspot) | Remote until Takeoff, then the laptop |
| 2 | Phone controller + detection + follow + gestures (`drone_web.py`) | Remote until Takeoff, then the laptop |
| 3 | Detection and lock-on only (`drone_track.py`) | Physical remote |
| 4 | Gyro calibration | Laptop, 4 s |
| 5 | Props-off motor test (`drone_test.py`) | Laptop |

3. **App (option 1):** in Chrome on the laptop open AI Ready School → Tools → **Drone**; allow
   "local network devices" if Chrome asks. It connects to the helper by itself.
4. **Phone (option 2):** the launcher turns on Windows Mobile Hotspot and prints its name/password.
   Phone: mobile data **off**, join the laptop hotspot, open **`192.168.137.1:8000`**, hold sideways, Full screen.
5. The drone's lights must be **steady**. If they keep blinking it is not paired: phone **More → Pair drone**
   (or key **p**), or pair the physical remote (throttle full up, then full down).
6. Take off from the phone's **Takeoff** button (it is refused while there is no drone link).

## Laptop keys (video window)
| Key | Action |
|---|---|
| **x** | EMERGENCY STOP |
| t / l | Takeoff / land |
| space | Hover, follow off |
| f | Follow on/off |
| g | Gestures on/off |
| p | Pair drone (lights blinking) |
| c | Switch camera lens |
| s | Snapshot |
| r | Give control back to the remote |
| v / Esc | Full screen / window |
| q | Land (if flying) and quit |
| Left / right click | Lock / unlock object |

## Gestures (pilot only)
| Gesture | Hold | Result |
|---|---|---|
| One arm up (no pilot yet) | 2 s | You become the pilot; the drone follows you |
| One arm up | 1.5 s | Follow again |
| Both arms up | 1.5 s | Hover |
| Both arms out sideways (T) | 2 s | Land |

On by default in `drone_web.py` (start it with `--no-gestures` to keep them off; up/down follow is on too, `--no-vertical` turns it off) · one pilot only · claimer must fill ≥30 % of the picture · hold with a progress bar ·
3 s pause between gestures · pilot out of view 10 s → released · **no takeoff gesture**.

## Files
| File | What it does |
|---|---|
| `drone_web.py` | Helper web server for the app and phone: detection, tracking, follow, gestures, recording (options 1–2) |
| `web_access.py` | Which pages may talk to the helper (the app's sites, its own page) |
| `drone_control.py` | Drone protocol: flight sticks, takeoff/land/stop, lens, calibration, pairing |
| `follow_ctrl.py` | Smooth, delay-tolerant follow steering (same as the Android app) |
| `gestures.py` | Arm-gesture recognition and pilot rules (YOLO11n-pose) |
| `faces.py` | Known people: face fingerprints from your photos, names on tracked people (YuNet + SFace) |
| `display_utils.py` | Full-screen laptop video window |
| `drone_track.py` | Detection + lock-on without flight control (option 2) |
| `drone_follow.py` | Laptop-only follow mode (no phone) |
| `drone_test.py` / `drone_hop.py` | Props-off motor test / first short flight |
| `drone_detect.py` / `drone_probe.py` | Simplest detection viewer / find the video address |
| `DroneAI.bat`, `install_DroneAI.bat`, `Drone AI (Desktop).bat`, `hotspot.ps1` | Launchers and hotspot |
| `app_main.py`, `build_app.bat`, `requirements-app.txt`, `App README.txt` | The packaged Drone AI app for teachers: start-up, build, pinned versions, the readme in the zip |

## Known people (face recognition)
Give the drone photos and it puts names on those people and can **Find** one of them.
- **Add person** on the app's Drone page: type a name, pick 3–10 clear photos of their face (one
  face per photo, different days and light). The browser turns each photo upright, shrinks it and
  drops camera details (such as location); the helper checks it shows a face, saves it in
  `%USERPROFILE%\drone_faces\<Name>\` and recognises them at once (`POST /faces/add?name=`).
  The bin button removes a person and deletes their folder (`POST /faces/remove?name=`).
- Or put photos in that folder yourself (the app's **Photos folder** button opens it) and press
  **Reload photos**. Another folder: `setx DRONE_FACES_DIR "D:\faces"`.
- Nothing is trained. Each photo becomes a face fingerprint (OpenCV Zoo **YuNet** detector, MIT,
  and **SFace** recogniser, Apache 2.0) when the helper starts; faces seen by the drone are compared
  with them (cosine ≥ 0.40, change with `setx DRONE_FACE_MATCH 0.45`). A tracked person gets a name
  after two matches and keeps it while tracked, also with their back turned.
- **Find <name>** locks onto that person whenever their face is seen, also after losing them; with
  Follow on, the drone follows them. Clicking another object, Unlock or a gesture pilot stops Find.
- Faces need to be about 24 px or bigger: roughly within 3 m of the drone's 640 × 352 camera.
- Privacy: photos stay in that folder, fingerprints only in memory (gone when the helper stops),
  and the app page only gets the names. Only add people who agreed; for students, with their
  parents' permission. `--no-faces` starts the helper without it. `python faces.py --check` lists who it found.

## Follow
The video reaches the laptop ~0.3–0.7 s late, so follow uses a smooth controller (`follow_ctrl.py`):
small centre zone, gentle turn that grows towards the edge, braking as the target comes back,
smooth ramps, and a runaway guard that stops follow if the target keeps escaping.
Phone **More**: Follow speed (30–100 %, default 50 %), Reverse turn (if it turns the wrong way),
Fix flying status (if the app thinks it is flying while it is on the ground, or the opposite).

## Drone protocol (decoded from the KY UFO app)
- Video: `rtsp://192.168.1.1:7070/webcam` over UDP, 640 × 352
- Control: UDP `192.168.1.1:7099` — heartbeat `01 01` every 1 s; flight `03` + 20-byte packet every 50 ms
  (`66 14 RR PP TT YY F1 F2 00×10 CS 99`, sticks 1–255 with 128 = centre, CS = XOR of RR…F2)
- Takeoff and land are the same one-key bit (a toggle). Flags are sent only after 0.6 s of neutral packets.
- Lens `06 01` / `06 02`; hand control back to the remote `08 01`
- Camera tilt and battery level are not available over WiFi (remote only).
- The drone sends no sensor readings over WiFi (checked 2026-12-12: 1,649 replies over 2 minutes of
  lifting, tilting and covering it were all `65 02 31 46 31 46 00 00 00 00 00`, about 13 a second).
  Byte 0 is the board id, `31 46 31 46` reads "1F1F"; nothing changes. Everything the helper knows
  about the scene comes from the camera (YOLO, faces, gestures).

## Safety
Props off for tests · take off from the phone/laptop, never the remote, while the laptop has control ·
the remote stops working while the laptop has control (press **Remote** / `r` to hand it back) ·
fly in open space · land with props off never finishes — use emergency stop on the bench.
