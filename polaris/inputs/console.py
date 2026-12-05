import threading

def start_console(callback):
    """Mikrofonsuz test: terminale yazdığın komutu asistana gönderir."""
    def loop():
        while True:
            try:
                line = input("> ")
            except Exception:                    # EOF, Ctrl+C, or no console at all (pythonw)
                return
            if line.strip():
                callback(line.strip())
    threading.Thread(target=loop, daemon=True).start()