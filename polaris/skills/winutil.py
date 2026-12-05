"""Window / clipboard / shell helpers. Windows = user32 via ctypes; Linux = our GNOME shell extension (gshell, Wayland-safe), falling back to wmctrl/xdotool/xclip (X11), gio.
Every caller goes through these functions so the skills themselves stay platform-neutral."""
import os
import subprocess
import sys
import time
import psutil
from polaris.skills.keyinput import Controller, Key

IS_WIN = sys.platform == "win32"
BROWSERS = {"msedge", "microsoft-edge", "chrome", "google-chrome", "chromium", "firefox", "brave", "opera",
            "vivaldi", "iexplore"}

# CREATE_NO_WINDOW for subprocess on Windows; 0 elsewhere (the flag does not exist on Linux)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _run(cmd, timeout=3):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except Exception:
        return ""


if IS_WIN:
    import ctypes
    import ctypes.wintypes as wt

    _WM_CLOSE = 0x0010
    _u = ctypes.windll.user32
    _ENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    _u.EnumWindows.argtypes = [_ENUMPROC, wt.LPARAM]
    _u.IsWindowVisible.argtypes = [wt.HWND]
    _u.GetWindowTextLengthW.argtypes = [wt.HWND]
    _u.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    _u.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    _u.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    _u.SetForegroundWindow.argtypes = [wt.HWND]
    _u.GetForegroundWindow.restype = wt.HWND
    _u.IsIconic.argtypes = [wt.HWND]
    _u.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
    _u.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT]
    _u.MonitorFromWindow.restype = wt.HANDLE
    _u.MonitorFromWindow.argtypes = [wt.HWND, wt.DWORD]

    class _MI(ctypes.Structure):
        _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]

    def list_windows():
        """Görünür pencereler: [(hwnd, başlık, pid), ...]"""
        out = []

        def cb(hwnd, _):
            try:
                if _u.IsWindowVisible(hwnd):
                    n = _u.GetWindowTextLengthW(hwnd)
                    if n > 0:
                        buf = ctypes.create_unicode_buffer(n + 1)
                        _u.GetWindowTextW(hwnd, buf, n + 1)
                        pid = wt.DWORD()
                        _u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                        out.append((hwnd, buf.value, pid.value))
            except Exception:
                pass
            return True

        proc = _ENUMPROC(cb)
        _u.EnumWindows(proc, 0)
        return out

    def foreground():
        return _u.GetForegroundWindow()

    def post_close(hwnd):
        """Pencereye nazikçe 'kapat' mesajı yollar (kaydet uyarısı çıkabilir)."""
        _u.PostMessageW(hwnd, _WM_CLOSE, 0, 0)

    def focus(hwnd):
        """Pencereyi öne alır, gerçekten öne geldiyse True döner."""
        if _u.IsIconic(hwnd):
            _u.ShowWindow(hwnd, 9)
        _u.keybd_event(0x12, 0, 0, 0)          # Alt tuşu: Windows'un ön plana alma kilidini aşar
        _u.keybd_event(0x12, 0, 2, 0)
        _u.SetForegroundWindow(hwnd)
        time.sleep(0.25)
        fg = _u.GetForegroundWindow()
        return fg is not None and int(fg) == int(hwnd)

    def maximize(hwnd):
        _u.ShowWindow(hwnd, 3)

    def minimize(hwnd):
        _u.ShowWindow(hwnd, 6)

    def restore(hwnd):
        _u.ShowWindow(hwnd, 9)

    def work_area(hwnd):
        mi = _MI(); mi.cbSize = ctypes.sizeof(_MI)
        _u.GetMonitorInfoW(_u.MonitorFromWindow(hwnd, 2), ctypes.byref(mi))
        r = mi.rcWork
        return r.left, r.top, r.right - r.left, r.bottom - r.top

    def move(hwnd, x, y, w, h):
        _u.SetWindowPos(hwnd, None, x, y, w, h, 0x0004 | 0x0040)

    def foreground_rect():
        """((left, top, right, bottom), title) of the active window, or (None, "")."""
        hwnd = _u.GetForegroundWindow()
        r = wt.RECT()
        if not hwnd or not _u.GetWindowRect(hwnd, ctypes.byref(r)):
            return None, ""
        n = _u.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(n + 1)
        _u.GetWindowTextW(hwnd, buf, n + 1)
        return (r.left, r.top, r.right, r.bottom), buf.value

else:
    # GNOME shell extension first (works on Wayland and X11, sees native Wayland windows); X11 tools as fallback.
    from polaris.skills import gshell

    def list_windows():
        """Visible windows: [(window id, title, pid), ...]. Desktop/shell surfaces are skipped."""
        wins = gshell.list_windows()
        if wins is not None:
            return [(w["id"], w["title"], w["pid"]) for w in wins]
        out = []
        for line in _run(["wmctrl", "-lp"]).splitlines():
            parts = line.split(None, 4)
            if len(parts) < 4:
                continue
            wid, desk, pid = parts[0], parts[1], parts[2]
            title = parts[4] if len(parts) > 4 else ""
            if desk == "-1":                    # sticky shell windows (desktop icons, panels)
                continue
            try:
                out.append((int(wid, 16), title, int(pid)))
            except ValueError:
                pass
        return out

    def foreground():
        if gshell.available():
            w = gshell.focused_window()
            return w["id"] if w else None
        s = _run(["xdotool", "getactivewindow"]).strip()
        return int(s) if s.isdigit() else None

    def post_close(wid):
        """Ask the window to close (it may show a 'save changes?' dialog)."""
        if not gshell.window_action(wid, "close"):
            _run(["wmctrl", "-ic", hex(int(wid))])

    def focus(wid):
        """Raise and focus the window; True if it really became the active one."""
        if not gshell.window_action(wid, "activate"):
            _run(["wmctrl", "-ia", hex(int(wid))])
        time.sleep(0.25)
        fg = foreground()
        return fg is not None and int(fg) == int(wid)

    def maximize(wid):
        if not gshell.window_action(wid, "maximize"):
            _run(["wmctrl", "-ir", hex(int(wid)), "-b", "add,maximized_vert,maximized_horz"])

    def minimize(wid):
        if not gshell.window_action(wid, "minimize"):
            _run(["xdotool", "windowminimize", str(int(wid))])

    def restore(wid):
        if not gshell.window_action(wid, "restore"):
            _run(["wmctrl", "-ir", hex(int(wid)), "-b", "remove,maximized_vert,maximized_horz,fullscreen"])
            _run(["wmctrl", "-ia", hex(int(wid))])

    def work_area(wid=None):
        a = gshell.work_area()
        if a:
            return a["x"], a["y"], a["w"], a["h"]
        vals = _run(["xprop", "-root", "_NET_WORKAREA"]).split("=", 1)[-1].replace(",", " ").split()
        try:
            x, y, w, h = (int(v) for v in vals[:4])
            return x, y, w, h
        except ValueError:
            return 0, 0, 1920, 1080

    def move(wid, x, y, w, h):
        if not gshell.move_resize(wid, x, y, w, h):
            _run(["wmctrl", "-ir", hex(int(wid)), "-e", f"0,{x},{y},{w},{h}"])

    def foreground_rect():
        """((left, top, right, bottom), title) of the active window, or (None, "")."""
        if gshell.available():
            w = gshell.focused_window()
            if not w:
                return None, ""
            return (w["x"], w["y"], w["x"] + w["w"], w["y"] + w["h"]), w["title"]
        wid = foreground()
        if not wid:
            return None, ""
        geo = {}
        for line in _run(["xdotool", "getwindowgeometry", "--shell", str(wid)]).splitlines():
            k, _, v = line.partition("=")
            geo[k] = v
        try:
            x, y, w, h = int(geo["X"]), int(geo["Y"]), int(geo["WIDTH"]), int(geo["HEIGHT"])
        except (KeyError, ValueError):
            return None, ""
        title = _run(["xdotool", "getwindowname", str(wid)]).strip()
        return (x, y, x + w, y + h), title


def proc_base(pid):
    try:
        return os.path.splitext(psutil.Process(pid).name())[0].lower()
    except Exception:
        return ""


def close_tabs(match, max_tabs=15):
    """Başlığında `match` geçen tarayıcı sekmelerini Ctrl+W ile tek tek kapatır.
    Sadece tarayıcı pencerelerine dokunur, pencere gerçekten öne gelmezse durur."""
    q = match.lower().strip()
    if len(q) < 3:
        return 0
    kb, closed = Controller(), 0
    for _ in range(max_tabs):
        wins = [w for w in list_windows() if q in w[1].lower() and proc_base(w[2]) in BROWSERS]
        if not wins or not focus(wins[0][0]):
            break
        kb.press(Key.ctrl)
        kb.press("w")
        kb.release("w")
        kb.release(Key.ctrl)
        closed += 1
        time.sleep(0.5)
    return closed


# ---------- shell: open / reveal / trash / lock / special folders ----------
def open_path(path):
    """Open a file, folder or URL with the default app (os.startfile on Windows, xdg-open on Linux)."""
    if IS_WIN:
        os.startfile(path)
    else:
        subprocess.Popen(["xdg-open", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)


def reveal(path):
    """Show the file selected in the file manager."""
    if IS_WIN:
        subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        return
    path = os.path.abspath(path)
    try:                                       # GNOME Files / Nautilus and most others implement this D-Bus call
        subprocess.run(["gdbus", "call", "--session", "--dest", "org.freedesktop.FileManager1",
                        "--object-path", "/org/freedesktop/FileManager1",
                        "--method", "org.freedesktop.FileManager1.ShowItems",
                        f"['file://{path}']", ""], capture_output=True, timeout=3, check=True)
    except Exception:
        open_path(os.path.dirname(path) if os.path.isfile(path) else path)


def desktop_dir():
    if IS_WIN:
        import ctypes
        from ctypes import wintypes
        buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x0010, None, 0, buf) == 0 and buf.value:
            return buf.value
    else:
        d = _run(["xdg-user-dir", "DESKTOP"]).strip()
        if d and os.path.isdir(d):
            return d
    return os.path.join(os.path.expanduser("~"), "Desktop")


def lock_screen():
    if IS_WIN:
        import ctypes
        ctypes.windll.user32.LockWorkStation()
    else:
        if subprocess.run(["loginctl", "lock-session"], capture_output=True).returncode != 0:
            subprocess.run(["xdg-screensaver", "lock"], capture_output=True)


def _trash_dirs():
    base = os.path.join(os.environ.get("XDG_DATA_HOME", os.path.expanduser("~/.local/share")), "Trash")
    return os.path.join(base, "files"), os.path.join(base, "info")


def to_trash(path):
    """Move to the Recycle Bin / Trash (restorable). True on success."""
    if IS_WIN:
        from polaris.skills.filemgr import to_recycle_bin
        return to_recycle_bin(path)
    return subprocess.run(["gio", "trash", path], capture_output=True).returncode == 0


def trash_size():
    """(bytes, item count) in the Trash."""
    files, _ = _trash_dirs()
    total, n = 0, 0
    try:
        for name in os.listdir(files):
            n += 1
            p = os.path.join(files, name)
            if os.path.isdir(p) and not os.path.islink(p):
                for root, _d, fs in os.walk(p):
                    for f in fs:
                        try:
                            total += os.lstat(os.path.join(root, f)).st_size
                        except OSError:
                            pass
            else:
                try:
                    total += os.lstat(p).st_size
                except OSError:
                    pass
    except OSError:
        pass
    return total, n


def empty_trash():
    subprocess.run(["gio", "trash", "--empty"], capture_output=True)


# ---------- clipboard ----------
def get_clipboard():
    if IS_WIN:
        from polaris.skills.textops import _win_get_clipboard
        return _win_get_clipboard()
    from polaris.skills import gshell
    t = gshell.get_clipboard()                 # Wayland: xclip only sees the XWayland clipboard
    return t if t is not None else _run(["xclip", "-selection", "clipboard", "-o"], timeout=2)


def set_clipboard(text):
    if IS_WIN:
        from polaris.skills.textops import _win_set_clipboard
        return _win_set_clipboard(text)
    from polaris.skills import gshell
    if gshell.set_clipboard(text):
        return True
    try:
        p = subprocess.Popen(["xclip", "-selection", "clipboard", "-i"], stdin=subprocess.PIPE,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        p.communicate(text.encode("utf-8"), timeout=2)
        return p.returncode == 0
    except Exception:
        return False
