"""Self-learning skills: Jarvis builds new voice commands out of the skills it already has.
- teach:  "when I say 'work time', open VS Code on the left and Edge on the right and start study mode"
- record: "save what I just did as 'morning setup'" (the last commands you gave, in order)
Saved to user_commands.json (phrase -> list of actions); the rule brain picks them up instantly.
No new code is generated or executed: only existing, validated skills are chained."""
import json
import os
import time
from polaris.core.text import fold
from polaris.skills.base import Skill, Result

UC = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "user_commands.json")
_NOT_CHAINABLE = {"recipe.save", "skills.teach", "skills.learn_last","skills.record", "skills.list", "skills.forget", "system.quit", "files.change",
                  "files.clean", "text.dictation"}

def _load():
    try:
        with open(UC, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}

def _save(d):
    tmp = UC + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(d, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, UC)

def _phrase(p):
    return " ".join(fold(p).split()).strip(" '\"")

class TeachSkill(Skill):
    name = "skills.teach"
    description = "Learn a new voice command made of existing skills ('when I say X, do Y and Z')"
    risk = "low"
    slow = True
    params = {"phrase": "the trigger phrase", "description": "what it should do, in plain words"}

    def __init__(self, llm, registry):
        self.llm, self.reg = llm, registry

    def describe(self, args):
        return f"I'll learn '{args.get('phrase')}'."

    def run(self, args):
        phrase, desc = _phrase(args.get("phrase", "")), (args.get("description") or "").strip()
        if len(phrase) < 2 or not desc:
            return Result(False, "Tell me the phrase and what it should do.")
        if not self.llm.available():
            return Result(False, "My language model isn't running, I can't learn right now.")
        catalog = "\n".join(l for l in self.reg.catalog().splitlines() if l.split("(")[0].strip("- ") not in _NOT_CHAINABLE)
        out = self.llm.chat([
            {"role": "system", "content": "Turn the user's description into an ordered list of skill calls using ONLY "
             "these skills and their exact parameter names:\n" + catalog +
             '\nReply ONLY with JSON {"actions": [{"skill": "...", "args": {...}}, ...], "summary": "<one short sentence>"}. '
             "If something can't be done with these skills, leave it out and say so in the summary."},
            {"role": "user", "content": desc}], json_mode=True, temperature=0.1, num_predict=500)
        try:
            plan = json.loads(out)
            acts = [a for a in plan.get("actions", []) if isinstance(a, dict) and self.reg.get(a.get("skill"))
                    and a.get("skill") not in _NOT_CHAINABLE]
        except (ValueError, AttributeError):
            acts, plan = [], {}
        if not acts:
            return Result(False, "I couldn't build that from what I can do yet.")
        for a in acts:
            a["args"] = a.get("args") if isinstance(a.get("args"), dict) else {}
        d = _load()
        d[phrase] = acts
        _save(d)
        steps = ", then ".join(a["skill"].split(".")[-1].replace("_", " ") for a in acts)
        card = {"kind": "info", "title": f"New skill // {phrase}",
                "text": "\n".join(f"{i + 1}. {a['skill']}  {json.dumps(a['args'], ensure_ascii=False)}" for i, a in enumerate(acts))}
        return Result(True, f"Learned '{phrase}': {len(acts)} step{'s' if len(acts) != 1 else ''}, {steps}. Say '{phrase}' any time.", card)

class LearnLastSkill(Skill):
    """'Can you learn how to do that?' -> teach the last request Jarvis couldn't handle, using itself as the phrase."""
    name = "skills.learn_last"
    description = "Learn the last request Jarvis couldn't do, as a new voice command"
    risk = "low"
    slow = True

    def __init__(self, ctx, teach):
        self.ctx, self.teach = ctx, teach

    def run(self, args):
        cmd, t = getattr(self.ctx, "last_unable", (None, 0.0))
        if not cmd or time.time() - t > 600:                 # nothing failed: improve the last request instead
            hist = getattr(self.ctx, "history", [])
            cmd = hist[-1][0] if hist else None
        if not cmd:
            return Result(False, "I don't remember anything I couldn't do. Say 'when I say' and teach me a command.")
        if not self.teach.llm.available():
            return Result(False, "My language model isn't running, I can't learn right now.")
        from polaris.skills import recipes
        rec = recipes.RecipeBuilder(self.teach.llm, self.teach.reg).build(cmd)
        if rec and rec["type"] == "desktop":
            return Result(True, f"I can do it like this: {recipes.describe_steps(rec)}.",
                          {"kind": "info", "title": f"New skill // {cmd[:60]}",
                           "text": "\n".join(f"{i + 1}. {json.dumps(s, ensure_ascii=False)}" for i, s in enumerate(rec["steps"]))},
                          followup={"prompt": "Shall I try it now and save it?", "skill": "recipe.save",
                                    "args": {"phrase": cmd, "recipe": rec}})
        if rec:
            res = recipes.run_recipe(rec)
            if res.ok:
                self.ctx.last_unable = (None, 0.0)
                src = rec["url"].split("/")[2]
                return Result(True, f"I found a source, {src}. {res.say}", res.card,
                              followup={"prompt": "Shall I save this as a new command?", "skill": "recipe.save",
                                        "args": {"phrase": cmd, "recipe": rec}})
        res = self.teach.run({"phrase": cmd, "description": cmd})
        if res.ok:
            self.ctx.last_unable = (None, 0.0)
        return res

class RecordSkill(Skill):
    name = "skills.record"
    description = "Save the last commands you gave as a new voice command"
    risk = "low"
    params = {"phrase": "the trigger phrase", "count": "how many recent commands (default: those from the last 10 minutes, max 8)"}

    def __init__(self, ctx):
        self.ctx = ctx

    def run(self, args):
        phrase = _phrase(args.get("phrase", ""))
        log = [x for x in getattr(self.ctx, "action_log", []) if time.time() - x[0] < 600 and x[1] not in _NOT_CHAINABLE]
        try:
            n = int(args.get("count") or 0)
        except ValueError:
            n = 0
        log = log[-(n or 8):]
        if not phrase or not log:
            return Result(False, "Give me a few commands first, then say 'save that as' and a name.")
        acts = [{"skill": s, "args": a} for _, s, a in log]
        d = _load()
        d[phrase] = acts
        _save(d)
        return Result(True, f"Saved {len(acts)} step{'s' if len(acts) != 1 else ''} as '{phrase}'.",
                      {"kind": "info", "title": f"New skill // {phrase}",
                       "text": "\n".join(f"{i + 1}. {a['skill']}  {json.dumps(a['args'], ensure_ascii=False)}" for i, a in enumerate(acts))})

class ListSkills(Skill):
    name = "skills.list"
    description = "List the voice commands Jarvis has learned"
    risk = "none"

    def run(self, args):
        d = {k: v for k, v in _load().items() if not k.startswith("_")}
        if not d:
            return Result(True, "I haven't learned any custom commands yet. Say 'when I say' and teach me one.")
        return Result(True, f"I know {len(d)} custom command{'s' if len(d) != 1 else ''}: " + ", ".join(list(d)[:6]) + ".",
                      {"kind": "info", "title": "Learned skills",
                       "text": "\n".join(f"• {k}: " + ", ".join(a.get("skill", "") for a in v) for k, v in d.items())})

class ForgetSkill(Skill):
    name = "skills.forget"
    description = "Delete a learned voice command"
    risk = "low"
    params = {"phrase": "the command to forget"}

    def run(self, args):
        q = _phrase(args.get("phrase", ""))
        d = _load()
        hit = next((k for k in d if not k.startswith("_") and (k == q or q in k)), None)
        if not hit:
            return Result(False, f"I don't have a command called {q}.")
        d.pop(hit)
        _save(d)
        return Result(True, f"Forgot '{hit}'.")
