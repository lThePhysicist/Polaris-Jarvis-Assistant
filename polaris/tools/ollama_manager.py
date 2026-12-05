"""Ollama model management without the terminal: update_ollama_model() runs 'ollama pull <model>' in the background
and prints the download progress."""
import json
import os
import re
import shutil
import subprocess
import sys
import time

_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-/]*(?::[A-Za-z0-9._\-]+)?$")    # e.g. qwen3:4b-instruct
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def _ollama_exe():
    return shutil.which("ollama") or os.path.expandvars(r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe")


def update_ollama_model(model_name, echo=True, timeout=3600):
    """Pulls (downloads or updates) a model. Prints progress lines while it runs.
    Returns {"model", "ok", "status", "seconds"} or with "error"."""
    model_name = (model_name or "").strip()
    if not _NAME.match(model_name):
        return {"model": model_name, "ok": False, "error": "invalid model name"}
    exe = _ollama_exe()
    if not os.path.exists(exe):
        return {"model": model_name, "ok": False, "error": "ollama is not installed"}
    t0, last, shown = time.time(), "", ""
    try:
        p = subprocess.Popen([exe, "pull", model_name], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        buf = b""
        while True:
            ch = p.stdout.read(1)
            if not ch:
                break
            if ch in (b"\r", b"\n"):                     # ollama redraws its progress bar with \r
                line = _ANSI.sub("", buf.decode("utf-8", "replace")).strip()
                buf = b""
                if line:
                    last = line
                    if echo and line != shown:
                        print(f"\r[ollama] {line[:110]:<110}", end="", file=sys.stderr, flush=True)
                        shown = line
            else:
                buf += ch
            if time.time() - t0 > timeout:
                p.kill()
                return {"model": model_name, "ok": False, "error": "timed out", "status": last}
        code = p.wait()
        if echo:
            print(file=sys.stderr)
        res = {"model": model_name, "ok": code == 0, "status": last, "seconds": round(time.time() - t0, 1)}
        if code != 0:
            res["error"] = last or f"exit code {code}"
        return res
    except Exception as e:
        return {"model": model_name, "ok": False, "error": str(e)}


def list_models():
    """Installed models as [{"name", "size_gb", "modified"}] (Ollama HTTP API)."""
    import urllib.request
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=3) as r:
            ms = json.loads(r.read()).get("models", [])
        return [{"name": m["name"], "size_gb": round(m.get("size", 0) / 1e9, 2), "modified": m.get("modified_at", "")}
                for m in ms]
    except Exception as e:
        return {"error": str(e)}


OLLAMA_UPDATE_TOOL = {
    "type": "function",
    "function": {
        "name": "update_ollama_model",
        "description": "Download or update a local Ollama model (runs 'ollama pull'). Use when the user asks to "
                       "install, download, pull or update a model.",
        "parameters": {"type": "object",
                       "properties": {"model_name": {"type": "string", "description": "e.g. 'qwen3:4b-instruct'"}},
                       "required": ["model_name"]},
    },
}
OLLAMA_LIST_TOOL = {
    "type": "function",
    "function": {"name": "list_ollama_models", "description": "List the installed local Ollama models.",
                 "parameters": {"type": "object", "properties": {}}},
}

if __name__ == "__main__":
    print(update_ollama_model(sys.argv[1] if len(sys.argv) > 1 else "qwen2.5:3b"))
