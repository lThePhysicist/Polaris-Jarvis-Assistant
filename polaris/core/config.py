import os
from dataclasses import dataclass

@dataclass
class Config:
    # --- Kimlik ---
    NAME: str = "Jarvis"
    WAKE_WORD: str = "jarvis"         # Whisper tabanlı yedek uyandırma: metinde bu kelime (ve yanlış duyulan hâlleri) aranır
    LANGUAGE: str = "en"
    HINT_IGNORED: bool = True
    HEADPHONES: bool = False
    BARGE_IN: bool = True
    BARGE_FACTOR: float = 2.2

    # --- Uyandırma ("Hey Jarvis") ---
    WAKE_ENGINE: str = "openwakeword" # openwakeword = anında | whisper = sadece metinden (geri dönüş)
    WAKE_MODEL: str = "hey_jarvis"
    WAKE_THRESHOLD: float = 0.30      # yanlış tetikleniyorsa 0.55, duymuyorsa 0.3
    WAKE_CHIME: bool = True
    WAKE_LOG_SCORES: bool = True      # duyduğu skorları log'a yaz (ayar için)
    DUCK_ON_WAKE: bool = True         # lower music (Spotify/YouTube) while you speak a command
    DUCK_STEPS: int = 12              # 2% per step -> 24% quieter
    DUCK_TIMEOUT: float = 9.0         # restore volume if no command follows

    # --- Konuşma tanıma (Whisper, yerel) ---
    STT_MODEL: str = "small.en"         # much better than distil-small on short words (pause, next...)
    STT_DEVICE: str = "cuda"
    STT_COMPUTE: str = "int8_float16"
    STT_THREADS: int = 4
    STT_PROMPT: str = "Jarvis."    # do NOT list commands here: Whisper hallucinates prompt words on music/noise
    VOCAB_FILE: str = ""

    # --- Mikrofon / ses algılama ---
    MIC_DEVICE: int | None = None
    VAD_MIN_RMS: float = 0.006
    VAD_FACTOR: float = 2.5
    VAD_MAX_RMS: float = 0.03         # speech threshold never goes above this (headset mics are close and loud)
    END_SILENCE: float = 1.0           # was 0.7: cut sentences off when you paused for a word
    END_SILENCE_SHORT: float = 1.2
    MIN_UTTERANCE: float = 0.4
    MIN_VOICED: float = 0.25
    MAX_UTTERANCE: float = 12.0
    MUTE_AFTER_SPEECH: float = 0.2

    # --- Davranış ---
    AWAKE_WINDOW: float = 45.0          # after "Hey Jarvis": keep taking commands without the wake word (renewed after each one)
    CONFIRM_MODE: str = "risky"
    CONFIRM_TIMEOUT: float = 12.0
    CONSOLE_INPUT: bool = True
    USER_COMMANDS: str = ""
    CITY: str = ""
    MORNING_APPS: tuple = ()          # apps 'good morning' opens, e.g. ("spotify", "edge")
    STUDY_CLOSE: tuple = ("discord", "steam", "epic games")    # closed politely when study mode starts
    STUDY_MUSIC: str = "lofi hip hop study"
    SPOTIFY_CLIENT_ID: str = ""       # see polaris/spotify.py for the 2-minute setup
    PRIVATE_MODE: bool = False        # True: start with all internet blocked (say 'privacy mode off' to allow)

    # --- Ses çıkışı ---
    SAPI_VOICE_HINTS: tuple = ("zira", "david", "en-us", "gmw/en", "english")   # Linux fallback = espeak-ng en-us
    SAPI_RATE: int = 195
    PIPER_EXE: str = os.path.expanduser("~/Projects/polaris/.venv/bin/piper")   # pip: piper-tts (Windows: piper\\piper\\piper.exe)
    PIPER_VOICE: str = os.path.expanduser("~/Projects/polaris/models/en_US-amy-medium.onnx")
    PIPER_SPEED: float = 0.92

    # --- Tam ekran sahne ---
    STAGE_AUTO: bool = True
    STAGE_AUTOHIDE: int = 120
    STAGE_FPS: int = 30
    SPEAKER_VERIFY: bool = True       # after "learn my voice": only obey the enrolled voice
    SPEAKER_THRESHOLD: float = 0.45   # cosine similarity; raise if others get through, lower if you get ignored
    AGENT_FALLBACK: bool = True       # commands the rules/brain can't map go to polaris.agent_loop (tools)
    HAND_CONTROL: bool = False        # control the stage with your hands (camera; no video is shown or stored)

    # --- Beyin / yerel LLM (Ollama) ---
    BRAIN: str = "auto"
    OLLAMA_URL: str = "http://localhost:11434"
    VISION_MODEL: str = "qwen2.5vl:3b"        # local model that can look at images (viewer snapshots)
    OLLAMA_MODEL: str = "qwen3:4b-instruct"          # smarter than qwen2.5:3b, still fits a 4 GB GPU next to Whisper
    LLM_TIMEOUT: int = 300

    # --- Dosyalar ---
    OUTPUT_DIR: str = ""
    HAND3D_DIR: str = os.path.expanduser("~/Projects/hand3d")
    HAND3D_PYTHON: str = os.path.expanduser("~/Projects/hand3d/.venv/bin/python")

    # --- Kısayollar ---
    HOTKEY_LISTEN: str = "<ctrl>+<shift>+<f8>"
    HOTKEY_YES: str = "<ctrl>+<shift>+<f9>"
    HOTKEY_NO: str = "<ctrl>+<shift>+<f10>"
    HOTKEY_STOP: str = "<ctrl>+<shift>+<f11>"
    HOTKEY_QUIT: str = "<ctrl>+<shift>+<f12>"

    # --- Küçük köşe penceresi ---
    UI_WIDTH: int = 440
    UI_HEIGHT: int = 110
    UI_OPACITY: float = 0.45          # background/orb opacity (text stays readable)
    UI_TEXT_SECONDS: float = 9.0      # hide the text panel this long after Jarvis last spoke
    UI_MARGIN: int = 24
    UI_CORNER: str = "bottom-right"