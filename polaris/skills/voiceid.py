"""'Learn my voice' / 'forget my voice': speaker verification so Jarvis only obeys you."""
from polaris.skills.base import Skill, Result
from polaris.speech import speaker


class VoiceEnroll(Skill):
    name = "voice.enroll"
    description = "Learn the user's voice so Jarvis only responds to them (or forget it with forget=true)"
    risk = "none"
    params = {"forget": "true to delete the voice profile"}

    def run(self, args):
        g = speaker.GATE
        if g is None or not g.enabled:
            return Result(False, "Voice recognition isn't available. The speaker model is missing.")
        if args.get("forget"):
            g.forget()
            return Result(True, "I forgot your voice. I'll listen to everyone again.")
        g.start_enroll()
        return Result(True, f"Okay. Say {speaker.ENROLL_SAMPLES} normal sentences, one at a time, "
                            "each a few seconds long.")
