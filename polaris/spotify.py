"""Spotify (Premium) control through the official Web API.

Setup once (free):
 1. https://developer.spotify.com/dashboard -> Create app. Redirect URI: http://127.0.0.1:8765/callback
    (APIs: Web API). Copy the Client ID into SPOTIFY_CLIENT_ID in polaris/core/config.py.
 2. .venv\\Scripts\\python.exe -m polaris.spotify login   (a browser window asks you to allow it)
The login uses PKCE (no client secret). The refresh token is stored encrypted with Windows DPAPI."""
import base64
import hashlib
import json
import logging
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("polaris.spotify")
REDIRECT = "http://127.0.0.1:8765/callback"
SCOPES = ("user-read-playback-state user-modify-playback-state user-read-currently-playing user-library-modify "
          "user-library-read playlist-read-private playlist-modify-private playlist-modify-public")
TOKEN_FILE = os.path.join(os.path.expanduser("~"), ".jarvis_cache", "spotify_session.bin")

def _client_id():
    from polaris.core.config import Config
    return Config().SPOTIFY_CLIENT_ID

def _post_token(data):
    req = urllib.request.Request("https://accounts.spotify.com/api/token", data=urllib.parse.urlencode(data).encode(),
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())

def _save(refresh):
    from polaris.cloud import _dpapi
    os.makedirs(os.path.dirname(TOKEN_FILE), exist_ok=True)
    with open(TOKEN_FILE, "wb") as fh:
        fh.write(_dpapi(json.dumps({"refresh_token": refresh}).encode(), True))

def _load():
    from polaris.cloud import _dpapi
    try:
        with open(TOKEN_FILE, "rb") as fh:
            return json.loads(_dpapi(fh.read(), False))["refresh_token"]
    except Exception:
        return None

class Spotify:
    def __init__(self):
        self._lock = threading.Lock()
        self._access, self._exp = None, 0.0

    @property
    def enabled(self):
        return bool(_client_id()) and os.path.exists(TOKEN_FILE)

    def _token(self):
        with self._lock:
            if self._access and time.time() < self._exp - 60:
                return self._access
            rt = _load()
            if not rt:
                raise RuntimeError("Spotify isn't connected")
            d = _post_token({"grant_type": "refresh_token", "refresh_token": rt, "client_id": _client_id()})
            if d.get("refresh_token"):
                _save(d["refresh_token"])
            self._access, self._exp = d["access_token"], time.time() + d.get("expires_in", 3600)
            return self._access

    def api(self, method, path, body=None, query=None):
        from polaris.core import privacy
        if privacy.is_private():
            raise RuntimeError("privacy mode")
        url = "https://api.spotify.com/v1" + path + ("?" + urllib.parse.urlencode(query) if query else "")
        req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": "Bearer " + self._token(), "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                raw = r.read()
            return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            msg = e.read().decode(errors="replace")[:200]
            raise RuntimeError(f"{e.code} {msg}")

    # ---------- helpers ----------
    def search(self, q, kind="track"):
        d = self.api("GET", "/search", query={"q": q, "type": kind, "limit": 1})
        items = d.get(kind + "s", {}).get("items", [])
        return items[0] if items else None

    def ensure_device(self):
        devs = self.api("GET", "/me/player/devices").get("devices", [])
        active = [d for d in devs if d.get("is_active")]
        if active:
            return active[0]["id"]
        if not devs:                                          # open the Spotify app and wait for it to register
            from polaris.skills import winutil
            winutil.open_path("spotify:")
            for _ in range(12):
                time.sleep(1)
                devs = self.api("GET", "/me/player/devices").get("devices", [])
                if devs:
                    break
        if not devs:
            return None
        pc = next((d for d in devs if d.get("type") == "Computer"), devs[0])
        self.api("PUT", "/me/player", {"device_ids": [pc["id"]], "play": False})
        return pc["id"]

    def play(self, q, kind="track"):
        item = self.search(q, kind)
        if not item:
            return None
        dev = self.ensure_device()
        body = {"uris": [item["uri"]]} if kind == "track" else {"context_uri": item["uri"]}
        self.api("PUT", "/me/player/play", body, {"device_id": dev} if dev else None)
        who = ", ".join(a["name"] for a in item.get("artists", [])[:2])
        return item["name"] + (f" by {who}" if who and kind == "track" else "")

    def current(self):
        d = self.api("GET", "/me/player/currently-playing")
        return d.get("item") if d else None

SPOTIFY = Spotify()

def login():
    cid = _client_id()
    if not cid:
        print("Put your Spotify app's Client ID into SPOTIFY_CLIENT_ID in polaris/core/config.py first.")
        return
    verifier = secrets.token_urlsafe(64)[:100]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    url = "https://accounts.spotify.com/authorize?" + urllib.parse.urlencode({
        "client_id": cid, "response_type": "code", "redirect_uri": REDIRECT, "scope": SCOPES,
        "code_challenge_method": "S256", "code_challenge": challenge, "state": state})
    from http.server import BaseHTTPRequestHandler, HTTPServer
    got = {}

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            got.update({k: v[0] for k, v in q.items()})
            self.send_response(200); self.end_headers()
            self.wfile.write(b"<h2>Jarvis is connected to Spotify. You can close this tab.</h2>")

        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 8765), H)
    import webbrowser
    webbrowser.open(url)
    print("Allow Jarvis in the browser window...")
    while "code" not in got and "error" not in got:
        srv.handle_request()
    if got.get("state") != state or "code" not in got:
        print("Login failed:", got.get("error"))
        return
    d = _post_token({"grant_type": "authorization_code", "code": got["code"], "redirect_uri": REDIRECT,
                     "client_id": cid, "code_verifier": verifier})
    _save(d["refresh_token"])
    print("Spotify connected. Try: 'Hey Jarvis, play Daft Punk'.")
    os.utime(__file__)                                       # supervisor restarts Jarvis with Spotify on

if __name__ == "__main__":
    login()
