import threading

class Context:
    """Konuşmalar arası ortak hafıza: güncel konu, son konuşmalar, açık harita, son eylem, son kart, sahne açık mı."""
    def __init__(self):
        self._topic = None
        self.depth = 0               # how many times "more" was asked on the same topic
        from polaris.core import memory
        self.history = memory.recent_turns()   # [(user, assistant), ...] last 6 turns, survives restarts
        self.last_action = None      # for corrections: "I said ..."
        self.last_card = None        # last card shown on the stage
        self.stage_visible = False
        self.expect = None           # "claude" | "youtube": next sentence is input for that
        self.map = None              # state of the open map (lat, lon, z, ...)
        self.route = None            # last route: dest, start, mode, links
        self.files = []              # last file list (for 'open number two', 'delete it')
        self.dictation = False       # dictation mode: speech is typed, not executed
        self.last_scene = None       # last photo analysis: {"t", "path", "items", "scene", "text"}
        self.scene_person = ""        # last person/face zoomed or researched ("him", "her")
        self.scene_focus = ""         # tag of the last zoomed / researched item ("analyze him" refers to it)
        self.last_unable = (None, 0.0)  # (request, time) the last thing I said I couldn't do
        self.action_log = []         # [(time, skill, args)] what you asked me to do, for 'save that as ...'
        self.yt_query = None         # query of the last YouTube search
        self._lock = threading.Lock()

    @property
    def topic(self):
        return self._topic

    @topic.setter
    def topic(self, value):
        if value != self._topic:
            self._topic, self.depth = value, 0

    def add_turn(self, user, assistant):
        with self._lock:
            self.history.append(((user or "")[:200], (assistant or "")[:300]))
            del self.history[:-6]
        from polaris.core import memory
        memory.log_turn(user, assistant)

    def set_card(self, event):
        if not str(event.data.get("kind", "")).startswith("_"):
            with self._lock:
                self.last_card = event.data