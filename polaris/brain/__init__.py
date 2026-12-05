import logging
from polaris.brain.ollama import OllamaBrain
from polaris.brain.rules import RuleBrain
from polaris.brain.smart_rules import SmartRules
from polaris.brain.stage_rules import StageRules

log = logging.getLogger("polaris.brain")

def build_brain(cfg, registry, llm, ctx):
    rules = SmartRules(StageRules(RuleBrain(cfg)), ctx)
    if cfg.BRAIN == "rules":
        log.info("beyin: sadece kurallar")
        return rules
    log.info("beyin: kurallar + yerel LLM (%s), Ollama açılınca devreye girer", cfg.OLLAMA_MODEL)
    return OllamaBrain(llm, registry, rules, ctx)