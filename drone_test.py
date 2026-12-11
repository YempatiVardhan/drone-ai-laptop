"""
drone_test.py - props-OFF bench test (v2).

!!! PROPELLERS OFF !!!  Laptop on FLOW-UFO WiFi, KY UFO app closed, drone flat.
    python drone_test.py

Stronger stick inputs than v1 so changes are audible. Ends with EMERGENCY STOP
(land can't finish with props off - the drone never feels a touchdown).
Ctrl+C at any time = emergency stop.
"""
import time
from drone_control import Drone


def step(msg):
    input(f"\n>>> {msg}\n    Press Enter (Ctrl+C = emergency stop)...")


def hold(seconds, **sticks):
    t0 = time.time()
    while time.time() - t0 < seconds:
        d.set_sticks(**sticks)
        time.sleep(0.05)
    d.hover()


d = Drone(speed=3)          # 100% speed setting = biggest stick range
if not d.start():
    raise SystemExit("No reply from the drone. Check WiFi and that the phone app is closed.")
d.enable_control()

try:
    step("1/5 TAKEOFF (props OFF!) - motors spin up. Wait until they settle.")
    d.takeoff()
    time.sleep(4)

    step("2/5 THROTTLE UP full for 2 s - ALL motors should get clearly louder.")
    hold(2, throttle=1.0)
    time.sleep(1)

    step("3/5 YAW RIGHT full for 2 s - listen for a pitch change.")
    hold(2, yaw=1.0)
    time.sleep(1)

    step("4/5 FORWARD full for 2 s - listen for a pitch change.")
    hold(2, pitch=1.0)
    time.sleep(1)

    step("5/5 STOP MOTORS (emergency stop).")
    d.emergency_stop()
    time.sleep(2)
    print("\nDone. Tell Claude which of steps 2-4 changed the motor sound.")
except KeyboardInterrupt:
    print("\nCtrl+C - EMERGENCY STOP")
    d.emergency_stop()
    time.sleep(2)
finally:
    d.stop()
