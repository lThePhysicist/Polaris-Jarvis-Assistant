from dataclasses import dataclass

@dataclass
class Result:
    ok: bool
    say: str = ""
    card: dict | None = None        # tam ekran sahnede gösterilecek kart
    followup: dict | None = None    # konuştuktan sonra sorulacak soru: {"prompt", "skill", "args"} (evet derse çalışır)

class Skill:
    """Her beceri kendini tarif eder (describe) ve çalıştırır (run). Arayüz/ses bilmez."""
    name: str = ""
    description: str = ""          # LLM'e gösterilen kısa tarif
    risk: str = "low"              # none (sadece okur) | low | high
    slow: bool = False             # True: uzun sürer, ekranda "On it..." gösterilir
    params: dict = {}              # {"parametre": "açıklama"}

    def describe(self, args: dict) -> str:
        return self.description

    def run(self, args: dict) -> Result:
        raise NotImplementedError