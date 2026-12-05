"""Window layout by voice: 'put Edge on the left and VS Code on the right', 'maximize this', 'minimize Spotify'."""
from polaris.core.text import fold
from polaris.skills import winutil
from polaris.skills.base import Skill, Result

def find_window(name):
    """Visible top-level window of an app by spoken name ('edge', 'vs code', 'spotify'); 'this' = the active one."""
    key = fold(name or "").strip()
    if key in ("", "this", "it", "this window", "the window", "current window"):
        return winutil.foreground()
    from polaris.skills.apps import CloseApp
    try:
        procs = CloseApp._targets(name)
    except Exception:
        procs = {}
    wins = [h for h, t, pid in winutil.list_windows() if t.strip() and (pid in procs or key in fold(t))]
    return wins[0] if wins else None

_POS = {"left": (0, 0, .5, 1), "right": (.5, 0, .5, 1), "top": (0, 0, 1, .5), "bottom": (0, .5, 1, .5),
        "top left": (0, 0, .5, .5), "top right": (.5, 0, .5, .5), "bottom left": (0, .5, .5, .5),
        "bottom right": (.5, .5, .5, .5), "center": (.15, .1, .7, .8)}

def place(hwnd, where):
    winutil.restore(hwnd)                                    # restore if maximized/minimized
    x, y, w, h = winutil.work_area(hwnd)
    fx, fy, fw, fh = _POS[where]
    winutil.move(hwnd, int(x + fx * w), int(y + fy * h), int(fw * w), int(fh * h))

class WindowLayout(Skill):
    name = "window.layout"
    description = "Arrange windows: put an app left/right/top/bottom/corner/center, maximize, minimize, restore, or two apps side by side"
    risk = "none"
    params = {"app": "app name or 'this'", "where": "left|right|top|bottom|top left|...|center|maximize|minimize|restore",
              "app2": "optional second app (goes to the other half)"}

    def run(self, args):
        app, where = args.get("app") or "this", fold(args.get("where") or "").strip()
        hwnd = find_window(app)
        if not hwnd:
            return Result(False, f"I can't find a {app} window.")
        if where in ("maximize", "maximise", "full screen", "fullscreen"):
            winutil.maximize(hwnd)
        elif where in ("minimize", "minimise", "hide"):
            winutil.minimize(hwnd)
            return Result(True, "Minimized.")
        elif where == "restore":
            winutil.restore(hwnd)
        elif where in _POS:
            place(hwnd, where)
        else:
            return Result(False, "Left, right, maximize or minimize?")
        winutil.focus(hwnd)
        if args.get("app2"):
            h2 = find_window(args["app2"])
            if not h2:
                return Result(False, f"I placed {app}, but I can't find {args['app2']}.")
            other = {"left": "right", "right": "left", "top": "bottom", "bottom": "top"}.get(where, "right")
            place(h2, other)
            return Result(True, f"{app.title()} on the {where}, {args['app2'].title()} on the {other}.")
        return Result(True, "Done.")
