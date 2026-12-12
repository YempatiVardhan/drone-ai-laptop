# Drone AI – laptop version (DW-M3)

Object detection, lock-on, follow and arm gestures for the DW-M3 toy drone (KY UFO app),
running on a Windows laptop. The phone is the remote control via a web page.
The phone-only version lives in [drone-ai-android](https://github.com/YempatiVardhan/drone-ai-android).

```
Phone (browser) ──hotspot :8000──▶ Laptop (YOLO11 + tracking + follow) ──FLOW-UFO WiFi──▶ Drone
```

## Setup (once)
1. Install Python 3.11 and the packages (needs internet):
   ```
   python -m pip install -r requirements.txt
   python -c "from ultralytics import YOLO; YOLO('yolo11n.pt'); YOLO('yolo11n-pose.pt')"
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
| 1 | Phone controller + detection + follow + gestures (`drone_web.py`) | Remote until Takeoff, then the laptop |
| 2 | Detection and lock-on only (`drone_track.py`) | Physical remote |
| 3 | Gyro calibration | Laptop, 4 s |
| 4 | Props-off motor test (`drone_test.py`) | Laptop |

3. The launcher joins FLOW-UFO WiFi, turns on Windows Mobile Hotspot and prints its name/password.
4. Phone: mobile data **off**, join the laptop hotspot, open **`192.168.137.1:8000`**, hold sideways, Full screen.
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

Off by default · one pilot only · claimer must fill ≥30 % of the picture · hold with a progress bar ·
3 s pause between gestures · pilot out of view 10 s → released · **no takeoff gesture**.

## Files
| File | What it does |
|---|---|
| `drone_web.py` | Phone controller: detection, tracking, follow, gestures, recording (option 1) |
| `drone_control.py` | Drone protocol: flight sticks, takeoff/land/stop, lens, calibration, pairing |
| `follow_ctrl.py` | Smooth, delay-tolerant follow steering (same as the Android app) |
| `gestures.py` | Arm-gesture recognition and pilot rules (YOLO11n-pose) |
| `display_utils.py` | Full-screen laptop video window |
| `drone_track.py` | Detection + lock-on without flight control (option 2) |
| `drone_follow.py` | Laptop-only follow mode (no phone) |
| `drone_test.py` / `drone_hop.py` | Props-off motor test / first short flight |
| `drone_detect.py` / `drone_probe.py` | Simplest detection viewer / find the video address |
| `DroneAI.bat`, `install_DroneAI.bat`, `Drone AI (Desktop).bat`, `hotspot.ps1` | Launchers and hotspot |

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

## Safety
Props off for tests · take off from the phone/laptop, never the remote, while the laptop has control ·
the remote stops working while the laptop has control (press **Remote** / `r` to hand it back) ·
fly in open space · land with props off never finishes — use emergency stop on the bench.
