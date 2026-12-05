#!/usr/bin/env python3
"""First-boot Wi-Fi provisioning for VinylWallConfig.

If the Pi has no network connection, open a hotspot and serve a small web form
(captive portal) where a phone can enter Wi-Fi credentials and, optionally,
the Spotify API credentials. Requires NetworkManager (Raspberry Pi OS Bookworm+).
"""
import html
import os
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

APP_DIR = os.environ.get("VWC_DIR", "/opt/VinylWallConfig")
ENV_FILE = os.path.join(APP_DIR, ".env")
HOTSPOT_NAME = "VWC-Hotspot"
HOTSPOT_SSID = os.environ.get("VWC_HOTSPOT_SSID", "VinylWall-Setup")
HOTSPOT_PASSWORD = os.environ.get("VWC_HOTSPOT_PASSWORD", "vinylwall")
IFACE = os.environ.get("VWC_WIFI_IFACE", "wlan0")
PORT = int(os.environ.get("VWC_PORTAL_PORT", "80"))
WAIT_FOR_NETWORK = int(os.environ.get("VWC_WAIT_SECONDS", "40"))

PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>VinylWall setup</title><style>
body{{font-family:sans-serif;max-width:420px;margin:1em auto;padding:0 1em}}
input,select,button{{width:100%;padding:.7em;margin:.3em 0 1em;box-sizing:border-box;font-size:1em}}
</style></head><body><h2>VinylWall setup</h2>{body}</body></html>"""

FORM = """<form method="post" action="/connect">
<h3>Wi-Fi</h3>
<label>Network</label>
<select name="ssid_select">{options}</select>
<label>Or hidden network name</label><input name="ssid_manual" autocapitalize="off">
<label>Password</label><input name="password" type="password">
<h3>Spotify (optional)</h3>
<label>Client ID</label><input name="spotify_id" value="{sid}" autocapitalize="off">
<label>Client secret</label><input name="spotify_secret" type="password">
<button type="submit">Connect</button></form>"""


def run(*cmd, check=False):
    return subprocess.run(cmd, capture_output=True, text=True, check=check)


def connected():
    out = run("nmcli", "-t", "-f", "TYPE,STATE", "device").stdout
    for line in out.splitlines():
        typ, _, state = line.partition(":")
        if typ in ("wifi", "ethernet") and state == "connected":
            if typ == "wifi" and HOTSPOT_NAME in run(
                "nmcli", "-t", "-f", "NAME", "connection", "show", "--active"
            ).stdout.split():
                continue
            return True
    return False


def scan():
    run("nmcli", "device", "wifi", "rescan", "ifname", IFACE)
    time.sleep(3)
    out = run("nmcli", "-t", "-f", "SSID,SIGNAL", "device", "wifi", "list", "ifname", IFACE).stdout
    best = {}
    for line in out.splitlines():
        ssid, _, sig = line.rpartition(":")
        if ssid and sig.isdigit():
            best[ssid] = max(best.get(ssid, 0), int(sig))
    return sorted(best, key=best.get, reverse=True)


def start_hotspot():
    run("nmcli", "connection", "delete", HOTSPOT_NAME)
    r = run("nmcli", "device", "wifi", "hotspot", "ifname", IFACE, "con-name", HOTSPOT_NAME,
            "ssid", HOTSPOT_SSID, "password", HOTSPOT_PASSWORD)
    print(r.stdout, r.stderr, flush=True)
    return r.returncode == 0


def stop_hotspot():
    run("nmcli", "connection", "down", HOTSPOT_NAME)
    run("nmcli", "connection", "delete", HOTSPOT_NAME)


def read_env():
    env = {}
    if os.path.exists(ENV_FILE):
        for line in open(ENV_FILE):
            if "=" in line and not line.lstrip().startswith("#"):
                k, _, v = line.rstrip("\n").partition("=")
                env[k] = v
    return env


def write_env(updates):
    lines = open(ENV_FILE).read().splitlines() if os.path.exists(ENV_FILE) else []
    seen = set()
    for i, line in enumerate(lines):
        k = line.partition("=")[0]
        if k in updates:
            lines[i] = f"{k}={updates[k]}"
            seen.add(k)
    lines += [f"{k}={v}" for k, v in updates.items() if k not in seen]
    with open(ENV_FILE, "w") as f:
        f.write("\n".join(lines) + "\n")


class Portal:
    done = threading.Event()
    ssids = []
    message = ""


def apply(ssid, password, spotify):
    time.sleep(2)  # let the HTTP response reach the phone
    if spotify:
        write_env(spotify)
    stop_hotspot()
    time.sleep(2)
    cmd = ["nmcli", "device", "wifi", "connect", ssid, "ifname", IFACE]
    if password:
        cmd += ["password", password]
    r = run(*cmd)
    print(r.stdout, r.stderr, flush=True)
    if r.returncode == 0:
        Portal.done.set()
    else:
        Portal.message = f"Could not connect to {ssid}. Check the password and try again."
        start_hotspot()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, body, code=200):
        data = PAGE.format(body=body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        # Any URL shows the form so captive-portal probes open it on the phone.
        opts = "".join(f"<option>{html.escape(s)}</option>" for s in Portal.ssids)
        sid = html.escape(read_env().get("SPOTIPY_CLIENT_ID", "").replace("YOUR_SPOTIFY_CLIENT_ID", ""))
        msg = f"<p><b>{html.escape(Portal.message)}</b></p>" if Portal.message else ""
        self.send(msg + FORM.format(options=opts, sid=sid))

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        f = {k: v[0] for k, v in parse_qs(self.rfile.read(n).decode()).items()}
        ssid = f.get("ssid_manual", "").strip() or f.get("ssid_select", "")
        if not ssid:
            return self.send("<p>Please choose a network.</p><a href='/'>Back</a>", 400)
        host = socket.gethostname()
        spotify = {}
        if f.get("spotify_id") and f.get("spotify_secret"):
            spotify = {
                "SPOTIPY_CLIENT_ID": f["spotify_id"].strip(),
                "SPOTIPY_CLIENT_SECRET": f["spotify_secret"].strip(),
                "SPOTIPY_REDIRECT_URI": f"https://{host}.local/login",
                "CSRF_TRUSTED_ORIGINS": f"https://{host}.local",
            }
        Portal.message = ""
        self.send(f"<p>Connecting to <b>{html.escape(ssid)}</b>…</p>"
                  f"<p>Reconnect your phone to your normal Wi-Fi, then open "
                  f"<b>https://{host}.local/</b> in a minute. If the hotspot "
                  f"reappears, the password was wrong.</p>")
        threading.Thread(target=apply, args=(ssid, f.get("password", ""), spotify), daemon=True).start()


def main():
    for _ in range(WAIT_FOR_NETWORK):
        if connected():
            print("Network already connected; nothing to do.")
            return
        time.sleep(1)
    Portal.ssids = scan()
    if not start_hotspot():
        raise SystemExit("Could not start hotspot")
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"Portal up: join '{HOTSPOT_SSID}' (password '{HOTSPOT_PASSWORD}')", flush=True)
    Portal.done.wait()
    server.shutdown()


if __name__ == "__main__":
    main()
