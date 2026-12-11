"""
drone_probe.py - find the video stream of a cheap WiFi drone (DW-M3 / KY UFO app).

Run this on your laptop AFTER connecting the laptop's WiFi to the drone's
"Flow-xxxxx" network (close the KY UFO app on your phone first - most of these
drones only talk to one client at a time).

    pip install opencv-python
    python drone_probe.py
"""
import socket
import subprocess
import sys

import cv2

# Common gateway IPs for toy-drone WiFi camera boards
CANDIDATE_IPS = ["192.168.1.1", "192.168.0.1", "172.16.10.1", "192.168.169.1", "192.168.4.1"]
CANDIDATE_PORTS = [554, 7070, 7060, 8080, 8554, 8888, 80, 40000, 50000]
URL_TEMPLATES = [
    "rtsp://{ip}:7070/webcam",
    "rtsp://{ip}:554/live",
    "rtsp://{ip}:8554/live",
    "rtsp://{ip}/live",
    "http://{ip}:8080/?action=stream",
    "http://{ip}:80/stream",
]


def default_gateway():
    """Best-effort: read the default gateway (the drone) from the OS."""
    try:
        if sys.platform.startswith("win"):
            out = subprocess.check_output("ipconfig", text=True, errors="ignore")
            for line in out.splitlines():
                if "Default Gateway" in line and line.strip().split(":")[-1].strip():
                    return line.split(":")[-1].strip()
        elif sys.platform == "darwin":
            out = subprocess.check_output(["route", "-n", "get", "default"], text=True)
            for line in out.splitlines():
                if "gateway:" in line:
                    return line.split()[-1]
        else:
            out = subprocess.check_output(["ip", "route"], text=True)
            for line in out.splitlines():
                if line.startswith("default"):
                    return line.split()[2]
    except Exception:
        pass
    return None


def port_open(ip, port, timeout=0.8):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        return s.connect_ex((ip, port)) == 0
    finally:
        s.close()


def try_stream(url):
    cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG, [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 4000])
    ok, frame = cap.read() if cap.isOpened() else (False, None)
    cap.release()
    return ok and frame is not None, (frame.shape if ok and frame is not None else None)


def main():
    gw = default_gateway()
    ips = ([gw] if gw else []) + [ip for ip in CANDIDATE_IPS if ip != gw]
    print(f"Default gateway (probably the drone): {gw}\n")

    for ip in ips:
        open_ports = [p for p in CANDIDATE_PORTS if port_open(ip, p)]
        if not open_ports:
            continue
        print(f"[{ip}] open TCP ports: {open_ports}")
        for tpl in URL_TEMPLATES:
            url = tpl.format(ip=ip)
            ok, shape = try_stream(url)
            print(f"   {'OK ' if ok else '-- '} {url}" + (f"  frame {shape}" if ok else ""))
            if ok:
                print(f"\nWorking stream found. Run:\n   python drone_detect.py {url}")
                return
    print(
        "\nNo standard RTSP/HTTP stream found. The drone probably uses a custom UDP\n"
        "protocol. Next step: capture the KY UFO app's traffic (PCAPdroid on Android)\n"
        "and send me the gateway IP, open ports and a short capture."
    )


if __name__ == "__main__":
    main()
