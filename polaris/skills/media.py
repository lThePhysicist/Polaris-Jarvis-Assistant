from polaris.skills.keyinput import Controller, Key
from polaris.skills.base import Skill, Result

_KB = Controller()
_ACTIONS = {
    "play_pause": (Key.media_play_pause, 1, "Done.", "I'll play or pause the media."),
    "next": (Key.media_next, 1, "Next.", "I'll skip to the next track."),
    "prev": (Key.media_previous, 1, "Previous.", "I'll go back to the previous track."),
    "vol_up": (Key.media_volume_up, 5, "Volume up.", "I'll turn the volume up."),
    "vol_down": (Key.media_volume_down, 5, "Volume down.", "I'll turn the volume down."),
    "mute": (Key.media_volume_mute, 1, "Done.", "I'll toggle mute."),
}

class MediaKey(Skill):
    name = "media.key"
    description = "Media keys: play_pause, next, prev, vol_up, vol_down, mute"
    params = {"action": "play_pause | next | prev | vol_up | vol_down | mute"}

    def describe(self, args):
        return _ACTIONS.get(args.get("action"), (None, 0, "", "I'll press a media key."))[3]

    def run(self, args):
        item = _ACTIONS.get(args.get("action"))
        if not item:
            return Result(False, "I don't know that media command.")
        key, times, msg, _ = item
        for _ in range(times):
            _KB.tap(key)
        return Result(True, msg)