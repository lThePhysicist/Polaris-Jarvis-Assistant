"""Tool-calling agent loop for the local Ollama model.
General questions -> the model answers directly. Questions that need fresh web or Reddit data -> the model calls
ddg_search / reddit_search, gets their JSON back and writes the final answer, which is printed as is.

Run:  python -m polaris.agent_loop                       (interactive)
      python -m polaris.agent_loop "your question"       (one shot)
      python -m polaris.agent_loop --model llama3.1:8b --show-tools
Needs a model with tool support (qwen3, qwen2.5, llama3.1+, mistral-nemo ...; the original llama3 has none)."""
import argparse
import contextvars
import json
import sys
import time
import urllib.request

from polaris.tools.ddg_html import DDG_TOOL, ddg_search
from polaris.tools.reddit_search import REDDIT_TOOL, reddit_search
from polaris.tools.browser_opener import BROWSER_TOOL, open_url_in_browser
from polaris.tools.system_tools import (NETWORK_TOOL, SCREENSHOT_TOOL, STATUS_TOOL, network_overview,
                                        system_status, take_screenshot)
from polaris.tools.ollama_manager import OLLAMA_LIST_TOOL, OLLAMA_UPDATE_TOOL, list_models, update_ollama_model

OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_MODEL = "qwen3:4b-instruct"
MAX_STEPS = 4                      # tool rounds per question, so a confused model can't loop forever

SYSTEM = (
    "You are a helpful assistant. Today is {today}. Answer general knowledge questions directly from what you know. "
    "Only when the question needs current information, recent events, prices, or what people say on a specific "
    "platform, call a tool: ddg_search for the web, reddit_search for Reddit posts (use it whenever Reddit or a "
    "subreddit is mentioned; pass the subreddit name without 'r/'), update_ollama_model to download/update a local "
    "model and list_ollama_models to see installed ones (use them only when the user asks). You DO have live access through these tools, "
    "so never say you cannot browse or lack real-time access. If a tool returns an error, say what failed. "
    "After tool results arrive, answer using them and include the relevant URLs. "
    "When the user asks to open a link or start it in a tab ('open it', 'open the first one', 'aç'), call "
    "open_url_in_browser with the exact URL from earlier results; never open links the user did not ask for. "
    "For questions about this PC use take_screenshot, system_status (performance, memory, processes) and "
    "network_overview (open ports, who is connected)."
)

# name -> python function; tool results go back to the model as JSON strings
TOOLS = {
    "ddg_search": lambda a: json.dumps(ddg_search(a.get("query", ""), int(a.get("n", 5) or 5)), ensure_ascii=False),
    "reddit_search": lambda a: reddit_search(a.get("keyword", ""),
                                             [s.strip().removeprefix("/").removeprefix("r/") for s in
                                              (a.get("subreddits") or []) if s.strip()] or None,
                                             int(a.get("limit", 10) or 10), a.get("sort", "relevance"),
                                             a.get("time_filter", "all")),
    "update_ollama_model": lambda a: json.dumps(_confirmed_pull(a.get("model_name", "")), ensure_ascii=False),
    "list_ollama_models": lambda a: json.dumps(list_models(), ensure_ascii=False),
    "open_url_in_browser": lambda a: json.dumps(open_url_in_browser(a.get("url", "")), ensure_ascii=False),
    "take_screenshot": lambda a: json.dumps(take_screenshot(), ensure_ascii=False),
    "system_status": lambda a: json.dumps(system_status(), ensure_ascii=False),
    "network_overview": lambda a: json.dumps(network_overview(), ensure_ascii=False),
}
TOOL_DEFS = [DDG_TOOL, REDDIT_TOOL, OLLAMA_UPDATE_TOOL, OLLAMA_LIST_TOOL, BROWSER_TOOL,
             SCREENSHOT_TOOL, STATUS_TOOL, NETWORK_TOOL]
CONFIRM_PULLS = True             # downloads can be several GB: ask before the model starts one


_ALLOW_PULL = contextvars.ContextVar("allow_pull", default=None)   # per ask(): True / False / None = ask in terminal


def _confirmed_pull(name):
    """Model downloads need consent: allowed by the caller (allow_pull=True / --yes), or a y/N answer in a terminal.
    Without a terminal (web UI, Telegram) and without explicit permission the download is declined."""
    allow = _ALLOW_PULL.get()
    if allow is None and not CONFIRM_PULLS:
        allow = True
    if allow is None and sys.stdin.isatty():
        try:
            allow = input(f"\n  Download/update Ollama model '{name}'? [y/N] ").strip().lower() in ("y", "yes", "e", "evet")
        except EOFError:
            allow = False
    if not allow:
        return {"model": name, "ok": False, "error": "model downloads are not allowed here; the user must confirm"}
    return update_ollama_model(name)


def chat(model, messages, tools=None, timeout=180):
    body = {"model": model, "messages": messages, "stream": False, "options": {"temperature": 0.2, "num_ctx": 8192}}
    if tools:
        body["tools"] = tools
    req = urllib.request.Request(OLLAMA_URL + "/api/chat", data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())["message"]


def run_tool(call):
    fn = call.get("function", {})
    name, args = fn.get("name", ""), fn.get("arguments") or {}
    if isinstance(args, str):                          # some models send arguments as a JSON string
        try:
            args = json.loads(args)
        except ValueError:
            args = {}
    if name not in TOOLS:
        return name, args, json.dumps({"error": f"unknown tool {name}"})
    try:
        return name, args, TOOLS[name](args)
    except Exception as e:
        return name, args, json.dumps({"error": str(e)})


def new_history():
    return [{"role": "system", "content": SYSTEM.format(today=time.strftime("%Y-%m-%d"))}]


def ask(question, model=DEFAULT_MODEL, history=None, show_tools=False, on_tool=None, allow_pull=None):
    """One user turn: model -> (tool calls -> results)* -> final answer. Returns (answer, updated history).
    on_tool(name, args, result_json): optional callback for every tool call (UIs show it as a live log).
    allow_pull: True/False lets a UI decide about model downloads; None = ask in the terminal."""
    token = _ALLOW_PULL.set(allow_pull)
    try:
        return _ask(question, model, history, show_tools, on_tool)
    finally:
        _ALLOW_PULL.reset(token)


def search_and_answer(query, model=DEFAULT_MODEL, on_tool=None, n=6):
    """Forced web research (Telegram /search): always runs ddg_search, then the model answers from the results."""
    args = {"query": query, "n": n}
    result = TOOLS["ddg_search"](args)
    if on_tool:
        on_tool("ddg_search", args, result)
    messages = new_history() + [{"role": "user", "content": "Answer using these web results and cite the URLs.\n"
                                                             f"Question: {query}\nResults JSON: {result}"}]
    return chat(model, messages).get("content", "").strip()


def _ask(question, model, history, show_tools, on_tool):
    messages = history or new_history()
    messages.append({"role": "user", "content": question})
    for _ in range(MAX_STEPS):
        msg = chat(model, messages, TOOL_DEFS)
        messages.append(msg)
        calls = msg.get("tool_calls") or []
        if not calls:
            return msg.get("content", "").strip(), messages
        for call in calls:
            name, args, result = run_tool(call)
            if show_tools:
                print(f"  [tool] {name}({json.dumps(args, ensure_ascii=False)})\n  [json] {result[:600]}", file=sys.stderr)
            if on_tool:
                try:
                    on_tool(name, args, result)
                except Exception:
                    pass
            messages.append({"role": "tool", "content": result, "tool_name": name})
    msg = chat(model, messages)                         # out of tool rounds: answer with what we have
    messages.append(msg)
    return msg.get("content", "").strip(), messages


def main():
    ap = argparse.ArgumentParser(description="Local Ollama agent with web + Reddit tools")
    ap.add_argument("question", nargs="*")
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--show-tools", action="store_true", help="print tool calls and raw JSON results")
    ap.add_argument("--yes", action="store_true", help="don't ask before model downloads")
    a = ap.parse_args()
    global CONFIRM_PULLS
    CONFIRM_PULLS = not a.yes
    if a.question:
        print(ask(" ".join(a.question), a.model, show_tools=a.show_tools)[0])
        return
    history = None
    print(f"Agent ({a.model}). Empty line or Ctrl+C to quit.")
    while True:
        try:
            q = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not q:
            break
        try:
            answer, history = ask(q, a.model, history, a.show_tools)
            print(answer)
        except Exception as e:
            print(f"[error] {e}")


if __name__ == "__main__":
    main()
