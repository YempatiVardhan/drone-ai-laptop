"""
web_access.py - who may talk to the drone helper's web server.

Two kinds of page use it:
  * the helper's own phone page (http://192.168.137.1:8000 or http://127.0.0.1:8000),
  * the AI Ready School "Drone" tool, opened in a browser on this laptop, which
    calls http://127.0.0.1:8000 from https://app.aireadyschool.com (or learnia.ai).

Any other website open on the laptop must not be able to fly the drone, so:
  * the Host header must be an IP address or "localhost" (blocks DNS rebinding,
    where an attacker's domain is made to point at 127.0.0.1),
  * a request that carries an Origin header must come from the page's own
    address or from one of the app's sites.
The browser only lets the app read the answers because of the CORS headers below.
Extra origins (e.g. a staging site) can be added with the DRONE_APP_ORIGINS
environment variable, comma-separated.
"""
import ipaddress
import os
from urllib.parse import urlsplit

APP_ORIGINS = {
    "https://app.aireadyschool.com",   # where the app is served
    "https://aireadyschool.com",
    "https://www.aireadyschool.com",
    "https://learnia.ai",
    "https://www.learnia.ai",
    "http://localhost:3000",          # the app's dev server
    "http://127.0.0.1:3000",
}
APP_ORIGINS |= {o.strip().rstrip("/") for o in os.environ.get("DRONE_APP_ORIGINS", "").split(",") if o.strip()}


def _hostname(host_header):
    """'127.0.0.1:8000' -> '127.0.0.1', '[::1]:8000' -> '::1'."""
    if not host_header:
        return ""
    try:
        return (urlsplit("//" + host_header).hostname or "").lower()
    except ValueError:
        return ""


def host_allowed(host_header):
    name = _hostname(host_header)
    if name == "localhost":
        return True
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return False


def origin_allowed(origin, host_header):
    """No Origin (same-origin GET, curl) is fine; otherwise it must be the page's
    own address or one of the app's sites."""
    if not origin:
        return True
    origin = origin.rstrip("/").lower()
    if origin in APP_ORIGINS:
        return True
    return origin in (f"http://{(host_header or '').lower()}", f"https://{(host_header or '').lower()}")


def request_allowed(origin, host_header):
    return host_allowed(host_header) and origin_allowed(origin, host_header)


def cors_headers(origin, host_header):
    """Headers that let an allowed app page read the answer (and pass Chrome's
    local-network check). Empty for same-origin or refused requests."""
    if not origin or not request_allowed(origin, host_header):
        return []
    return [
        ("Access-Control-Allow-Origin", origin),
        ("Vary", "Origin"),
        ("Access-Control-Allow-Methods", "GET, POST, OPTIONS"),
        ("Access-Control-Allow-Headers", "Content-Type"),
        ("Access-Control-Allow-Private-Network", "true"),
        ("Access-Control-Max-Age", "600"),
    ]


if __name__ == "__main__":       # python web_access.py  -> quick self-test
    ok = [
        (None, "127.0.0.1:8000"),
        ("http://127.0.0.1:8000", "127.0.0.1:8000"),
        ("http://192.168.137.1:8000", "192.168.137.1:8000"),
        ("https://aireadyschool.com", "127.0.0.1:8000"),
        ("https://app.aireadyschool.com", "127.0.0.1:8000"),
        ("https://learnia.ai", "localhost:8000"),
        ("http://localhost:3000", "127.0.0.1:8000"),
    ]
    refused = [
        ("https://evil.example", "127.0.0.1:8000"),
        ("http://evil.example:8000", "evil.example:8000"),     # DNS rebinding
        (None, "evil.example:8000"),
        ("null", "127.0.0.1:8000"),
        ("https://aireadyschool.com.evil.example", "127.0.0.1:8000"),
        ("https://evil-app.aireadyschool.com.example", "127.0.0.1:8000"),
    ]
    for o, h in ok:
        assert request_allowed(o, h), (o, h)
    for o, h in refused:
        assert not request_allowed(o, h), (o, h)
    assert cors_headers("https://aireadyschool.com", "127.0.0.1:8000")
    assert cors_headers("https://app.aireadyschool.com", "127.0.0.1:8000")
    assert not cors_headers("https://evil.example", "127.0.0.1:8000")
    print("web_access: all checks passed")
