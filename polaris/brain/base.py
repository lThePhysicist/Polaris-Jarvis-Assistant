from dataclasses import dataclass, field
from typing import Protocol

@dataclass
class Action:
    skill: str
    args: dict = field(default_factory=dict)

@dataclass
class Plan:
    say: str = ""                          # reply to speak when no skill is needed
    actions: list = field(default_factory=list)

class Brain(Protocol):
    def understand(self, text: str, addressed: bool = True) -> "Plan | None":
        """None = anlayamadım. addressed=False: Polaris'e söylenmediği belli olmayan cümle
        (sadece kesin kurallara bakılır, LLM kullanılmaz)."""
        ...