"""Jarvis cloud (Supabase): notes and reminders shared with the phone, and commands sent from the phone to the PC.

Security
- Your password is never stored. `python -m polaris.cloud login` asks for it once, signs in, and keeps only the
  session refresh token, encrypted with Windows DPAPI (only your Windows account can decrypt it); on Linux it is
  kept in the GNOME keyring (Secret Service, unlocked with your login) via `secret-tool`.
- Row Level Security on the server: rows are visible only to your account.
- Privacy mode blocks this like every other network access.
- Only note/reminder/command text goes to the cloud. Never audio, never transcripts of other speech."""
import base64
import getpass
import json
import logging
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

log = logging.getLogger("polaris.cloud")
URL = "https://qmnxooigacnudpknrdzg.supabase.co"
ANON = ("eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6InFtbnhvb2lnYWNudWRwa25yZHpnIiwicm9sZSI6"
        "ImFub24iLCJpYXQiOjE3OTM0ODI0MDksImV4cCI6MjEwOTA1ODQwOX0.t7bKeaHAeXyHvt1zVFqOECSI7ndPiHfEKhXd9IRbkXI")
TOKEN_FILE = os.path.join(os.path.expanduser("~"), ".jarvis_cache", "cloud_session.bin")

IS_WIN = sys.platform == "win32"
_KEYRING = ["service", "polaris-cloud", "key", "refresh_token"]

if IS_WIN:
    import ctypes
    import ctypes.wintypes as wt

    # ---------- DPAPI: encrypt the session for this Windows user only ----------
    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

def _dpapi(data: bytes, encrypt: bool) -> bytes:
    src = _Blob(len(data), ctypes.cast(ctypes.create_string_buffer(data, len(data)), ctypes.POINTER(ctypes.c_char)))
    out = _Blob()
    fn = ctypes.windll.crypt32.CryptProtectData if encrypt else ctypes.windll.crypt32.CryptUnprotectData
    if not fn(ctypes.byref(src), None, None, None, None, 0, ctypes.byref(out)):
        raise OSError("DPAPI failed")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)

def _save_session(sess):
    if not IS_WIN:                                       # GNOME keyring: nothing secret is written to disk by us
        subprocess.run(["secret-tool", "store", "--label=Polaris cloud session", *_KEYRING],
                       input=sess["refresh_token"].encode(), check=True, timeout=10)
        os.makedirs(os.path.dirname(TOKEN_FILE), exist_ok=True)
        with open(TOKEN_FILE, "wb") as fh:                # marker only (Cloud.enabled); the token is in the keyring
            fh.write(b"keyring")
        return
    os.makedirs(os.path.dirname(TOKEN_FILE), exist_ok=True)
    with open(TOKEN_FILE, "wb") as fh:
        fh.write(_dpapi(json.dumps({"refresh_token": sess["refresh_token"]}).encode(), True))

def _load_refresh():
    if not IS_WIN:
        try:
            out = subprocess.run(["secret-tool", "lookup", *_KEYRING], capture_output=True, timeout=10).stdout
            return out.decode().strip() or None
        except Exception:
            return None
    try:
        with open(TOKEN_FILE, "rb") as fh:
            return json.loads(_dpapi(fh.read(), False))["refresh_token"]
    except Exception:
        return None

# ---------- HTTP ----------
def _req(method, path, body=None, token=None, extra=None, timeout=12):
    headers = {"apikey": ANON, "Authorization": f"Bearer {token or ANON}", "Content-Type": "application/json"}
    headers.update(extra or {})
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(URL + path, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    return json.loads(raw) if raw else None

def _q(v):
    return urllib.parse.quote(v, safe="")             # '+' in timestamps must not turn into a space

def _auth(grant, body):
    return _req("POST", f"/auth/v1/token?grant_type={grant}", body)

class Cloud:
    """Thread-safe client. Disabled (all calls no-ops) until you log in once."""
    def __init__(self):
        self._lock = threading.Lock()
        self._access, self._exp = None, 0.0

    @property
    def enabled(self):
        return os.path.exists(TOKEN_FILE)

    def _token(self):
        with self._lock:
            if self._access and time.time() < self._exp - 60:
                return self._access
            rt = _load_refresh()
            if not rt:
                return None
            sess = _auth("refresh_token", {"refresh_token": rt})
            _save_session(sess)                          # refresh tokens rotate: keep the new one
            self._access, self._exp = sess["access_token"], time.time() + sess.get("expires_in", 3600)
            return self._access

    def _call(self, method, path, body=None, extra=None):
        from polaris.core import privacy
        if privacy.is_private() or not self.enabled:
            return None
        try:
            return _req(method, path, body, self._token(), extra)
        except Exception as e:
            self.failures = getattr(self, "failures", 0) + 1
            if self.failures <= 3 or self.failures % 20 == 0:   # don't flood the log while the server is unhappy
                log.warning("cloud %s %s failed (%d): %s", method, path.split("?")[0], self.failures, e)
            return None

    # ---------- data ----------
    def _insert(self, table, row):
        out = self._call("POST", f"/rest/v1/{table}", row, {"Prefer": "return=representation"})
        return out[0] if out else None

    def add_note(self, text):
        return self._insert("notes", {"text": text, "source": "pc"})

    def add_reminder(self, text, due_ts):
        due = datetime.fromtimestamp(due_ts, timezone.utc).isoformat()
        return self._insert("reminders", {"text": text, "due_at": due, "source": "pc"})

    def notes(self, limit=25):
        return self._call("GET", f"/rest/v1/notes?select=text,created_at&order=created_at.desc&limit={limit}") or []

    def due_reminders(self):
        now = _q(datetime.now(timezone.utc).isoformat())
        return self._call("GET", "/rest/v1/reminders?select=id,text,due_at&done=eq.false&source=eq.phone"
                                 f"&due_at=lte.{now}&order=due_at") or []

    def upcoming_reminders(self, hours=24):
        now = datetime.now(timezone.utc)
        end = datetime.fromtimestamp(now.timestamp() + hours * 3600, timezone.utc)
        return self._call("GET", "/rest/v1/reminders?select=text,due_at&done=eq.false"
                                 f"&due_at=gte.{_q(now.isoformat())}&due_at=lte.{_q(end.isoformat())}&order=due_at") or []

    def mark_reminder_done(self, rid):
        return self._call("PATCH", f"/rest/v1/reminders?id=eq.{rid}", {"done": True})

    def pending_commands(self):
        return self._call("GET", "/rest/v1/commands?select=id,text&target=eq.pc&status=eq.pending&order=created_at") or []

    def finish_command(self, cid, ok=True, result=""):
        return self._call("PATCH", f"/rest/v1/commands?id=eq.{cid}",
                          {"status": "done" if ok else "failed", "result": result[:500],
                           "done_at": datetime.now(timezone.utc).isoformat()})

    # ---------- background sync ----------
    def start(self, post_command, announce, interval=5.0):
        """Phone -> PC: runs commands sent from the phone and speaks reminders created on the phone when due."""
        if not self.enabled:
            log.info("cloud: not logged in (run: python -m polaris.cloud login)")
            return

        def loop():
            log.info("cloud sync on")
            while True:
                before = getattr(self, "failures", 0)
                try:
                    for c in self.pending_commands():
                        self.finish_command(c["id"], True, "received by PC")
                        post_command(c["text"])
                    for r in self.due_reminders():
                        self.mark_reminder_done(r["id"])
                        announce(f"Reminder: {r['text']}.", {"kind": "stat", "title": "Reminder", "value": "Now",
                                                             "text": r["text"]})
                except Exception:
                    log.exception("cloud sync")
                    self.failures = getattr(self, "failures", 0) + 1
                if getattr(self, "failures", 0) > before:       # errors this round: back off 5 -> 10 -> ... -> 300 s
                    self._wait = min(300.0, max(interval, getattr(self, "_wait", interval) * 2))
                else:
                    if getattr(self, "failures", 0):
                        log.info("cloud sync recovered")
                    self.failures, self._wait = 0, interval
                time.sleep(getattr(self, "_wait", interval))
        threading.Thread(target=loop, daemon=True, name="cloud").start()

CLOUD = Cloud()

def login():
    email = input("Supabase e-mail: ").strip()
    pw = getpass.getpass("Password (hidden, never saved): ")
    try:
        sess = _auth("password", {"email": email, "password": pw})
    except urllib.error.HTTPError as e:
        print("Login failed:", e.read().decode(errors="replace")[:200])
        return
    _save_session(sess)
    print("Logged in. Session saved encrypted", "(Windows DPAPI) to " + TOKEN_FILE if IS_WIN else "in the GNOME keyring")
    print("Test note:", "ok" if Cloud().add_note("Jarvis PC connected") is not None else "failed")
    os.utime(__file__)                     # the supervisor sees a change and restarts Jarvis with the cloud on
    print("Jarvis restarts in a few seconds with the cloud connected.")

if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "logout":
        try:
            os.remove(TOKEN_FILE)
        except OSError:
            pass
        if not IS_WIN:
            subprocess.run(["secret-tool", "clear", *_KEYRING], capture_output=True)
        print("Logged out; session deleted.")
    else:
        login()
