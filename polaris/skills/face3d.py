"""'Scan my face': webcam -> MediaPipe face mesh -> 3D model (my_face.ply) -> opens it in the hand3d viewer."""
import json
import logging
import os
import subprocess
import time

from polaris.skills.base import Skill, Result
from polaris.skills import hand3d

log = logging.getLogger("polaris.face3d")

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(__file__)), "handctl", "face_capture.py")
MULTI = os.path.join(os.path.dirname(os.path.dirname(__file__)), "handctl", "face_multiview.py")


class _Done(Exception):
    pass


class FaceScan(Skill):
    name = "face.scan"
    description = "Turn on the camera, detect the user's face and build a 3D model of it, then open it in the 3D hand viewer"
    risk = "none"
    slow = True
    params = {}

    def __init__(self, cfg, launcher):
        self.cfg, self.launcher = cfg, launcher
        self.speak = None                                # set by app.py: speaks right away, even mid-skill

    def describe(self, args):
        return "Look at the camera. I'll tell you how to turn your head."

    def _guided(self, py, d, out):
        """Runs the multi-view scan and reads its guidance lines out loud as they come."""
        errf = os.path.join(os.path.expanduser("~"), ".jarvis_cache", "face_multiview.err")
        with open(errf, "w") as ef:                      # a file, not a pipe: a full stderr pipe would deadlock
            p = subprocess.Popen([py, MULTI, out, "35"], stdout=subprocess.PIPE, stderr=ef, text=True,
                                 cwd=d, bufsize=1, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        res = {"ok": False, "error": "no output"}
        t_end = time.time() + 240
        for line in p.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if "say" in msg:
                log.info("face guide: %s", msg["say"])
                if self.speak:
                    self.speak(msg["say"])
            else:
                res = msg
            if time.time() > t_end:
                p.kill()
                break
        p.wait(timeout=10)
        try:
            with open(errf, encoding="utf-8", errors="replace") as ef:
                err = ef.read()
        except OSError:
            err = ""
        if err.strip():
            log.info("face multiview stderr: %s", err.strip().splitlines()[-1][:300])
        return res

    def _unload_llm(self):
        """Ask Ollama to drop the model from VRAM now (it reloads by itself on the next question)."""
        try:
            import urllib.request
            body = json.dumps({"model": self.cfg.OLLAMA_MODEL, "keep_alive": 0}).encode()
            req = urllib.request.Request(self.cfg.OLLAMA_URL + "/api/generate", data=body,
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=5).read()
            time.sleep(1)
        except Exception as e:
            log.info("could not unload the LLM: %s", e)

    def run(self, args):
        p = None
        py, d = self.cfg.HAND3D_PYTHON, self.cfg.HAND3D_DIR
        if not (os.path.exists(py) and os.path.isdir(d)):
            return Result(False, "I couldn't find the hand3d folder. Check the path in the settings.")
        out = os.path.join(d, "assets", "models", "my_face.ply")
        viewer_open = hand3d.send("state", timeout=0.5) is not None
        if viewer_open:                                  # the camera can be used by one program at a time
            self.launcher.close()
            time.sleep(1.5)
        from polaris.llm.ollama import GPU_BUSY
        GPU_BUSY.set()                                   # nothing may reload the LLM into VRAM during the scan
        self._unload_llm()                               # Sapiens needs the GPU memory Ollama is holding
        try:
            return self._scan(py, d, out)
        finally:
            GPU_BUSY.clear()

    def _scan(self, py, d, out):
        p = None
        t0 = time.time()
        res = {}
        try:
            res = self._guided(py, d, out)
        except Exception as e:
            log.warning("face multiview: %s", e)
        log.info("face multiview %.1fs: %s", time.time() - t0, res)
        try:
            if res.get("ok") or res.get("error") in ("camera", "no_face"):
                raise _Done
            p = subprocess.run([py, SCRIPT, out, "4"], capture_output=True, text=True, timeout=180, cwd=d,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            res = json.loads((p.stdout.strip().splitlines() or ["{}"])[-1])
        except _Done:
            pass
        except Exception as e:
            log.warning("face capture: %s", e)
            res = {"ok": False, "error": str(e)}
        log.info("face capture %.1fs: %s", time.time() - t0, res)
        if p is not None and p.stderr:
            log.info("face capture stderr: %s", " | ".join(l for l in p.stderr.splitlines()
                                                           if "sapiens" in l or "failed" in l)[:400])
        if not res.get("ok"):
            err = res.get("error")
            if err == "camera":
                return Result(False, "I can't open the camera. Is another app using it?")
            if err == "no_face":
                return Result(False, "I couldn't see a face. Look straight at the camera and try again.")
            return Result(False, "The face scan failed.")
        self.launcher.run({})                            # starts the viewer; it scans the models folder at start-up
        for _ in range(40):                              # viewer already running from before? then load it live
            time.sleep(0.5)
            st = hand3d.send("load_fresh", "my_face", timeout=0.5)
            if st is not None:
                break
        return Result(True, "Got it. Your face is in the 3D viewer now.")
