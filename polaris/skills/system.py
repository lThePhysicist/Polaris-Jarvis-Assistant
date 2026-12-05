import threading
from datetime import datetime
from polaris.skills.base import Skill, Result

class TimeNow(Skill):
    name = "system.time"
    description = "Tell the current time"
    risk = "none"

    def run(self, args):
        return Result(True, "It's " + datetime.now().strftime("%I:%M %p").lstrip("0") + ".")

class DateToday(Skill):
    name = "system.date"
    description = "Tell today's date and weekday"
    risk = "none"

    def run(self, args):
        return Result(True, "Today is " + datetime.now().strftime("%A, %B %d, %Y") + ".")

class Quit(Skill):
    name = "system.quit"
    description = "Shut down Polaris"

    def __init__(self, on_quit):
        self.on_quit = on_quit

    def describe(self, args):
        return "I'll shut myself down."

    def run(self, args):
        threading.Timer(2.5, self.on_quit).start()     # veda cümlesini söyleyebilsin
        return Result(True, "Goodbye.")