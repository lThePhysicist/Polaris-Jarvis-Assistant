"""Client for our GNOME Shell extension (polaris/gnome_ext/polaris-shell@polaris).

On Wayland normal programs cannot see other windows, grab the screen or inject keys; the extension runs inside
the compositor and offers that over D-Bus. Every function returns None/False when the extension is not there,
so callers can fall back (X11 tools, pynput, PIL) - nothing here raises.
"""
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time

log = logging.getLogger("polaris.gshell")

UUID = "polaris-shell@polaris"
_SRC = os.path.join(os.path.dirname(os.path.dirname(__file__)), "gnome_ext", UUID)
_DST = os.path.join(os.path.expanduser("~"), ".local", "share", "gnome-shell", "extensions", UUID)
_PATH, _IFACE, _BUS = "/org/polaris/Shell", "org.polaris.Shell", "org.gnome.Shell"

_lock = threading.Lock()
_conn = None
_ok_until = 0.0          # cache of the last availability check
_ok = False


def is_wayland():
    return os.environ.get("XDG_SESSION_TYPE") == "wayland" or bool(os.environ.get("WAYLAND_DISPLAY"))


def _call(method, sig=None, *args, timeout=4):
    """Raw call; raises on any failure."""
    global _conn
    from jeepney import DBusAddress, new_method_call, MessageType
    from jeepney.io.blocking import open_dbus_connection
    addr = DBusAddress(_PATH, bus_name=_BUS, interface=_IFACE)
    with _lock:
        if _conn is None:
            _conn = open_dbus_connection(bus="SESSION")
        try:
            reply = _conn.send_and_get_reply(new_method_call(addr, method, sig, args), timeout=timeout)
        except Exception:
            try:
                _conn.close()
            finally:
                _conn = None
            raise
    if reply.header.message_type == MessageType.error:
        raise RuntimeError(f"{method}: {reply.body}")
    return reply.body


def available():
    """True when the extension answers (checked at most every 20 s)."""
    global _ok, _ok_until
    if time.monotonic() < _ok_until:
        return _ok
    try:
        _ok = _call("Version", timeout=1)[0] >= 1
    except Exception:
        _ok = False
    _ok_until = time.monotonic() + 20
    return _ok


def call(method, sig=None, *args, timeout=4, default=None):
    if not available():
        return default
    try:
        body = _call(method, sig, *args, timeout=timeout)
        return body[0] if len(body) == 1 else (body or True)
    except Exception as e:
        log.debug("shell %s failed: %s", method, e)
        return default


# ---------- windows ----------
def list_windows():
    s = call("ListWindows")
    return json.loads(s) if s else None


def focused_window():
    s = call("FocusedWindow")
    return json.loads(s) if s else None


def window_action(wid, action):
    return bool(call("WindowAction", "ts", int(wid), action, default=False))


def move_resize(wid, x, y, w, h):
    return bool(call("MoveResize", "tiiii", int(wid), int(x), int(y), int(w), int(h), default=False))


def work_area():
    s = call("WorkArea")
    return json.loads(s) if s else None


# ---------- screen ----------
def screenshot(bbox=None):
    """PIL image of the whole desktop or bbox=(left, top, right, bottom); None if unavailable."""
    if not available():
        return None
    import tempfile
    from PIL import Image
    fd, path = tempfile.mkstemp(prefix="polaris_shot_", suffix=".png")
    os.close(fd)
    try:
        x, y, w, h = (bbox[0], bbox[1], bbox[2] - bbox[0], bbox[3] - bbox[1]) if bbox else (0, 0, 0, 0)
        if not call("Screenshot", "siiii", path, int(x), int(y), int(w), int(h), timeout=10, default=False):
            return None
        img = Image.open(path)
        img.load()
        return img
    except Exception as e:
        log.debug("screenshot failed: %s", e)
        return None
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


# ---------- clipboard ----------
def get_clipboard():
    return call("GetClipboard", timeout=2)


def set_clipboard(text):
    return call("SetClipboard", "s", text, default=False) is not False


# ---------- input ----------
def key(keysym, pressed):
    return call("Key", "ub", int(keysym), bool(pressed), default=False) is not False


def pointer_move(x, y):
    return call("PointerMove", "dd", float(x), float(y), default=False) is not False


def pointer_button(button, pressed):
    return call("PointerButton", "ub", int(button), bool(pressed), default=False) is not False


def scroll(ticks):
    return call("Scroll", "i", int(ticks), default=False) is not False


# ---------- global hotkeys ----------
def listen_accelerators(accels, on_fire):
    """Grabs GTK-syntax accelerators and calls on_fire(accel) in a thread. Returns the grabbed list or None."""
    got = call("GrabAccelerators", "as", list(accels))
    if got is None:
        return None

    def loop():
        from jeepney import MatchRule
        from jeepney.bus_messages import message_bus
        from jeepney.io.blocking import open_dbus_connection
        rule = MatchRule(type="signal", interface=_IFACE, member="Accelerator", path=_PATH)
        while True:
            try:
                conn = open_dbus_connection(bus="SESSION")
                conn.send_and_get_reply(message_bus.AddMatch(rule))
                with conn.filter(rule) as q:
                    while True:
                        msg = conn.recv_until_filtered(q)
                        try:
                            on_fire(msg.body[0])
                        except Exception:
                            log.exception("hotkey handler failed")
            except Exception as e:
                log.debug("accelerator listener restarting: %s", e)
                time.sleep(5)
                call("GrabAccelerators", "as", list(accels))   # shell restarted (re-login) -> grab again

    threading.Thread(target=loop, daemon=True, name="gshell-hotkeys").start()
    return got


# ---------- install ----------
def _shell_major():
    try:
        out = subprocess.run(["gnome-shell", "--version"], capture_output=True, text=True, timeout=5).stdout
        m = re.search(r"(\d+)", out)
        return m.group(1) if m else None
    except Exception:
        return None


def ensure_installed():
    """Copy the extension into ~/.local/share/gnome-shell/extensions (when changed), list the running GNOME
    version in its metadata (a newer GNOME then does not reject it as 'outdated') and enable it.
    Returns a short status string for the log."""
    if not shutil.which("gnome-extensions"):
        return "not GNOME"
    try:
        with open(os.path.join(_SRC, "metadata.json"), encoding="utf-8") as fh:
            meta = json.load(fh)
        major = _shell_major()
        if major and major not in meta["shell-version"]:
            meta["shell-version"].append(major)
        os.makedirs(_DST, exist_ok=True)
        changed = False
        with open(os.path.join(_SRC, "extension.js"), encoding="utf-8") as fh:
            js = fh.read()
        for name, data in (("extension.js", js), ("metadata.json", json.dumps(meta, indent=2) + "\n")):
            p = os.path.join(_DST, name)
            try:
                with open(p, encoding="utf-8") as fh:
                    if fh.read() == data:
                        continue
            except OSError:
                pass
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(data)
            changed = True
        subprocess.run(["gnome-extensions", "enable", UUID], capture_output=True, timeout=10)
        if available():
            return "active" + (" (updated files load after the next login)" if changed else "")
        return "installed; log out and back in once to load it" if is_wayland() else "installed"
    except Exception as e:
        return f"install failed: {e}"
