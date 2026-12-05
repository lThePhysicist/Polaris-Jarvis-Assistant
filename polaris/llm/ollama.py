import json
import re
import logging
import threading
import time
import urllib.error
import urllib.request

log = logging.getLogger("polaris.llm")

GPU_BUSY = threading.Event()     # set while a GPU-heavy skill runs (face scan): no LLM calls, so the model stays unloaded


def _calm_runner():
    """Ollama starts its model runners (llama-server.exe) at ABOVE_NORMAL priority. When the vision model spills to the
    CPU for a minute it out-ranked the stage's renderer and the animations stuttered. Drop them to BELOW_NORMAL
    (the text model lives on the GPU, so voice-command latency doesn't depend on CPU priority)."""
    import sys
    if sys.platform != "win32":       # Linux: Ollama is a systemd service of user 'ollama' (Nice set in its unit)
        return
    try:
        import psutil
        for p in psutil.process_iter(["name"]):
            if (p.info["name"] or "").lower() == "llama-server.exe" and p.nice() != psutil.BELOW_NORMAL_PRIORITY_CLASS:
                p.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
    except Exception:
        pass

class OllamaClient:
    """Yerel Ollama sunucusuyla konuşur. Model 30 dk bellekte tutulur ve ilk bulunduğunda arka planda ısıtılır."""
    def __init__(self, cfg):
        self.url = cfg.OLLAMA_URL.rstrip("/")
        self.model = cfg.OLLAMA_MODEL
        self.vision_model = getattr(cfg, "VISION_MODEL", "")
        self.timeout = cfg.LLM_TIMEOUT
        self._ok_until = 0.0
        self._ok = False
        self._warmed = False

    def available(self) -> bool:
        """Sunucu çalışıyor ve model indirilmiş mi? (20 sn önbellekli)"""
        if time.time() < self._ok_until:
            return self._ok
        ok = False
        try:
            with urllib.request.urlopen(self.url + "/api/tags", timeout=1.5) as r:
                names = [m.get("name", "") for m in json.loads(r.read()).get("models", [])]
            ok = any(n == self.model or n == self.model + ":latest" for n in names)
            if not ok:
                log.warning("Ollama çalışıyor ama '%s' modeli yok. Çalıştır: ollama pull %s", self.model, self.model)
        except Exception:
            log.info("Ollama'ya ulaşılamadı (kurulu/çalışıyor mu?)")
            self._try_start()
        self._ok, self._ok_until = ok, time.time() + 20
        if ok and not self._warmed:
            self._warmed = True
            threading.Thread(target=self._warm, daemon=True).start()
        return ok

    def _try_start(self):
        """Starts 'ollama serve' in the background once, if Ollama is installed but not running (local URL only)."""
        if getattr(self, "_start_tried", False) or not any(h in self.url for h in ("127.0.0.1", "localhost")):
            return
        self._start_tried = True
        import os
        import shutil
        import subprocess
        exe = shutil.which("ollama") or os.path.expandvars(r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe")
        if not os.path.exists(exe):
            log.info("Ollama is not installed (%s)", exe)
            return
        try:
            env = dict(os.environ)
            env.setdefault("OLLAMA_FLASH_ATTENTION", "1")       # smaller KV cache -> whole model fits on the 4 GB GPU
            env.setdefault("OLLAMA_KV_CACHE_TYPE", "q8_0")
            subprocess.Popen([exe, "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            log.info("Ollama started in the background")
            threading.Thread(target=self._wait_and_warm, daemon=True).start()
            self._ok_until = time.time() + 3            # check again soon instead of in 20 s
        except Exception as e:
            log.warning("could not start Ollama: %s", e)

    def _wait_and_warm(self):
        """Do not wait for the first command: load + warm the model as soon as the server is up."""
        for _ in range(60):
            time.sleep(1)
            self._ok_until = 0.0
            if self.available():
                return

    def _warm(self):
        try:
            msgs = [{"role": "user", "content": "hi"}]
            ws = getattr(self, "warm_system", None)          # warm with the real system prompt: Ollama caches the prefix
            if ws:
                msgs.insert(0, {"role": "system", "content": ws()})
            self.chat(msgs, temperature=0, num_predict=1)
            log.info("LLM ısıtıldı")
        except Exception:
            pass

    def look(self, prompt, image_path, num_predict=260):
        """Ask the local vision model about an image. Returns '' when no vision model is installed."""
        import base64
        if not self.vision_model:
            return ""
        with open(image_path, "rb") as fh:
            img = base64.b64encode(fh.read()).decode("ascii")
        return self.chat([{"role": "user", "content": prompt, "images": [img]}], num_predict=num_predict,
                         model=self.vision_model)

    def chat(self, messages, json_mode=False, temperature=0.2, num_ctx=4096, num_predict=None, model=None) -> str:
        """num_ctx hep aynı kalmalı: değişirse Ollama modeli yeniden yükler (yavaşlar)."""
        if GPU_BUSY.is_set():
            raise RuntimeError("LLM paused: the GPU is busy with a face scan")
        opts = {"temperature": temperature, "num_ctx": num_ctx}
        if num_predict:
            opts["num_predict"] = num_predict
        if model and model == self.vision_model:
            # the 3B vision model doesn't fit next to Whisper on the 4 GB GPU and runs ~50 % on the CPU for up to a
            # minute; with every core busy the stage animations stuttered. Half the cores (always the same value,
            # so Ollama never reloads the model for it).
            import os
            opts["num_thread"] = max(2, (os.cpu_count() or 4) // 2)
            _calm_runner()
        body = {"model": model or self.model, "messages": messages, "stream": False,
                "keep_alive": "30m", "options": opts}
        if json_mode:
            body["format"] = "json"
        if "qwen3" in self.model and "instruct" not in self.model:
            body["think"] = False                          # thinking models: answer right away (voice needs speed)
        data = json.dumps(body).encode("utf-8")
        t0 = time.time()
        for attempt in (1, 2):
            req = urllib.request.Request(self.url + "/api/chat", data=data,
                                         headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    out = json.loads(r.read())["message"]["content"]
                out = re.sub(r"(?s)^\s*<think>.*?</think>\s*", "", out)
                log.info("LLM %.1fs", time.time() - t0)
                return out
            except urllib.error.HTTPError as e:                  # ör. 500: bellek yetersizliği / model yüklenirken
                try:
                    detail = e.read()[:300]
                except Exception:
                    detail = b""
                log.warning("Ollama HTTP %s: %s", e.code, detail)
                if attempt == 2 or e.code < 500:
                    raise
                time.sleep(1.5)                                   # bir kez daha dene