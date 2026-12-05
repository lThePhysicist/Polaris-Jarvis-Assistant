"""File management by voice: find, list biggest files/folders, clean junk, and act on results
("open the second one", "delete it", "move it to the desktop"). Deleting always goes to the Recycle Bin."""
import os
import re
import shutil
import subprocess
import time
from polaris.core.text import fold
from polaris.skills import winutil
from polaris.skills.winutil import IS_WIN

if IS_WIN:
    import ctypes
    import ctypes.wintypes as wt
from polaris.skills.base import Skill, Result

HOME = os.path.expanduser("~")
PLACES = {"desktop": "Desktop", "documents": "Documents", "downloads": "Downloads", "pictures": "Pictures",
          "photos": "Pictures", "videos": "Videos", "music": "Music", "home": ""}
KINDS = {"pdf": (".pdf",), "word": (".doc", ".docx"), "document": (".doc", ".docx", ".pdf", ".txt", ".odt", ".rtf", ".md"),
         "excel": (".xls", ".xlsx", ".csv"), "spreadsheet": (".xls", ".xlsx", ".csv"), "powerpoint": (".ppt", ".pptx"),
         "presentation": (".ppt", ".pptx"), "photo": (".jpg", ".jpeg", ".png", ".heic", ".webp", ".gif", ".bmp"),
         "image": (".jpg", ".jpeg", ".png", ".heic", ".webp", ".gif", ".bmp", ".svg"), "picture": (".jpg", ".jpeg", ".png", ".heic", ".webp"),
         "screenshot": (".png", ".jpg"), "video": (".mp4", ".mkv", ".mov", ".avi", ".webm"), "music": (".mp3", ".wav", ".flac", ".m4a"),
         "song": (".mp3", ".wav", ".flac", ".m4a"), "zip": (".zip", ".rar", ".7z"), "archive": (".zip", ".rar", ".7z", ".tar", ".gz"),
         "installer": (".exe", ".msi"), "code": (".py", ".js", ".ts", ".cpp", ".c", ".java", ".html", ".css"),
         "python": (".py",), "3d": (".glb", ".gltf", ".stl", ".obj", ".ply", ".fbx")}
SKIP = {"appdata", "node_modules", ".git", "__pycache__", ".venv", "venv", "$recycle.bin", "windows", "program files",
        "program files (x86)", "programdata", ".cache", "site-packages"}

def _roots(folder=None):
    if folder:
        sub = PLACES.get(fold(folder).strip())
        if sub is not None:
            cands = [os.path.join(HOME, sub), os.path.join(HOME, "OneDrive", sub)]
            return [c for c in cands if os.path.isdir(c)] or [HOME]
        if os.path.isdir(folder):
            return [folder]
    return [HOME]

def _walk(roots, max_entries=250_000, max_s=12.0, skip=SKIP):
    """Fast iterative scandir. Yields (path, size, mtime) for files."""
    t0, n = time.time(), 0
    stack = list(roots)
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    n += 1
                    if n > max_entries or time.time() - t0 > max_s:
                        return
                    try:
                        if e.is_dir(follow_symlinks=False):
                            if e.name.lower() not in skip and not e.name.startswith("."):
                                stack.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            st = e.stat(follow_symlinks=False)
                            yield e.path, st.st_size, st.st_mtime
                    except OSError:
                        continue
        except OSError:
            continue

def human(n):
    for u in ("bytes", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return f"{n:.0f} {u}" if u == "bytes" else f"{n:.1f} {u}"
        n /= 1024

def _speak_name(p):
    return os.path.splitext(os.path.basename(p))[0][:40]

def _card(title, paths, extra=None):
    lines = []
    for i, p in enumerate(paths[:10]):
        try:
            st = os.stat(p)
            info = f"{human(st.st_size)} · {time.strftime('%d %b %Y', time.localtime(st.st_mtime))}"
        except OSError:
            info = ""
        lines.append(f"{i + 1}. {os.path.basename(p)}   {info}\n    {os.path.dirname(p).replace(HOME, '~')}")
    if extra:
        lines.append(extra)
    return {"kind": "info", "title": title, "text": "\n".join(lines)}

# ---------- recycle bin (undo-able delete) ----------
if IS_WIN:
    class _SHFILEOP(ctypes.Structure):
        _fields_ = [("hwnd", wt.HWND), ("wFunc", wt.UINT), ("pFrom", wt.LPCWSTR), ("pTo", wt.LPCWSTR),
                    ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", wt.BOOL), ("hNameMappings", ctypes.c_void_p),
                    ("lpszProgressTitle", wt.LPCWSTR)]

    def to_recycle_bin(path):
        op = _SHFILEOP(None, 3, path + "\0\0", None, 0x0040 | 0x0010 | 0x0004 | 0x0400, False, None, None)
        return ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) == 0

    class _SHQUERYRBINFO(ctypes.Structure):
        _fields_ = [("cbSize", wt.DWORD), ("i64Size", ctypes.c_longlong), ("i64NumItems", ctypes.c_longlong)]

    def recycle_bin_size():
        info = _SHQUERYRBINFO(ctypes.sizeof(_SHQUERYRBINFO), 0, 0)
        ctypes.windll.shell32.SHQueryRecycleBinW(None, ctypes.byref(info))
        return info.i64Size, info.i64NumItems

    def empty_recycle_bin():
        ctypes.windll.shell32.SHEmptyRecycleBinW(None, None, 0x1 | 0x2 | 0x4)
else:
    def to_recycle_bin(path):
        return winutil.to_trash(path)

    def recycle_bin_size():
        return winutil.trash_size()

    def empty_recycle_bin():
        winutil.empty_trash()

def _temp_files(older_h=24):
    cut = time.time() - older_h * 3600
    out = []
    if IS_WIN:
        temp_roots = {os.environ.get("TEMP", ""), os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Temp")}
    else:                                     # per-user caches that are safe to drop (not /tmp: other programs live there)
        temp_roots = {os.path.join(HOME, ".cache", "thumbnails")}
    for root in temp_roots:
        if root and os.path.isdir(root):
            out += [(p, s) for p, s, m in _walk([root], max_entries=200_000, max_s=8, skip=set()) if m < cut]
    return out

# ---------- skills ----------
class FindFiles(Skill):
    name = "files.find"
    description = "Find files by name, type (pdf, photo, video...), folder and time (today, this week, latest)"
    risk = "none"
    slow = True
    params = {"query": "words in the name (optional)", "kind": "pdf|photo|video|document|...", "folder": "desktop|downloads|...",
              "when": "today|yesterday|week|month", "latest": "true to pick the newest", "open": "true to open the first hit"}

    def __init__(self, ctx, show):
        self.ctx, self.show = ctx, show

    def run(self, args):
        q = [w for w in fold(args.get("query") or "").split() if w not in ("file", "files", "the", "my", "a")]
        kind = fold(args.get("kind") or "").strip().rstrip("s")
        exts = KINDS.get(kind) or KINDS.get(kind + "s") or ()
        since = {"today": 1, "yesterday": 2, "week": 7, "month": 31}.get(fold(args.get("when") or ""), None)
        cut = time.time() - since * 86400 if since else 0
        hits = []
        for p, s, m in _walk(_roots(args.get("folder"))):
            b = fold(os.path.basename(p))
            if exts and not b.endswith(exts):
                continue
            if m < cut or (q and not all(w in b for w in q)):
                continue
            hits.append((m, p))
        if not hits:
            return Result(False, "I couldn't find any matching files.")
        hits.sort(reverse=True)
        paths = [p for _, p in hits[:20]]
        self.ctx.files = paths
        if str(args.get("open")).lower() == "true" or str(args.get("latest")).lower() == "true" and str(args.get("open")).lower() != "false":
            winutil.open_path(paths[0])
            return Result(True, f"Opening {_speak_name(paths[0])}.")
        self.show(_card(f"Files // {len(hits)} found", paths))
        more = f" The newest is {_speak_name(paths[0])}." if paths else ""
        return Result(True, f"I found {len(hits)} file{'s' if len(hits) != 1 else ''}.{more} Say 'open number one' or 'show it in folder'.")

class LargestFiles(Skill):
    name = "files.largest"
    description = "List the biggest files (or folders) taking up disk space"
    risk = "none"
    slow = True
    params = {"folder": "where to look (default: your user folder)", "folders": "true to rank folders instead"}

    def __init__(self, ctx, show):
        self.ctx, self.show = ctx, show

    def run(self, args):
        roots = _roots(args.get("folder"))
        files, dirs = [], {}
        base = roots[0]
        for p, s, m in _walk(roots, max_entries=500_000, max_s=20):
            files.append((s, p))
            rel = os.path.relpath(p, base).split(os.sep)
            if len(rel) > 1:
                top = os.path.join(base, rel[0], rel[1]) if len(rel) > 2 else os.path.join(base, rel[0])
                dirs[top] = dirs.get(top, 0) + s
        if str(args.get("folders")).lower() == "true":
            top = sorted(dirs.items(), key=lambda kv: -kv[1])[:10]
            self.ctx.files = [p for p, _ in top]
            self.show({"kind": "info", "title": "Biggest folders",
                       "text": "\n".join(f"{i + 1}. {p.replace(HOME, '~')}   {human(s)}" for i, (p, s) in enumerate(top))})
            return Result(True, "Biggest folders: " + ", ".join(f"{os.path.basename(p)} {human(s)}" for p, s in top[:3]) + ".")
        files.sort(reverse=True)
        top = files[:10]
        self.ctx.files = [p for _, p in top]
        total = sum(s for s, _ in top)
        free = shutil.disk_usage(base).free
        self.show(_card("Biggest files", self.ctx.files, f"\nTop 10 = {human(total)}   ·   free on disk: {human(free)}"))
        return Result(True, f"Your biggest file is {_speak_name(top[0][1])} at {human(top[0][0])}. The top ten add up to "
                            f"{human(total)}. Say 'delete number 2' or 'show number 1 in folder'.")

class CleanJunk(Skill):
    name = "files.clean"
    description = "Free disk space: delete old temporary files and empty the Recycle Bin (asks first, says how much)"
    risk = "high"
    slow = True
    params = {"what": "all | temp | recycle"}

    def describe(self, args):
        what = args.get("what") or "all"
        parts, self._plan = [], {}
        if what in ("all", "temp"):
            t = _temp_files()
            self._plan["temp"] = t
            parts.append(f"{human(sum(s for _, s in t))} of temporary files")
        if what in ("all", "recycle"):
            size, n = recycle_bin_size()
            self._plan["recycle"] = size
            parts.append(f"{human(size)} in the Recycle Bin ({n} items)")
        return "I can free " + " and ".join(parts) + ". Go ahead?"

    def run(self, args):
        plan = getattr(self, "_plan", None) or (self.describe(args) and self._plan)
        freed = 0
        for p, s in plan.get("temp", []):
            try:
                os.remove(p)
                freed += s
            except OSError:
                pass                                      # in use: skip
        if "recycle" in plan and plan["recycle"]:
            empty_recycle_bin()
            freed += plan["recycle"]
        self._plan = {}
        free = shutil.disk_usage(HOME).free
        return Result(True, f"Done. I freed about {human(freed)}. You now have {human(free)} free.")

class FileAction(Skill):
    name = "files.act"
    description = "Open a file from the last list, or show it in its folder"
    risk = "none"
    params = {"action": "open|reveal|delete|move|copy|rename", "index": "1-based number in the last list (default 1)",
              "dest": "desktop|documents|downloads|folder path, or the new name for rename"}

    def __init__(self, ctx):
        self.ctx = ctx

    def _path(self, args):
        files = getattr(self.ctx, "files", None) or []
        try:
            i = int(args.get("index") or 1) - 1
        except ValueError:
            i = 0
        return files[i] if 0 <= i < len(files) else None

    def describe(self, args):
        p = self._path(args)
        n = os.path.basename(p) if p else "that file"
        a = args.get("action", "open")
        return {"delete": f"I'll move {n} to the Recycle Bin.", "move": f"I'll move {n} to {args.get('dest')}.",
                "copy": f"I'll copy {n} to {args.get('dest')}.", "rename": f"I'll rename {n} to {args.get('dest')}."}.get(a, f"I'll {a} {n}.")

    def run(self, args):
        p = self._path(args)
        if not p or not os.path.exists(p):
            return Result(False, "I don't have that file. Find or list files first.")
        a = args.get("action", "open")
        if self.risk == "none" and a not in ("open", "reveal"):
            return Result(False, "Say it again as a change, for example 'delete number two'.")
        if a == "open":
            winutil.open_path(p)
            return Result(True, f"Opening {_speak_name(p)}.")
        if a == "reveal":
            winutil.reveal(p)
            return Result(True, "Here it is.")
        if a == "delete":
            return Result(True, "Moved to the Recycle Bin.") if to_recycle_bin(p) else Result(False, "I couldn't delete it.")
        if a in ("move", "copy"):
            d = _roots(args.get("dest"))[0] if args.get("dest") else None
            if not d:
                return Result(False, "Where to?")
            target = os.path.join(d, os.path.basename(p))
            (shutil.move if a == "move" else (shutil.copytree if os.path.isdir(p) else shutil.copy2))(p, target)
            if a == "move":
                self.ctx.files[self.ctx.files.index(p)] = target
            return Result(True, f"{'Moved' if a == 'move' else 'Copied'} to {os.path.basename(d) or 'your home folder'}.")
        if a == "rename":
            new = re.sub(r'[<>:"/\\|?*]', "", str(args.get("dest") or "")).strip()
            if not new:
                return Result(False, "What should the new name be?")
            if not os.path.splitext(new)[1]:
                new += os.path.splitext(p)[1]
            target = os.path.join(os.path.dirname(p), new)
            os.rename(p, target)
            self.ctx.files[self.ctx.files.index(p)] = target
            return Result(True, f"Renamed to {new}.")
        return Result(False, "I can't do that with files.")

class MakeFolder(Skill):
    name = "files.mkdir"
    description = "Create a new folder (on the desktop by default)"
    risk = "low"
    params = {"name": "folder name", "where": "desktop|documents|downloads"}

    def __init__(self, ctx):
        self.ctx = ctx

    def run(self, args):
        name = re.sub(r'[<>:"/\\|?*]', "", str(args.get("name") or "")).strip()
        if not name:
            return Result(False, "What should the folder be called?")
        path = os.path.join(_roots(args.get("where") or "desktop")[0], name)
        os.makedirs(path, exist_ok=True)
        self.ctx.files = [path]
        return Result(True, f"Created the folder {name}.")

class FileChange(FileAction):
    """Same as files.act but for changes (delete/move/copy/rename): always asks first."""
    name = "files.change"
    description = "Change a file from the last list: delete (to Recycle Bin), move, copy or rename it"
    risk = "high"
