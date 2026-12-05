"""Keyboard / mouse / screen-grab / global-hotkey layer with the same API as pynput.

Callers do `from polaris.skills.keyinput import Controller, Key` instead of `from pynput.keyboard import ...`.
GNOME (Wayland or X11) with our shell extension -> keys go through the compositor (gshell), so they reach native
Wayland apps too. Otherwise -> pynput (Windows, X11, or Wayland without the extension: XWayland apps only).
"""
import contextlib
import logging
import time

from pynput.keyboard import Key, KeyCode  # noqa: F401  (re-exported; on Linux Key values carry X keysyms)
from pynput.mouse import Button

from polaris.skills import gshell

log = logging.getLogger("polaris.keyinput")


def keysym(k):
    """pynput Key / KeyCode / single character -> X keysym (what Mutter's virtual keyboard takes)."""
    if isinstance(k, Key):
        k = k.value
    if isinstance(k, KeyCode):
        if k.char:
            k = k.char
        elif k.vk:
            return int(k.vk)
    if isinstance(k, str) and len(k) == 1:
        cp = ord(k)
        if k == "\n":
            return 0xFF0D                     # Return
        if k == "\t":
            return 0xFF09
        return cp if 0x20 <= cp <= 0x7E or 0xA0 <= cp <= 0xFF else 0x01000000 + cp
    raise ValueError(f"unknown key {k!r}")


class Controller:
    """pynput.keyboard.Controller look-alike."""

    def __init__(self):
        self._px = None

    def _pynput(self):
        if self._px is None:
            from pynput.keyboard import Controller as _C
            self._px = _C()
        return self._px

    def press(self, k):
        if not (gshell.available() and gshell.key(keysym(k), True)):
            self._pynput().press(k)

    def release(self, k):
        if not (gshell.available() and gshell.key(keysym(k), False)):
            self._pynput().release(k)

    def tap(self, k):
        self.press(k)
        self.release(k)

    @contextlib.contextmanager
    def pressed(self, *keys):
        for k in keys:
            self.press(k)
        try:
            yield
        finally:
            for k in reversed(keys):
                self.release(k)

    def type(self, text):
        if not gshell.available():
            self._pynput().type(text)
            return
        for ch in text:
            if ch == "\r":
                continue
            self.tap(ch)
            time.sleep(0.004)          # some apps drop keys sent back to back


class MouseController:
    """The parts of pynput.mouse.Controller that Polaris uses: position (set), click, scroll."""

    def __init__(self):
        self._px = None

    def _pynput(self):
        if self._px is None:
            from pynput.mouse import Controller as _C
            self._px = _C()
        return self._px

    @property
    def position(self):
        return self._pynput().position

    @position.setter
    def position(self, xy):
        if not (gshell.available() and gshell.pointer_move(*xy)):
            self._pynput().position = xy

    def click(self, button=Button.left, count=1):
        num = {Button.left: 1, Button.middle: 2, Button.right: 3}.get(button, 1)
        if gshell.available():
            for _ in range(count):
                gshell.pointer_button(num, True)
                gshell.pointer_button(num, False)
            return
        self._pynput().click(button, count)

    def scroll(self, dx, dy):
        if not (dy and gshell.available() and gshell.scroll(int(dy))):
            self._pynput().scroll(dx, dy)


def grab(bbox=None, all_screens=True):
    """Screenshot as a PIL image (whole desktop, or bbox=(left, top, right, bottom)).
    Wayland: PIL/X11 grabbing returns errors or black frames, so the shell extension is tried first."""
    img = gshell.screenshot(bbox)
    if img is not None:
        return img
    from PIL import ImageGrab
    try:
        return ImageGrab.grab(bbox=bbox, all_screens=all_screens)
    except OSError as e:
        if gshell.is_wayland():
            raise RuntimeError("Screen capture on Wayland needs the Polaris shell extension "
                               "(log out and back in once after the first start).") from e
        raise


def _to_gtk(combo):
    """pynput hotkey '<ctrl>+<shift>+<f8>' -> GTK accelerator '<Control><Shift>F8'."""
    mods = {"ctrl": "<Control>", "shift": "<Shift>", "alt": "<Alt>", "cmd": "<Super>", "super": "<Super>"}
    out, last = "", ""
    for part in combo.lower().split("+"):
        p = part.strip().strip("<>")
        if p in mods:
            out += mods[p]
        else:
            last = p.upper() if len(p) > 1 and p[0] == "f" and p[1:].isdigit() else p
    return out + last


class GlobalHotKeys:
    """pynput.keyboard.GlobalHotKeys look-alike. Through the shell extension the combos work in every app
    (pynput on Wayland only sees keys typed into XWayland windows)."""

    def __init__(self, mapping):
        self._mapping = dict(mapping)
        self._px = None

    def start(self):
        gtk = {_to_gtk(k): fn for k, fn in self._mapping.items()}
        got = gshell.listen_accelerators(gtk.keys(), lambda a: gtk.get(a, lambda: None)())
        if got is not None:
            missing = set(gtk) - set(got)
            if missing:
                log.warning("hotkeys already taken by another app: %s", ", ".join(sorted(missing)))
            log.info("global hotkeys via GNOME shell: %d", len(got))
            return
        from pynput import keyboard
        self._px = keyboard.GlobalHotKeys(self._mapping)
        self._px.start()

    def stop(self):
        if self._px:
            self._px.stop()
        else:
            gshell.call("GrabAccelerators", "as", [])
