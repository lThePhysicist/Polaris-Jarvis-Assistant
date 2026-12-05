# 🧠 Polaris — "Jarvis", an Offline-First Desktop Voice Assistant

A personal voice assistant for Linux (GNOME / Wayland) and Windows that runs **locally**: wake word → Whisper speech recognition → a fast rule engine with a local LLM as fallback → 46 skills → natural neural TTS, with a full-screen "stage" UI that can be driven **touch-free by hand gestures**.

~14 500 lines of Python · PySide6 · faster-whisper · Ollama (Qwen3 4B, Qwen2.5-VL 3B) · ONNX Runtime · Supabase

## ✨ Highlights
* **Hybrid brain, ~0 ms for common commands.** A cascade of `commands → smart_rules → stage_rules → rules` resolves most sentences instantly; only unknown requests go to a local LLM (Qwen3-4B via Ollama), which returns a JSON plan of skill calls. Plans that *claim* an action without performing it are rejected.
* **Learns new commands.** When it can't do something it asks *"Should I learn how to do that?"* and stores data-only recipes (safe web GET / RSS / desktop primitives). Successful sentence→action pairs are logged and re-used as few-shot examples, building up a training set.
* **Computer vision on the CPU.** "Analyse the screen" runs YOLOX-S + YuNet tiled SAHI-style for crowds, MediaPipe pose ONNX (posture, raised arms, what a wrist is resting on), FER+ expression and clothing colour per person in ~4–6 s. A vision-language model adds a scene description, and its claims are **checked against the measured pose** (invented objects get dropped). Privacy by design: faces are described, never identified, never uploaded.
* **Stage UI.** Full-screen Qt WebEngine interface with cards, news tabs, an in-place article reader, comparison views and zoom — controllable by voice or by **hand gestures** (MediaPipe tracker in a subprocess, UDP).
* **News that is actually fresh.** Curated RSS + learned feeds + DuckDuckGo News, merged and deduplicated, 10-minute warm cache, local news by IP location.
* **Wayland support via its own GNOME Shell extension.** On GNOME 50 (Wayland only) X11 tools can't reach other apps, so Polaris ships a D-Bus extension for window control, screenshots, clipboard and virtual keyboard/pointer, with automatic install and version patching.
* **Phone companion.** Reminders, notes and PC commands synced through Supabase with Row-Level Security → see [jarvis](https://github.com/lThePhysicist/jarvis).
* **Robust runtime.** Supervisor restarts on crash and hot-reloads on code changes; single-instance lock; GPU arbitration between the LLM and heavy vision models on a 4 GB GPU.

## 🏗️ Architecture
```
mic ─► openWakeWord ─► faster-whisper (CUDA) ─► normalise / fix misheard words
                                                   │
                     ┌──────── rule cascade (instant) ────────┐
                     │  commands · smart_rules · stage_rules · rules
                     └───────────────┬─────────────────────────┘
                                     └─► Ollama LLM (fallback, JSON plan, few-shot from intent memory)
                                                   │
          skills/ (apps, windows, files, web, news, maps+routing, vision, think, recipes, hand3d, …)
                                                   │
                     Piper TTS ◄───────────────────┴──────► Stage UI (PySide6 WebEngine) ◄── hand control
```

## 📁 Layout
```
polaris/assistant.py   main loop: wake word, 45 s conversation window, barge-in, confirmations
polaris/brain/         rule cascade + LLM planner
polaris/skills/        46 skills (registered in skills/__init__.py)
polaris/ui/            stage.py + stage.html
polaris/handctl/       touch-free control & face-scan helpers
polaris/gnome_ext/     GNOME Shell extension (D-Bus) for Wayland
polaris/core/          config, context, memory, intent log, doctor (environment check)
supabase/              schema with RLS + Edge Function (Gemini, key kept server-side)
phone/                 PWA companion
```

## 🚀 Run (Linux)
```bash
python3.11 -m venv .venv && .venv/bin/pip install -r requirements.txt
ollama pull qwen3:4b-instruct && ollama pull qwen2.5vl:3b
# vision models (OpenCV zoo ONNX: YOLOX-S, YuNet, FER+, pose) -> models/vision/
./run.sh                       # or ./autostart.sh install   (GNOME autostart + supervisor)
.venv/bin/python -m polaris.core.doctor    # checks session type, missing tools
```
Model weights and voices are not part of the repository.

## 👤 Author
**Mert Konyar** · [Portfolio](https://mert-portfolio.web.app/) · [GitHub](https://github.com/lThePhysicist)
