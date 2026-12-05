from polaris.skills.keyinput import GlobalHotKeys

class Hotkeys:
    """Genel (global) kısayollar: başka uygulama açıkken de çalışır (Wayland'de GNOME eklentisi üzerinden)."""
    def __init__(self, mapping: dict):
        self._listener = GlobalHotKeys(mapping)

    def start(self):
        self._listener.start()

    def stop(self):
        self._listener.stop()
