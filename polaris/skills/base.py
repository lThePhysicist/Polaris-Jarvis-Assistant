from dataclasses import dataclass

@dataclass
class Result:
    ok: bool
    say: str = ""
    card: dict | None = None        # card to show on the full-screen stage
    followup: dict | None = None    # question to ask after speaking: {"prompt", "skill", "args"} (runs on "yes")

class Skill:
    """Her beceri kendini tarif eder (describe) ve çalıştırır (run). Arayüz/ses bilmez."""
    name: str = ""
    description: str = ""          # short description shown to the LLM
    risk: str = "low"              # none (sadece okur) | low | high
    slow: bool = False             # True: takes a while, shows "On it..."
    params: dict = {}              # {"param": "description"}

    def describe(self, args: dict) -> str:
        return self.description

    def run(self, args: dict) -> Result:
        raise NotImplementedError