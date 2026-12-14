"""
app_main.py - start-up of the packaged Drone AI app (DroneAI.exe).

Teachers download DroneAI-Windows.zip, unzip it and double-click DroneAI.exe:
no Python install, no packages, no model downloads. It starts the same helper
as launcher option 1 (the AI Ready School Drone page in Chrome on this laptop).

Differences from running drone_web.py by hand:
  - answers only this laptop (127.0.0.1), so Windows asks no firewall question
    and nothing else on the network can reach it; the phone controller (launcher
    option 2) is not part of the app
  - the console stays open after an error so the message can be read
  - it registers the droneai:// link, so the Drone page's "Start Drone AI"
    button can start it (launch_link.py); started twice, it just says so

Built by build_app.bat. Run from source the same way:  python app_main.py
"""
import os
import sys
import traceback


def bundle_dir():
    """Where the code and the bundled models are (PyInstaller unpacks to _MEIPASS)."""
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


DRONE_WIFI = "FLOW-UFO"


def join_drone_wifi(wait_sec=20):
    """Join the drone's WiFi like DroneAI.bat does, if Windows has it saved.

    Never fatal: the page says "No drone link" until the drone answers, and the
    teacher can still join the WiFi by hand. DRONE_WIFI (an adapter name, set with
    setx) picks the adapter on laptops with two, as in DroneAI.bat. --no-wifi skips
    this (for testing on a laptop whose WiFi must stay where it is).
    """
    if os.name != "nt" or "--no-wifi" in sys.argv:
        return
    import subprocess
    import time

    def netsh(*args):
        try:
            return subprocess.run(["netsh", "wlan", *args], capture_output=True,
                                  text=True, timeout=10,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        except Exception:
            return ""

    if DRONE_WIFI.lower() in netsh("show", "interfaces").lower():
        print(f"WiFi: on {DRONE_WIFI}.")
        return
    saved = [line.split(":", 1)[1].strip() for line in netsh("show", "profiles").splitlines()
             if ":" in line and DRONE_WIFI.lower() in line.lower()]
    if not saved:
        print(f"WiFi: join {DRONE_WIFI} once from the WiFi menu (drone switched on);")
        print("      after that Drone AI joins it by itself.")
        return
    args = ["connect", f"name={saved[0]}"]
    if os.environ.get("DRONE_WIFI"):
        args.append(f"interface={os.environ['DRONE_WIFI']}")
    print(f"WiFi: joining {DRONE_WIFI}...")
    netsh(*args)
    for _ in range(wait_sec):
        time.sleep(1)
        if DRONE_WIFI.lower() in netsh("show", "interfaces").lower():
            print(f"WiFi: on {DRONE_WIFI}.")
            return
    print(f"WiFi: could not join {DRONE_WIFI}. Is the drone switched on? Drone AI keeps trying to reach it.")


def self_test():
    """Packaging check: every model really runs inside the built exe.

    build_app.bat runs `DroneAI.exe --self-test` before zipping, because a frozen app
    can load fine and still fail on the first video frame (a missing tracker file,
    a package PyInstaller left out). Uses a sample photo that ships with ultralytics.
    """
    import cv2
    from ultralytics import YOLO
    from ultralytics.utils import ASSETS

    from faces import FaceID

    img = cv2.imread(str(ASSETS / "zidane.jpg"))   # two people, faces visible
    if img is None:
        raise RuntimeError("sample photo missing from the build")
    res = YOLO("yolo11n.pt").track(img, persist=True, verbose=False,
                                   tracker="bytetrack.yaml")[0]
    people = int((res.boxes.cls == 0).sum())
    tracked = res.boxes.id is not None
    kp = YOLO("yolo11n-pose.pt")(img, verbose=False)[0].keypoints
    poses = 0 if kp is None else len(kp)
    det, rec = FaceID._new_models(print)
    faces = FaceID._detect(det, img)
    fingerprint = FaceID._fingerprint(rec, img, faces[0]) if len(faces) else None
    print(f"self-test: {people} people, tracking {'on' if tracked else 'OFF'}, "
          f"{poses} poses, {len(faces)} faces, fingerprint "
          f"{'ok' if fingerprint is not None and fingerprint.size == 128 else 'MISSING'}")
    ok = people >= 1 and tracked and poses >= 1 and len(faces) >= 1 and fingerprint is not None
    print("self-test OK" if ok else "self-test FAILED")
    return ok


def pause(message):
    print(message)
    try:
        input("Press Enter to close this window.")
    except EOFError:
        pass


def main():
    import launch_link

    # A droneai:// link (the Drone page's Start button) is only a way to start:
    # drop it before anything reads sys.argv as options.
    sys.argv[1:], by_link = launch_link.split_link_args(sys.argv[1:])
    if (getattr(sys, "frozen", False) and "--self-test" not in sys.argv) or "--register-link" in sys.argv:
        launch_link.register(launch_link.open_command())
    if "--register-link" in sys.argv and not getattr(sys, "frozen", False):
        print("droneai:// now starts this script (python app_main.py).")
        return
    if os.name == "nt":
        os.system("title Drone AI")
    # Must be set before OpenCV loads: the drone streams its video over UDP.
    os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;udp")
    # yolo11n.pt, yolo11n-pose.pt and the face models sit next to the code.
    os.chdir(bundle_dir())
    if "--self-test" in sys.argv:
        sys.exit(0 if self_test() else 1)
    if "--local-only" not in sys.argv:
        sys.argv.append("--local-only")
    if launch_link.helper_running():
        print("Drone AI is already running on this laptop (its other window).")
        if not by_link:
            pause("Use that window, or close it first to start again.")
        else:
            import time
            time.sleep(4)
        return

    print("=" * 60)
    print("  DRONE AI for AI Ready School")
    print("  1. Drone ON, flat on the ground. KY UFO app closed.")
    print("  2. Internet for this laptop too: phone USB tethering, a USB")
    print("     WiFi adapter or a cable (the WiFi goes to the drone).")
    print("  3. In Chrome on THIS laptop open AI Ready School > Drone.")
    print("     If Chrome asks about local network devices, click Allow.")
    print("  Keep this window open while flying; closing it stops Drone AI.")
    print("=" * 60)
    join_drone_wifi()
    print("Starting... (the first start can take a minute)")

    import drone_web  # noqa: E402  (after the environment above is set)

    drone_web.main()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except SystemExit:
        raise
    except BaseException:
        traceback.print_exc()
        pause("\nDrone AI stopped because of the error above.")
        sys.exit(1)
