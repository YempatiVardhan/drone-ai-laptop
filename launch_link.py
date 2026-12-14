"""
launch_link.py - lets the AI Ready School Drone page start Drone AI.

A web page cannot run a program, but it can open a link that Windows hands to
one. Drone AI registers the droneai:// link for the current Windows user each
time it starts (no admin rights; the path follows the folder if it is moved).
The Drone page's "Start Drone AI" button opens droneai://start, Chrome asks
"Open Drone AI?", and Windows starts DroneAI.exe with the link as its argument.

What the link can do: start Drone AI, nothing else. Any website could open a
droneai:// link, so its text is thrown away, never read as options; and the
helper it starts still answers only the app's own sites (web_access.py).

Run from source, register with:  python app_main.py --register-link
Remove the link with:            python launch_link.py --remove
"""
import os
import socket
import sys

SCHEME = "droneai"
KEY = rf"Software\Classes\{SCHEME}"
HELPER_PORT = 8000


def is_link_arg(arg):
    return arg.lower().startswith(SCHEME + ":")


def split_link_args(argv):
    """argv without any droneai: link, and whether the app was started by one."""
    rest = [a for a in argv if not is_link_arg(a)]
    return rest, len(rest) != len(argv)


def open_command(argv0=None, frozen=None, python=None):
    """The command Windows runs for a droneai:// link: this exe (or this script
    under this Python), with the link as one quoted argument."""
    frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    if frozen:
        return f'"{os.path.abspath(argv0 or sys.executable)}" "%1"'
    script = os.path.abspath(argv0 or os.path.join(os.path.dirname(os.path.abspath(__file__)), "app_main.py"))
    return f'"{python or sys.executable}" "{script}" "%1"'


def register(command, winreg=None):
    """Point droneai:// at `command` for this Windows user. Returns True if it
    changed anything. Never fatal: without the link the teacher just starts
    DroneAI.exe by hand, as before."""
    if winreg is None:
        if os.name != "nt":
            return False
        import winreg  # noqa: PLC0415
    try:
        cmd_key = KEY + r"\shell\open\command"
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, cmd_key) as k:
                if winreg.QueryValueEx(k, "")[0] == command:
                    return False
        except OSError:
            pass
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, KEY) as k:
            winreg.SetValueEx(k, "", 0, winreg.REG_SZ, "URL:Drone AI")
            winreg.SetValueEx(k, "URL Protocol", 0, winreg.REG_SZ, "")
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, cmd_key) as k:
            winreg.SetValueEx(k, "", 0, winreg.REG_SZ, command)
        return True
    except OSError as e:
        print(f"(Could not set up the Start Drone AI button: {e})")
        return False


def remove(winreg=None):
    if winreg is None:
        import winreg  # noqa: PLC0415
    for sub in (r"\shell\open\command", r"\shell\open", r"\shell", ""):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, KEY + sub)
        except OSError:
            pass


def helper_running(port=HELPER_PORT, timeout=0.5):
    """Something already answers on the helper's port (usually Drone AI itself)."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


if __name__ == "__main__":
    if "--remove" in sys.argv:
        remove()
        print("droneai:// link removed.")
    else:
        print("register:", register(open_command()))
