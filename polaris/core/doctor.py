"""Startup self-check for Linux: what the desktop offers and which features fall back.

After an OS upgrade (e.g. Ubuntu 24.04 X11 -> 26.04 Wayland-only GNOME) this log block says at once what broke,
instead of features failing silently one by one.  Run by hand:  .venv/bin/python -m polaris.core.doctor
"""
import logging
import os
import platform
import shutil
import sys

log = logging.getLogger("polaris.doctor")

# tool -> what needs it (only matters when the shell extension is missing / on X11)
_TOOLS = {"pactl": "volume", "gio": "open apps, trash", "xdg-open": "open files", "loginctl": "lock screen",
          "secret-tool": "cloud login", "wmctrl": "X11 window fallback", "xdotool": "X11 window fallback",
          "xclip": "X11 clipboard fallback"}


def prepare_qt_env():
    """Call BEFORE QApplication. On Wayland Qt windows cannot stay on top or place themselves (protocol rule),
    so the overlay/stage run through XWayland where Mutter still honours those hints."""
    if sys.platform.startswith("linux") and os.environ.get("WAYLAND_DISPLAY") and os.environ.get("DISPLAY") \
            and "QT_QPA_PLATFORM" not in os.environ:
        os.environ["QT_QPA_PLATFORM"] = "xcb"


def check(install=True):
    """Logs a short report; returns dict name -> bool."""
    if not sys.platform.startswith("linux"):
        return {}
    from polaris.skills import gshell
    res = {}
    try:
        with open("/etc/os-release", encoding="utf-8") as fh:
            osr = dict(line.rstrip().split("=", 1) for line in fh if "=" in line)
        distro = osr.get("PRETTY_NAME", "?").strip('"')
    except OSError:
        distro = "?"
    session = os.environ.get("XDG_SESSION_TYPE", "?")
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "?")
    log.info("system: %s, kernel %s, %s session, %s, Python %s, Qt platform %s", distro, platform.release(),
             session, desktop, platform.python_version(), os.environ.get("QT_QPA_PLATFORM", "default"))
    if install and "GNOME" in desktop.upper():
        log.info("shell extension: %s", gshell.ensure_installed())
    res["shell_extension"] = gshell.available()
    wayland = gshell.is_wayland()
    if wayland and not res["shell_extension"]:
        log.warning("Wayland without the Polaris shell extension: window control, screenshots, typing and global "
                    "hotkeys only reach XWayland apps. Log out and back in once to load the extension.")
    missing = [f"{t} ({why})" for t, why in _TOOLS.items() if not shutil.which(t)]
    if missing:
        log.warning("missing tools: %s", ", ".join(missing))
    for mod in ("jeepney", "PySide6.QtWebEngineWidgets", "onnxruntime", "faster_whisper"):
        try:
            __import__(mod)
            res[mod] = True
        except Exception as e:                                     # noqa: BLE001
            res[mod] = False
            log.warning("python module %s failed: %s", mod, e)
    return res


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    prepare_qt_env()
    r = check()
    print({k: ("ok" if v else "MISSING") for k, v in r.items()})
