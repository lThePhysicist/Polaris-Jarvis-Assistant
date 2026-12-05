"""Thinking skill: "think about X", "think it through", "think again".
The local model answers in one shot by default. Here it works in three passes, like a person who drafts, checks
and rewrites: 1) break the question into facts, unknowns and steps (with what Jarvis already knows about you and
the current topic), 2) draft an answer from that plan, 3) critique the draft for mistakes, gaps and contradictions
and write the corrected final answer. The plan and the critique are shown on the stage card so you can see *how*
it thought. "think again" re-runs the last question with the previous answer as something to improve on.
Costs ~3 text-model calls (~5-15 s on the GPU); the normal fast path is untouched."""
import json
import logging
import time
from polaris.skills.base import Result, Skill

log = logging.getLogger("polaris.think")


class Think(Skill):
    name = "reason.think"
    description = "Think carefully about a question: plan, draft, self-critique, improved answer (slower, more careful)"
    risk = "none"
    slow = True
    params = {"question": "what to think about; empty = think again about the last question"}

    def __init__(self, llm, ctx):
        self.llm, self.ctx = llm, ctx
        self.last = None                                  # (question, final answer)

    def _ask(self, system, user, n=500, js=False):
        return self.llm.chat([{"role": "system", "content": system}, {"role": "user", "content": user}],
                             json_mode=js, temperature=0.3, num_predict=n)

    def run(self, args):
        q = (args.get("question") or "").strip(" ?.")
        previous = ""
        if not q and self.last:
            q, previous = self.last
        if not q:
            hist = getattr(self.ctx, "history", [])
            if hist:
                q, previous = hist[-1][0], hist[-1][1]
        if not q:
            return Result(False, "What should I think about?")
        if not self.llm.available():
            return Result(False, "My language model isn't running.")
        known = ""
        try:
            from polaris.core import memory
            mem = memory.relevant(q)
            if mem:
                known = "What you know about the user / earlier talks:\n" + "\n".join("- " + m for m in mem) + "\n"
        except Exception:
            pass
        topic = f"Current topic: {self.ctx.topic}\n" if getattr(self.ctx, "topic", "") else ""
        t0 = time.time()
        plan = self._ask(
            "You are the careful reasoning step of a voice assistant. Do NOT answer yet. Write a short plan as bullet "
            "points: the key facts you are sure of, what is uncertain or must be assumed, and the steps to reach a good "
            "answer. Max 8 bullets.", known + topic + f"Question: {q}", 350)
        draft = self._ask(
            "Answer the question using the plan. Be concrete and correct; say what is uncertain.",
            f"Question: {q}\nPlan:\n{plan}" + (f"\nPrevious answer to improve on:\n{previous}" if previous else ""), 450)
        review = self._ask(
            "You check an answer like a strict reviewer. Find factual errors, logic gaps, contradictions, missing "
            "important points and overconfidence. Then write the corrected final answer. Reply ONLY JSON "
            '{"problems": ["..."], "final": "<the improved answer, 2-4 spoken sentences, no lists or markdown>"}',
            f"Question: {q}\nDraft answer:\n{draft}", 500, js=True)
        try:
            d = json.loads(review)
            final, problems = str(d.get("final") or draft).strip(), [str(p) for p in d.get("problems") or []][:5]
        except ValueError:
            final, problems = draft.strip(), []
        self.last = (q, final)
        log.info("think %.1fs: %d problems found in the draft", time.time() - t0, len(problems))
        text = (final + "\n\nHOW I THOUGHT\n" + plan.strip() +
                ("\n\nWHAT I FIXED IN MY FIRST DRAFT\n" + "\n".join("- " + p for p in problems) if problems else ""))
        try:
            self.ctx.add_turn(q, final)
        except Exception:
            pass
        return Result(True, final, {"kind": "answer", "title": f"Thinking // {q[:70]}", "text": text})
