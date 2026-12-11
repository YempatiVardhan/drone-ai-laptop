"""
drone_detect.py - live object detection (YOLO) on the drone's camera feed.

BEFORE connecting to the drone's WiFi (you lose internet then), install and
download the model once:

    pip install ultralytics opencv-python
    python -c "from ultralytics import YOLO; YOLO('yolo11n.pt')"

Then connect the laptop to the drone's "Flow-xxxxx" WiFi and run:

    python drone_detect.py rtsp://192.168.1.1:7070/webcam      # use the URL drone_probe.py found

Keys: q = quit, s = save snapshot
"""
import sys
import threading
import time

import cv2
from ultralytics import YOLO

URL = sys.argv[1] if len(sys.argv) > 1 else "rtsp://192.168.1.1:7070/webcam"
CONF = 0.4  # minimum confidence to show a detection


class LatestFrame:
    """Reads frames in a background thread and keeps only the newest one,
    so detection never lags behind the live video."""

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


def main():
    model = YOLO("yolo11n.pt")  # nano model: fast enough on a laptop CPU
    stream = LatestFrame(URL)
    last_print, fps_t, frames = 0, time.time(), 0

    while True:
        frame = stream.read()
        if frame is None:
            time.sleep(0.01)
            continue

        result = model(frame, conf=CONF, verbose=False)[0]
        annotated = result.plot()

        frames += 1
        if time.time() - fps_t >= 1:
            fps = frames / (time.time() - fps_t)
            frames, fps_t = 0, time.time()
            cv2.setWindowTitle("drone", f"Drone detection - {fps:.1f} FPS")

        # print what it sees, once a second
        if time.time() - last_print > 1:
            names = [model.names[int(c)] for c in result.boxes.cls]
            if names:
                print("Detected:", ", ".join(sorted(set(names))))
            last_print = time.time()

        cv2.imshow("drone", annotated)
        key = cv2.waitKey(1) & 0xFF
        if key == ord("q"):
            break
        if key == ord("s"):
            cv2.imwrite(f"snap_{int(time.time())}.jpg", annotated)

    stream.stop()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
