import difflib
import json
import logging
import os
import re
import subprocess
import threading
import time
import webbrowser
import psutil
from polaris.core.text import fold, phonetic
from polaris.skills.winutil import IS_WIN
from polaris.skills import winutil
from polaris.skills.base import Skill, Result

log = logging.getLogger("polaris.apps")

SITES = {
    "youtube": ("YouTube", "https://www.youtube.com"),
    "whatsapp": ("WhatsApp Web", "https://web.whatsapp.com"),
    "google": ("Google", "https://www.google.com"),
    "gmail": ("Gmail", "https://mail.google.com"),
    "spotify": ("Spotify", "https://open.spotify.com"),
    "github": ("GitHub", "https://github.com"),
    "reddit": ("Reddit", "https://www.reddit.com"),
    "netflix": ("Netflix", "https://www.netflix.com"),
    "linkedin": ("LinkedIn", "https://www.linkedin.com"),
    "maps": ("Google Maps", "https://maps.google.com"),
}

_BROWSER_WORDS = {"browser", "web browser", "internet", "internet browser", "default browser", "web"}

# İngilizce ad -> denenecekler. Windows Türkçe ise Başlat menüsü adları Türkçedir ("Hesap Makinesi").
# "exe:" / "uri:" ile başlayanlar sadece bu listedeki güvenli sistem programlarıdır.
APP_ALIASES = {
    "calculator": ["Hesap Makinesi", "Calculator", "exe:calc.exe"],
    "calc": ["Hesap Makinesi", "Calculator", "exe:calc.exe"],
    "notepad": ["Not Defteri", "Notepad", "Text Editor", "Kate", "exe:notepad.exe"],
    "text editor": ["Text Editor", "Kate", "Notepad"],
    "paint": ["Paint", "exe:mspaint.exe"],
    "settings": ["Ayarlar", "Settings", "uri:ms-settings:"],
    "task manager": ["Görev Yöneticisi", "Task Manager", "System Monitor", "exe:taskmgr.exe"],
    "system monitor": ["System Monitor"],
    "file explorer": ["Dosya Gezgini", "File Explorer", "Files", "exe:explorer.exe"],
    "file manager": ["Files", "Dosya Gezgini", "File Explorer"],
    "explorer": ["Dosya Gezgini", "File Explorer", "Files", "exe:explorer.exe"],
    "files": ["Dosya Gezgini", "File Explorer", "Files", "exe:explorer.exe"],
    "command prompt": ["Komut İstemi", "Command Prompt", "exe:cmd.exe"],
    "terminal": ["Terminal", "Windows Terminal", "exe:wt.exe"],
    "camera": ["Kamera", "Camera", "Cheese", "uri:microsoft.windows.camera:"],
    "clock": ["Saat", "Clock", "Clocks", "uri:ms-clock:"],
    "snipping tool": ["Kırpma Aracı", "Snipping Tool", "exe:snippingtool.exe"],
    "edge": ["Microsoft Edge"], "h": ["Microsoft Edge"], "age": ["Microsoft Edge"], "hedge": ["Microsoft Edge"],
    "chrome": ["Google Chrome"],
    "word": ["Word", "Microsoft Word", "ONLYOFFICE"],
    "excel": ["Excel", "Microsoft Excel", "ONLYOFFICE"],
    "powerpoint": ["PowerPoint", "Microsoft PowerPoint", "ONLYOFFICE"],
    "vs code": ["Visual Studio Code"],
    "code": ["Visual Studio Code"],
}

# Konuşulan ad -> işlem adları (boşluksuz, küçük harf). "H/age" gibi sık yanlış duymalar dahil.
_BROWSER_NAMES = ["msedge", "chrome", "firefox", "brave", "opera", "vivaldi"]
ALIASES = {
    "edge": ["msedge"], "microsoftedge": ["msedge"], "h": ["msedge"], "age": ["msedge"],
    "hedge": ["msedge"], "ej": ["msedge"],
    "chrome": ["chrome"], "googlechrome": ["chrome"],
    "firefox": ["firefox"], "brave": ["brave"], "opera": ["opera"],
    "browser": _BROWSER_NAMES, "webbrowser": _BROWSER_NAMES, "internet": _BROWSER_NAMES,
    "whatsapp": ["whatsapp"], "calculator": ["calculatorapp", "calculator", "calc", "hesapmakinesi"],
    "notepad": ["notepad", "gnome-text-editor", "kate"], "paint": ["mspaint", "paintstudio"],
    # Linux process names
    "files": ["nautilus"], "fileexplorer": ["nautilus"], "explorer": ["nautilus"],
    "taskmanager": ["gnome-system-monitor"], "systemmonitor": ["gnome-system-monitor"],
    "texteditor": ["gnome-text-editor", "kate"], "vscode": ["code"], "terminal": ["gnome-terminal-server"],
    "word": ["desktopeditors", "soffice.bin"], "excel": ["desktopeditors", "soffice.bin"],
    "powerpoint": ["desktopeditors", "soffice.bin"], "settings": ["gnome-control-center"],
}
ALIASES["calculator"] = ALIASES["calculator"] + ["gnome-calculator"]

# Asla kapatılmayacak süreçler (sistem, geliştirme ortamı, asistanın kendisi)
_PROTECTED = {"explorer", "system", "svchost", "csrss", "wininit", "winlogon", "lsass", "services", "smss",
              "dwm", "python", "pythonw", "powershell", "pwsh", "cmd", "conhost", "code", "windowsterminal",
              "searchhost", "startmenuexperiencehost", "shellexperiencehost", "ollama", "ollamaapp",
              # Linux desktop / session processes
              "gnome-shell", "xorg", "xwayland", "systemd", "gnome-session-binary", "gdm-x-session", "pipewire",
              "pipewire-pulse", "wireplumber", "bash", "sh", "zsh", "dbus-daemon", "xdg-desktop-portal",
              "xdg-desktop-portal-gnome", "gsd-xsettings", "ibus-daemon", "claude", "node", "python3"}

def _clean_name(name):
    return re.sub(r"^(?:my|the|a|an)\s+", "", (name or "").strip(), flags=re.I)

class AppIndex:
    """Bilgisayardaki tüm uygulamalar (Başlat menüsü + Microsoft Store), PowerShell Get-StartApps ile arka planda çıkarılır."""
    def __init__(self):
        self._apps = {}                       # sadeleştirilmiş ad -> (görünen ad, AppID)
        self._ready = threading.Event()
        threading.Thread(target=self._build, daemon=True).start()

    def _build(self):
        if not IS_WIN:
            return self._build_linux()
        try:
            cmd = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | ConvertTo-Json"
            out = subprocess.run(["powershell", "-NoProfile", "-Command", cmd],
                                 capture_output=True, text=True, encoding="utf-8", timeout=40,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
            items = json.loads(out) if out.strip() else []
            if isinstance(items, dict):
                items = [items]
            for it in items:
                name, appid = it.get("Name"), it.get("AppID")
                if name and appid:
                    self._apps[fold(name).strip()] = (name, appid)
            log.info("%d uygulama indekslendi", len(self._apps))
        except Exception:
            log.exception("uygulama indeksi oluşturulamadı")
        finally:
            self._ready.set()

    def _build_linux(self):
        """Linux: every visible .desktop launcher (apt, snap, flatpak, user). AppID = path of the .desktop file."""
        import configparser
        import glob
        dirs = [os.path.expanduser("~/.local/share/applications"), "/usr/local/share/applications",
                "/usr/share/applications", "/var/lib/snapd/desktop/applications",
                "/var/lib/flatpak/exports/share/applications",
                os.path.expanduser("~/.local/share/flatpak/exports/share/applications")]
        names = []
        try:
            for d in dirs:
                for path in sorted(glob.glob(os.path.join(d, "*.desktop"))):
                    cp = configparser.RawConfigParser(strict=False, interpolation=None)
                    try:
                        cp.read(path, encoding="utf-8")
                        e = cp["Desktop Entry"]
                    except Exception:
                        continue
                    if e.get("Type", "Application") != "Application" or e.get("NoDisplay", "").lower() == "true" \
                            or e.get("Hidden", "").lower() == "true" or not e.get("Exec"):
                        continue
                    names.append((e.get("Name"), e.get("Name[tr]"), e.get("GenericName"), path))
            for i in (0, 1, 2):                          # real names win over another app's GenericName
                for n in names:
                    if n[i]:
                        self._apps.setdefault(fold(n[i]).strip(), (n[0] or n[i], n[3]))
            log.info("%d uygulama indekslendi (.desktop)", len(self._apps))
        except Exception:
            log.exception("uygulama indeksi oluşturulamadı")
        finally:
            self._ready.set()

    def match(self, spoken, fuzzy=True):
        self._ready.wait(timeout=8)
        q = fold(spoken).strip()
        if not q or not self._apps:
            return None
        if q in self._apps:
            return self._apps[q]
        if len(q) < 3:                                   # "h", "ab" gibi kısa adlarda tahmin yok
            return None
        cands = [k for k in self._apps if k.startswith(q) or q in k]
        if cands:
            return self._apps[min(cands, key=len)]
        if not fuzzy:
            return None
        close = difflib.get_close_matches(q, list(self._apps), n=1, cutoff=0.75)
        if close:
            return self._apps[close[0]]
        # Whisper splits or respells names: "mat lab" -> MATLAB, "key cad" -> KiCad, "vi vado" -> Vivado.
        # Compare without spaces/hyphens, then by sound (phonetic), against the first word(s) of each app name.
        squash = lambda s: re.sub(r"[\s\-_.]+", "", s)
        qs = squash(q)
        if len(qs) >= 4:
            hits = [k for k in self._apps if squash(k).startswith(qs)]
            if hits:
                return self._apps[min(hits, key=len)]
            qp = squash(phonetic(q))
            heads = {}
            for k in self._apps:
                words = k.split()
                for n in (1, 2):
                    if len(words) >= n:
                        h = squash(phonetic(" ".join(words[:n])))
                        if h not in heads or len(k) < len(heads[h]):     # "KiCad" over "KiCad Image Converter"
                            heads[h] = k
            close = difflib.get_close_matches(qp, list(heads), n=1, cutoff=0.8)
            if close:
                return self._apps[heads[close[0]]]
        return None

class OpenApp(Skill):
    name = "apps.open"
    description = "Open any installed application by name (Start menu and Store apps), the browser, or a well-known website"
    params = {"name": "application or site name, e.g. spotify, chrome, notepad, calculator, browser"}

    def __init__(self, index):
        self.index = index

    def describe(self, args):
        return f"I'll open {args.get('name')}."

    def _launch(self, appid):
        if not IS_WIN:                                   # appid = .desktop file path
            subprocess.Popen(["gio", "launch", appid], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
            return
        subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{appid}"])

    def run(self, args):
        name = _clean_name(args.get("name", ""))
        key = fold(name).strip()

        if not args.get("new"):                             # already running? bring YOUR window to the front
            try:
                procs = CloseApp._targets(name if key not in _BROWSER_WORDS else "browser")
                wins = [h for h, t, pid in winutil.list_windows() if pid in procs and t.strip()]
                if wins and winutil.focus(wins[0]):
                    return Result(True, f"Here's {name}.")
            except Exception:
                pass

        if key in _BROWSER_WORDS:                        # "open my browser" -> varsayılan tarayıcı
            if not webbrowser.open("about:blank"):
                webbrowser.open("https://www.google.com")
            return Result(True, "Opening your browser.")

        for alt in APP_ALIASES.get(key, []):             # bilinen sistem uygulamaları
            if alt.startswith(("exe:", "uri:")):
                if not IS_WIN:                           # Windows-only system programs / URIs
                    continue
                try:
                    os.startfile(alt[4:])
                    return Result(True, f"Opening {name}.")
                except OSError:
                    continue
            hit = self.index.match(alt, fuzzy=False)
            if hit:
                self._launch(hit[1])
                return Result(True, f"Opening {hit[0]}.")

        hit = self.index.match(name)                     # Başlat menüsündeki uygulamalar
        if hit:
            self._launch(hit[1])
            return Result(True, f"Opening {hit[0]}.")

        site = SITES.get(key)                            # bilinen siteler
        if site:
            webbrowser.open(site[1])
            return Result(True, f"Opening {site[0]} in the browser.")
        return Result(False, f"I couldn't find an app called {name}.")

class CloseApp(Skill):
    name = "apps.close"
    description = "Close a running application by name (for example spotify, edge, chrome, notepad, or 'browser')"
    risk = "high"
    params = {"name": "application name"}

    def describe(self, args):
        name = _clean_name(args.get("name"))
        try:
            procs = self._targets(name)
            names = sorted({os.path.splitext(p.name())[0] for p in procs.values()})
        except Exception:
            names = []
        if names:
            return f"I'll close {', '.join(names[:4])}{' and others' if len(names) > 4 else ''}."
        return f"I'll close {name}."

    def run(self, args):
        name = _clean_name(args.get("name", ""))
        key = fold(name).strip().replace(" ", "")
        if len(key) < 1 or key in ("that", "it", "this"):
            return Result(False, "Tell me which app to close.")
        procs = self._targets(name)
        if not procs:                                            # known site: close its browser tabs
            site = SITES.get(key)
            if site:
                n = winutil.close_tabs(site[0])
                if n:
                    return Result(True, f"Closed {n} {site[0]} tab{'s' if n != 1 else ''}.")
            return Result(False, f"I couldn't find {name} running.")
        return self._close(list(procs.values()), name)

    @staticmethod
    def _targets(name):
        """Processes matching the spoken name: exact process name first, prefix only for 4+ letters,
        window titles only as whole words (so 'notes' does not close every window that mentions notes)."""
        q = fold(name).strip()
        key = q.replace(" ", "")
        if not key or key in ("that", "it", "this"):
            return {}
        wanted = ALIASES.get(key) or [key]
        me, procs = os.getpid(), {}

        for p in psutil.process_iter(["name", "pid"]):          # 1) işlem adından
            try:
                base = fold(os.path.splitext(p.info["name"] or "")[0]).replace(" ", "")
                if p.info["pid"] == me or not base or base in _PROTECTED:
                    continue
                flat = base.replace("-", "").replace("_", "")      # Linux: gnome-calculator ~ "gnome calculator"
                if any(b == w or (len(w) >= 4 and b.startswith(w) and len(b) <= len(w) + 6)
                       for w in wanted for b in (base, flat)):
                    procs[p.pid] = p
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

        if not procs and len(key) >= 3:                          # 2) pencere başlığından (tarayıcılar hariç)
            for hwnd, title, pid in winutil.list_windows():
                base = winutil.proc_base(pid)
                if re.search(r"\b%s\b" % re.escape(q), fold(title)) and base not in winutil.BROWSERS and base not in _PROTECTED and pid != me:
                    try:
                        procs[pid] = psutil.Process(pid)
                    except psutil.NoSuchProcess:
                        pass
        return procs

    @staticmethod
    def _close(procs, name):
        """Önce pencerelere nazikçe 'kapat' de (kaydet uyarısı çıkabilir), sonra pencere kalmayanları sonlandır."""
        pids = {p.pid for p in procs}
        wins = [h for h, _, pid in winutil.list_windows() if pid in pids]
        for h in wins:
            winutil.post_close(h)
        if wins:
            time.sleep(1.3)
        pending = 0
        for p in procs:
            try:
                if not p.is_running():
                    continue
                base = fold(os.path.splitext(p.name())[0]).replace(" ", "")
                if base in winutil.BROWSERS:
                    continue                                     # tarayıcı arka plan işlemlerine dokunma
                if any(pid == p.pid for _, _, pid in winutil.list_windows()):
                    pending += 1                                 # hâlâ pencere var: muhtemelen "kaydet?" soruyor
                else:
                    p.terminate()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        if pending:
            return Result(True, f"I asked {name} to close. It may be waiting for you to save.")
        return Result(True, f"Closed {name}.")