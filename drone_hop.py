"""
drone_hop.py - first REAL flight from the laptop: short hover + small turns + land.

PROPS ON. Open space (empty room or outdoors without wind), 3 m clear all
around, people away. Laptop on FLOW-UFO WiFi, KY UFO app closed.
    python drone_hop.py

Sequence: takeoff -> hover 4 s -> turn right 1.5 s -> hover -> turn left 1.5 s
          -> hover -> land -> motors off.
Ctrl+C at ANY time = EMERGENCY STOP (motors cut, the drone drops from its
hover height - keep it low and over a soft floor if you can).
"""
import time
from drone_control import Drone

d = Drone(speed=1)
if not d.start():
    raise SystemExit("No reply from the drone. Check WiFi and that the phone app is closed.")
d.enable_control()


def hold(seconds, label, **sticks):
    print(f"  {label} ({seconds}s)")
    t0 = time.time()
    while time.time() - t0 < seconds:
        d.set_sticks(**sticks)
        time.sleep(0.05)
    d.hover()


try:
    input("\nProps on, area clear? Press Enter to TAKE OFF (Ctrl+C = emergency stop)...")
    d.takeoff()
    hold(5, "climbing / hover")
    hold(1.5, "turn right", yaw=0.5)
    hold(2, "hover")
    hold(1.5, "turn left", yaw=-0.5)
    hold(2, "hover")
    d.land()
    print("  landing...")
    time.sleep(6)
    d.emergency_stop()          # make sure motors are off once on the ground
    time.sleep(1.5)
    print("\nDone. Tell Claude: did it hover steadily, did it turn right then left, did it land?")
except KeyboardInterrupt:
    print("\nCtrl+C - EMERGENCY STOP")
    d.emergency_stop()
    time.sleep(2)
finally:
    d.stop()
