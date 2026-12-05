import difflib
import logging
import queue
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from polaris.audio.chime import chime
from polaris.core.events import (Awake, Card, ConfirmPrompt, Heard, Level, Say, SpeechStarted,
                                 StateChanged, WakeDetected)
from polaris.core.text import fold
from polaris.skills.base import Result
from polaris.skills.pc import duck_volume, now_playing
from polaris.brain.commands import normalize
from polaris.core import learn
from polaris.core import memory as learn_mem
from polaris.core.text import sounds_like
from polaris.speech import wake

log = logging.getLogger("polaris.assistant")

_YES = {"yes", "yeah", "yep", "yup", "sure", "ok", "okay", "okey", "go", "proceed", "do", "confirm",
        "correct", "please", "affirmative", "absolutely", "alright", "fine", "right", "k"}
_STRONG_YES = {"yes", "yeah", "yep", "yup", "sure", "ok", "okay", "absolutely", "affirmative", "confirm"}
_UNABLE = re.compile(r"\b(?:i\s+(?:don't|do\s+not|can't|cannot|am\s+not\s+able\s+to|am\s+unable\s+to)\s+"
                     r"(?:have\s+access|access|do\s+that|provide|open|control|perform|help\s+with)|"
                     r"(?:not\s+able|unable)\s+to|beyond\s+my\s+(?:abilities|capabilities))", re.I)
_YES_PHRASES = ("go ahead", "do it", "sounds good", "that s fine")
_NO_FIRST = {"no", "nope", "nah"}
_NO = _NO_FIRST | {"cancel", "stop", "don", "dont", "never", "negative", "abort", "wait"}
_STOP = {"stop", "quiet", "enough", "cancel", "never mind", "nevermind", "stop talking",
         "be quiet", "shut up", "that s enough", "okay stop"}
_FILLER = {"yeah", "yep", "the", "so", "what", "oh", "uh", "um", "hmm", "mm", "huh", "ah", "well", "and",
           "a", "i", "you", "it", "okay", "ok", "right", "yes", "no", "but", "uh huh"}
_LEAD_WORDS = {"hey", "ok", "okay", "so", "um", "uh", "well", "now", "and", "then", "please", "can", "could",
               "will", "would", "you", "i", "want", "need", "to", "like", "d", "let", "s", "go", "ahead", "just"}
_REQUEST = re.compile(
    r"^\s*(?:(?:hey|ok|okay|so|now|and|then|please|can\s+you|could\s+you|will\s+you|would\s+you)\s+)*"
    r"(?:what|who|whom|whose|where|when|why|how|which|explain|define|describe|tell|show|open|close|search|find|"
    r"look|play|pause|stop|write|research|read|type|take|switch|turn|set|volume|mute|launch|start|run|go|"
    r"calculate|compute|google|youtube|copy|paste|save|undo|screenshot|next|previous|skip|hide|news|ask|remind|"
    r"remember|maximize|snap|minimize|give|display|locate|elaborate|example|examples|zoom|closer|further|wider|"
    r"pan|move|scroll|click|fly|watch|live|cameras?|webcams?|resume|unpause|continue|previous|louder|quieter|lock|"
    r"battery|route|navigate|directions|nearest|drive|walk|make|create|build|scan)\b", re.I)
# Follow-up phrases without the wake word while the conversation window is open
_FOLLOWUP = re.compile(r"^\s*(?:tell\s+me\s+more|more|go\s+deeper|read\s+more|next|previous|back|again|repeat|"
                       r"open\s+the|show\s+the|and\s+the|what\s+about|i\s+said|i\s+meant|for\s+example|why|"
                       r"in\s+more\s+detail|zoom|closer|further|wider|move\s+(?:north|south|east|west|left|right|up|down)|"
                       r"scroll|click|play|good\s+(?:morning|evening|afternoon))\b", re.I)
_SHORT_CMDS = {"pause", "stop", "mute", "play", "next", "previous", "skip", "screenshot", "unmute", "resume",
               "unpause", "continue", "louder", "quieter", "battery",
               "zoom", "closer", "further", "wider", "scroll", "click"}
# Skills that open windows / use the screen: the stage hides first so it doesn't cover them
_EXTERNAL = {"apps.open", "web.open_url", "web.youtube_search", "web.google_search", "web.youtube_play",
             "ui.open_item", "files.open", "hand3d.launch", "pointer.scroll", "pointer.click", "nav.open"}

def parse_confirm(text):
    """Onay cümlesini çözer. Dönüş: (True/False/None, kalan_komut)."""
    f = re.sub(r"\s+", " ", fold(text)).strip()
    words = f.split()
    if not words:
        return None, ""
    if words[0] in _NO_FIRST:
        rest = " ".join(words[1:])
        return False, (rest if _REQUEST.match(rest) and len(rest.split()) >= 2 else "")
    if words[0] in _STRONG_YES or any(f.startswith(p) for p in _YES_PHRASES):
        return True, ""                                   # "yes, don't wait" is a yes
    if set(words) & _NO:
        return False, ""
    if set(words) & _YES or any(p in f for p in _YES_PHRASES):
        return True, ""
    return None, ""

def _is_stop(text):
    return re.sub(r"\s+", " ", fold(text)).strip() in _STOP

_HUM = re.compile(r"^(?:h?m+|u+h*m*|a+h+|e+r*m*|h+u+h+|o+h+)$")   # "Mmm", "Hmmm", "Uhh", "Ahh"

def _is_filler(text):
    words = fold(text).split()
    return 0 < len(words) <= 2 and all(w in _FILLER or _HUM.match(w) for w in words)

def _is_leadin(text):
    words = fold(text).split()
    return 0 < len(words) <= 5 and all(w in _LEAD_WORDS for w in words)

def _looks_like_request(text):
    words = fold(text).split()
    if not words:
        return False
    if _FOLLOWUP.match(text):
        return True
    return bool(_REQUEST.match(text)) and (len(words) >= 3 or words[0] in _SHORT_CMDS)

def _strip_vocative(text):
    """'Joey, what is the root of nine?' gibi yanlış duyulan hitabı at; geri kalan komut gibi duruyorsa onu döndür."""
    m = re.match(r"^\s*([A-Za-z']{2,10})[,.]\s+(.+)$", text)
    if m and _looks_like_request(m.group(2)):
        return m.group(2)
    return None

class Assistant:
    """Orkestra: dinle -> anla -> (onayla) -> yap -> konuş. Tek thread'de çalışır, her şey `inbox` kuyruğundan gelir."""
    def __init__(self, cfg, bus, inbox, listener, stt_factory, tts, player, brain, registry, ctx, hide_stage=None):
        self.cfg, self.bus, self.inbox = cfg, bus, inbox
        self.listener, self._stt_factory = listener, stt_factory
        self.tts, self.player, self.brain, self.registry, self.ctx = tts, player, brain, registry, ctx
        self.hide_stage = hide_stage
        self.stt = None
        self.state = "idle"
        self._ready = False
        self._awake, self._awake_until, self._armed = False, 0.0, False
        self._barge, self._barge_t, self._wake_t = False, 0.0, 0.0
        self._t_audio = time.time()
        self._ducked, self._duck_t = 0, 0.0
        self._last_fail = (None, 0.0)       # (text, time): a command I did not understand
        self._pool = ThreadPoolExecutor(max_workers=1)
        self._work = ThreadPoolExecutor(max_workers=3, thread_name_prefix="work")
        self._cancel = threading.Event()        # 'Jarvis' while thinking: drop the current job
        self._stop = threading.Event()
        bus.on(SpeechStarted, self._on_speech_started)
        bus.on(WakeDetected, self._on_wake)

    # ---------- external (thread-safe) ----------
    def post_arm(self):
        self.inbox.put(("arm", None))

    def post_confirm(self, yes):
        self.inbox.put(("confirm", yes))

    def post_interrupt(self):
        self._interrupt()

    def post_text(self, text):
        if self.state == "speaking" and _is_stop(text):
            self._interrupt()
            return
        self.inbox.put(("text", text))

    def stop(self):
        self._stop.set()
        self.listener.stop()

    def _interrupt(self):
        self._barge, self._barge_t = True, time.time()
        self.player.stop()

    # ---------- durum ----------
    def set_state(self, s):
        if s != self.state:
            self.state = s
            self.bus.emit(StateChanged(s))

    def _on_speech_started(self, _):
        """Called from the microphone thread. Barge-in must be immediate; everything else goes through the inbox."""
        if self.state in ("speaking", "confirming"):
            self._interrupt()
        else:
            self.inbox.put(("speech", None))

    def _on_wake(self, ev):
        """Called from the wake-word thread: hand it to the assistant thread."""
        if not self._ready or self.state in ("speaking", "confirming"):    # read-only check: ignore our own voice
            return
        if self.state == "thinking":                     # you interrupted: stop what I'm doing and listen
            self._cancel.set()
            return
        self.inbox.put(("wake", ev))

    class _Cancelled(Exception):
        pass

    def _agent_fallback(self, cmd):
        """Rules and the brain couldn't map the command to a skill: hand it to the tool-calling agent
        (web/Reddit search, open links, screenshot, system and network status). Follow-ups ('open the first one')
        keep the agent's history for 5 minutes. Model downloads are never started by voice."""
        if not getattr(self.cfg, "AGENT_FALLBACK", True):
            self.say("Sorry, I didn't understand that.")
            return
        from polaris import agent_loop
        hist, t = getattr(self, "_agent_hist", (None, 0.0))
        if time.time() - t > 300:
            hist = None
        self.bus.emit(Say("Let me work on that..."))
        tools_used = []
        try:
            voice_cmd = (f"{cmd}\n\n(Voice request: reply in 2-3 short spoken sentences with the key facts or "
                         "numbers only; no tables, lists, markdown or emoji.)")
            answer, hist = self._interruptible(
                agent_loop.ask, voice_cmd, getattr(self.cfg, "OLLAMA_MODEL", agent_loop.DEFAULT_MODEL), hist,
                on_tool=lambda n, a, r: tools_used.append(n), allow_pull=False)
        except Assistant._Cancelled:
            return self._on_cancelled(cmd)
        except Exception as e:
            log.warning("agent fallback failed: %s", e)
            self.say("Sorry, I didn't understand that.")
            return
        self._agent_hist = (hist, time.time())
        log.info("agent fallback: tools %s", tools_used or "none")
        answer = (answer or "").strip()
        if not answer:
            self.say("Sorry, I didn't understand that.")
            return
        spoken = re.sub(r"https?://\S+", "", answer)                       # links go on the card, not in speech
        spoken = re.sub(r"[*_`#>\[\]()|]|^\s*[-•]\s*|-{3,}|[\U0001F000-\U0001FFFF☀-➿]", " ", spoken, flags=re.M)
        spoken = " ".join(spoken.split())
        if len(spoken) > 400:
            cut = spoken[:400]
            spoken = cut[:max(cut.rfind(". "), 200) + 1] + " The rest is on the screen."
        if len(answer) > 60 or tools_used:
            self.bus.emit(Card({"kind": "answer", "title": cmd.strip(" ?!.")[:90], "text": answer}))
        self.say(spoken)
        self.ctx.add_turn(cmd, answer)
        if _UNABLE.search(answer) and not tools_used:
            self._offer_learning(cmd)

    def _offer_learning(self, cmd):
        """The agent said it can't do this: remember the request and offer to learn it from existing skills."""
        self.ctx.last_unable = (cmd, time.time())
        ok = self._confirm("Should I learn how to do that?")
        if ok is True:
            skill = self.registry.get("skills.learn_last")
            if skill:
                self.bus.emit(Say("On it..."))
                try:
                    res = skill.run({})
                except Exception:
                    log.exception("learn_last failed")
                    res = Result(False, "Something went wrong.")
                if res.card:
                    self.bus.emit(Card(res.card))
                self.say(res.say or ("Done." if res.ok else "I couldn't learn that."))
                if res.followup:
                    self._followup(res.followup)
        elif ok is False:
            self.say("Okay. Say 'learn how to do that' if you change your mind.")

    def _interruptible(self, fn, *a, **kw):
        """Runs fn in a worker; if you say 'Jarvis' meanwhile, gives up on it (its result is ignored)."""
        fut = self._work.submit(fn, *a, **kw)
        while True:
            try:
                return fut.result(timeout=0.05)
            except TimeoutError:
                if self._cancel.is_set():
                    raise Assistant._Cancelled()
            except Exception as e:
                if type(e).__name__ == "TimeoutError":
                    if self._cancel.is_set():
                        raise Assistant._Cancelled()
                    continue
                raise

    def _on_cancelled(self, what):
        self._cancel.clear()
        log.info("cancelled by the user: %s", what)
        if self.cfg.WAKE_CHIME:
            chime()
        self._armed = True
        self._open_window()
        self.set_state("listening")
        self.bus.emit(Say("Listening..."))

    def _do_wake(self, ev):
        """'Hey Jarvis' heard: instant chime + listening state. The next sentence counts as a command."""
        if self.state in ("speaking", "confirming"):
            return
        now = time.time()
        if now - self._wake_t < 1.5:
            return
        self._wake_t = now
        log.info("uyandırma algılandı (%.2f)", ev.score)
        if self.cfg.WAKE_CHIME:
            chime()
        self._armed = True
        self._open_window()
        self._duck()
        self.set_state("listening")
        self.bus.emit(Say("Listening..."))

    # ---------- music ducking: lower the music while you speak a command ----------
    def _duck(self):
        if self._ducked or not getattr(self.cfg, "DUCK_ON_WAKE", True):
            return
        try:
            if now_playing()[0]:
                self._ducked = duck_volume(-self.cfg.DUCK_STEPS)
                self._duck_t = time.time()
        except Exception:
            log.exception("ducking failed")

    def _unduck(self):
        if self._ducked:
            n, self._ducked = self._ducked, 0
            try:
                duck_volume(n)
            except Exception:
                log.exception("unducking failed")

    def _open_window(self):
        self._awake_until = time.time() + self.cfg.AWAKE_WINDOW
        if not self._awake:
            self._awake = True
            self.bus.emit(Awake(True))

    def _expire_window(self):
        if self._awake and time.time() > self._awake_until:
            self._awake = False
            self._armed = False
            self.bus.emit(Awake(False))
            if self.state == "listening":
                self.set_state("idle")
            learn_mem.consolidate_async()             # conversation over: distill what is worth remembering

    # ---------- main loop ----------
    def run(self):
        try:
            self._boot()
            while not self._stop.is_set():
                try:
                    kind, payload = self.inbox.get(timeout=0.2)
                except queue.Empty:
                    self._expire_window()
                    if self._ducked and time.time() - self._duck_t > self.cfg.DUCK_TIMEOUT:
                        self._unduck()
                    continue
                try:
                    self._handle(kind, payload)
                except Exception:
                    log.exception("işlem hatası")
                    self.set_state("idle")
                self._expire_window()
        finally:
            self._unduck()
            self.listener.stop()

    def _boot(self):
        self.set_state("thinking")
        self.bus.emit(Say("Starting up, loading the speech model..."))
        try:
            self.stt = self._stt_factory()
            from polaris.speech import speaker
            speaker.GATE = speaker.SpeakerGate(self.cfg)
        except Exception:
            log.exception("STT yüklenemedi")
            self.bus.emit(Say("Speech recognition failed to load. You can still type commands in the terminal."))
        else:
            self.listener.start()
        self.set_state("idle")
        self._armed, self._awake = False, False
        self._ready = True
        self.say(f"{self.cfg.NAME} is ready.")

    def _handle(self, kind, payload):
        if kind == "arm":
            self._arm_silently()
        elif kind == "wake":
            self._do_wake(payload)
        elif kind == "speech":
            if self.state == "idle":
                self.set_state("listening")
        elif kind == "text":
            self.bus.emit(Heard(payload))
            self._open_window()
            self._run_command(payload, addressed=True)
        elif kind == "cmd":
            self._open_window()
            self._run_command(payload, addressed=True)
        elif kind == "announce":
            text, card = payload
            if card:
                self.bus.emit(Card(card))
            self.say(text)
        elif kind == "audio":
            self._t_audio = time.time()
            self._unduck()
            self._on_text(self._transcribe(payload))

    def _arm_silently(self):
        self._armed = True
        self._open_window()
        self.bus.emit(Say("Listening..."))
        self.set_state("listening")

    def _transcribe(self, audio):
        if self.stt is None:
            return ""
        self.set_state("thinking")
        from polaris.speech import speaker
        gate = speaker.GATE
        if gate is not None and gate.enrolling is not None:     # "learn my voice": collect samples, run nothing
            left = gate.add_enroll(audio)
            self.say("Got it. Your voice is learned; from now on I only listen to you." if left == 0
                     else f"Good. {left} more." if len(gate.enrolling or []) else "A bit longer please, say a full sentence.")
            self._open_window()
            return ""
        if gate is not None and not gate.is_owner(audio):
            log.info("ignored: not the owner's voice")
            self.set_state("idle")
            return ""
        return self.stt.transcribe(audio)

    def _strip_wake(self, text):
        """OpenWakeWord uyandırdıysa ama Whisper 'Hey Jervis...' diye yazdıysa baştaki 'hey <kelime>' kısmını at."""
        m = re.match(r"^\s*(?:hey|hay|hi|ok|okay)\s+(\w+)[,.!?]?\s*", text, re.I)
        if m and difflib.SequenceMatcher(None, fold(m.group(1)), fold(self.cfg.WAKE_WORD)).ratio() >= 0.6:
            return text[m.end():]
        return text

    def _wake_only(self, text):
        """Uyandırma sonrası 'Hey, Joyce' / 'Joe's' gibi komut içermeyen artıklar: sadece uyandırma sayılır."""
        words = fold(text).split()
        if not words or _REQUEST.match(text) or _FOLLOWUP.match(text):
            return False
        if normalize(text) != text:                          # 'Pouse', 'Unpouse': a misheard command, not the wake word
            return False
        wakeish = any(sounds_like(w, self.cfg.WAKE_WORD) >= 0.5 for w in words)
        if words[0] in ("hey", "hay", "hi", "he", "ok", "okay", "yo") and len(words) <= 3:
            return wakeish or len(words) == 1
        return len(words) <= 2 and wakeish

    def _quick_cmd(self, text):
        """One/two-word media commands work without the wake word for 2 min after a real command (not a repeat)."""
        words = fold(normalize(text)).split()
        return (0 < len(words) <= 2 and words[0] in _SHORT_CMDS and words[0] != "stop"
                and time.time() - getattr(self, "_last_cmd_t", 0) < 120
                and fold(text) != getattr(self, "_last_quick", ""))

    def _on_text(self, text):
        if len(fold(text).strip()) < 2:
            self.set_state("idle")
            return
        woke, rest = wake.extract(text, self.cfg.WAKE_WORD)
        if woke:
            cmd, addressed = rest, True
        elif _is_filler(text):
            log.info("dolgu yok sayıldı: %s", text)
            self.set_state("idle")
            return
        elif self._armed:
            if self._wake_only(text):
                self.bus.emit(Heard(text))
                self._arm_silently()
                return
            cmd, addressed = self._strip_wake(text), True
        elif self._awake:
            self._open_window()
            v = _strip_vocative(text)
            cmd, addressed = (v, True) if v else (text, _looks_like_request(text))
        elif self._quick_cmd(text):
            cmd, addressed = text, True                   # "unpause" right after the window closed: just do it
            self._last_quick = fold(text)
        else:
            if self.cfg.HINT_IGNORED:
                self.bus.emit(Heard(text))
                self.bus.emit(Say('Say "Hey Jarvis" first, then your command.'))
            self.set_state("idle")
            return
        self.bus.emit(Heard(text))
        self._armed = False
        self._open_window()
        if not cmd.strip():
            if time.time() - self._wake_t < 8:
                self._arm_silently()
            else:
                self._wake_t = time.time()
                if self.cfg.WAKE_CHIME:
                    chime()
                self.set_state("listening")
                self.bus.emit(Say("Listening..."))
                self._armed = True
                self._open_window()
            return
        if _is_leadin(cmd):
            log.info("giriş kalıbı, devamı bekleniyor: %s", cmd)
            self._arm_silently()
            return
        self._run_command(cmd, addressed)

    # ---------- command flow ----------
    def _run_command(self, cmd, addressed=True):
        if _is_stop(cmd) and time.time() - self._barge_t < 15:
            self.set_state("idle")
            return
        if getattr(self.ctx, "dictation", False):
            if re.search(r"\b(?:stop|end|exit|finish)\s+(?:the\s+)?dictation\b", cmd, re.I):
                self.ctx.dictation = False
                self.say("Dictation off.")
            else:
                from polaris.skills.keyinput import Controller
                text = cmd.strip()
                if text and text[-1] not in ".!?,":
                    text += "."
                Controller().type(text + " ")
                self.set_state("listening")
                self._open_window()
            return
        self._cancel.clear()
        heard, cmd = cmd, normalize(cmd)
        if cmd != heard:
            log.info("command fixed: '%s' -> '%s'", heard, cmd)
            addressed = True
        self.set_state("thinking")
        t0 = time.time()
        try:
            plan = self._interruptible(self.brain.understand, cmd, addressed=addressed)
        except Assistant._Cancelled:
            return self._on_cancelled(cmd)
        except Exception:
            log.exception("beyin hatası")
            plan = None
        log.info("brain %.2fs", time.time() - t0)
        if plan is not None and (plan.actions or plan.say):
            self._learn_from(heard)
        if plan is None:
            if addressed and len(heard.split()) <= 5:
                self._last_fail = (heard, time.time())
            if addressed:
                self._agent_fallback(cmd)
            else:
                log.info("Asistana söylenmediği belli olmayan cümle yok sayıldı: %s", cmd)
                self.set_state("idle")
                self._ignored = getattr(self, "_ignored", 0) + 1
                if self._ignored >= 4 and self._awake:   # background talk/music: stop transcribing it, need the wake word
                    log.info("4 ignored sentences in a row; closing the conversation window early")
                    self._ignored, self._awake_until = 0, 0.0
                    self._expire_window()
            return
        self._ignored = 0
        self._last_cmd_t = time.time()
        if not plan.actions and not addressed:          # "Thank you" from a video in the background: don't reply
            log.info("hitap edilmeyen sohbet cümlesi yok sayıldı: %s", cmd)
            self.set_state("idle")
            return
        if not plan.actions:
            answer = plan.say or "Okay."
            if len(answer) > 60:
                self.bus.emit(Card({"kind": "answer", "title": cmd.strip(" ?!.")[:90], "text": answer}))
            self.say(answer)
            self.ctx.add_turn(cmd, answer)
            return
        all_ok = True
        for act in plan.actions:
            skill = self.registry.get(act.skill)
            if skill is None:
                self.say("I don't know how to do that.")
                return
            if self._needs_confirm(skill):
                ok = self._confirm(skill.describe(act.args))
                if ok == "redirect":
                    return
                if not ok:
                    self.say("Okay, cancelled.")
                    return
            self.set_state("thinking")
            if act.skill in _EXTERNAL and self.hide_stage:       # don't let the full-screen stage cover the new window
                self.hide_stage()
                time.sleep(0.35)
            if getattr(skill, "slow", False):
                self.bus.emit(Say("On it..."))
            t1 = time.time()
            try:
                res = self._interruptible(skill.run, act.args)
            except Assistant._Cancelled:
                return self._on_cancelled(act.skill)
            except Exception:
                log.exception("beceri hatası: %s", act.skill)
                res = Result(False, "Something went wrong.")
            log.info("skill %s %.2fs | konuşma bittiğinden beri toplam %.1fs",
                     act.skill, time.time() - t1, time.time() - self._t_audio)
            if res.card:
                self.bus.emit(Card(res.card))
            if res.say or not res.ok or not res.card:
                self.say(res.say or ("Done." if res.ok else "I couldn't do that."))
            if res.ok:
                self.ctx.add_turn(cmd, res.say or (res.card or {}).get("title", ""))
                if not act.skill.startswith(("skills.", "ui.")):
                    self.ctx.action_log.append((time.time(), act.skill, dict(act.args)))
                    del self.ctx.action_log[:-20]
            if res.followup:
                self._followup(res.followup)
            if not res.ok:
                all_ok = False
        if all_ok:
            try:
                from polaris.core import intents
                intents.record(cmd, plan.actions)
            except Exception:
                log.exception("intent record failed")
        self._open_window()

    def _learn_from(self, cmd):
        """You said something I didn't get, then said it again so I understood: remember what it meant."""
        failed, t = self._last_fail
        self._last_fail = (None, 0.0)
        if failed and time.time() - t < 25 and sounds_like(failed, cmd) >= 0.5:
            learn.learn_phrase(failed, cmd)

    def _followup(self, fu):
        """Beceri bittikten sonra sorulan soru (ör. 'Shall I send it?'). Evet derse ikinci beceri çalışır."""
        ok = self._confirm(fu["prompt"])
        if ok is True:
            skill = self.registry.get(fu["skill"])
            if skill:
                try:
                    r2 = skill.run(fu.get("args") or {})
                except Exception:
                    log.exception("takip becerisi hatası")
                    r2 = Result(False, "Something went wrong.")
                self.say(r2.say or ("Done." if r2.ok else "I couldn't do that."))
        elif ok is False:
            self.say("Okay, I left it as it is.")

    def _needs_confirm(self, skill):
        mode = self.cfg.CONFIRM_MODE
        if mode == "never" or skill.risk == "none":
            return False
        return mode == "always" or skill.risk == "high"

    def _confirm(self, prompt):
        """True / False / "redirect" döner."""
        self.bus.emit(ConfirmPrompt(prompt))
        self.say(prompt if prompt.rstrip().endswith("?") else prompt + " OK?")
        self.set_state("confirming")
        deadline = time.time() + self.cfg.CONFIRM_TIMEOUT
        result = False
        deferred = []                      # timers, queued commands, hotkeys: handled after the answer
        while time.time() < deadline and not self._stop.is_set():
            try:
                kind, payload = self.inbox.get(timeout=0.2)
            except queue.Empty:
                continue
            if kind == "confirm":
                answer, rest = payload, ""
            elif kind == "audio":
                text = self._transcribe(payload)
                self.bus.emit(Heard(text))
                answer, rest = parse_confirm(text)
                self.set_state("confirming")
            elif kind == "text":
                answer, rest = parse_confirm(payload)
            elif kind in ("wake", "speech"):
                continue
            else:
                deferred.append((kind, payload))
                continue
            if answer is None:
                self.say("Yes or no?")
                self.set_state("confirming")
                deadline = time.time() + self.cfg.CONFIRM_TIMEOUT
                continue
            if answer is False and rest:
                self.inbox.put(("cmd", rest))
                result = "redirect"
            else:
                result = bool(answer)
            break
        self.bus.emit(ConfirmPrompt(None))
        for item in deferred:
            self.inbox.put(item)
        return result

    # ---------- speech ----------
    @staticmethod
    def _chunks(text, first=110, limit=220):
        parts = re.split(r"(?<=[.!?])\s+", text.strip())
        out, cur = [], ""
        for p in parts:
            cap = first if not out else limit
            if cur and len(cur) + len(p) + 1 > cap:
                out.append(cur)
                cur = p
            else:
                cur = (cur + " " + p).strip()
        if cur:
            out.append(cur)
        return out or [text]

    def say(self, text):
        log.info("SAY: %s", text[:160])
        self.bus.emit(Say(text if len(text) <= 220 else text[:217] + "..."))
        self.set_state("speaking")
        self._barge = False
        hp = self.cfg.HEADPHONES
        self.listener.paused = (not hp) and (not self.cfg.BARGE_IN)
        self.listener.echo_mode = (not hp) and self.cfg.BARGE_IN
        try:
            chunks = self._chunks(text)
            nxt = self._pool.submit(self.tts.synthesize, chunks[0])
            for i in range(len(chunks)):
                samples, sr = nxt.result()
                if self._barge:
                    break
                if i + 1 < len(chunks):                  # prepare the next chunk while this one plays
                    nxt = self._pool.submit(self.tts.synthesize, chunks[i + 1])
                self.player.play(samples, sr)
                if self._barge:
                    break
        except Exception:
            log.exception("TTS/oynatma hatası")
        finally:
            self.listener.paused = False
            self.listener.echo_mode = False
            if not hp and not self._barge:
                self.listener.mute_for(getattr(self.cfg, "MUTE_AFTER_SPEECH", 0.2))
                self._drain_audio()
            if self._awake:
                self._open_window()
            self.bus.emit(Level(0.0, "out"))
            self.set_state("listening" if self._awake else "idle")

    def _drain_audio(self):
        keep = []
        while True:
            try:
                item = self.inbox.get_nowait()
            except queue.Empty:
                break
            if item[0] not in ("audio", "speech", "wake"):
                keep.append(item)
        for item in keep:
            self.inbox.put(item)