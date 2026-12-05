# State -> (R, G, B). All colours in one place.
COLORS = {
    "idle": (0, 170, 255),
    "listening": (60, 255, 210),
    "thinking": (130, 150, 255),
    "speaking": (0, 220, 255),
    "confirming": (255, 170, 40),
}

LABELS = {
    "idle": "READY",
    "listening": "LISTENING",
    "thinking": "THINKING",
    "speaking": "SPEAKING",
    "confirming": "AWAITING CONFIRMATION",
}