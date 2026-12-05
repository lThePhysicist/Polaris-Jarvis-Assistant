"""Gradio web UI for the Polaris agent: chat + live tool log (the --show-tools view).
Run:  python -m polaris.interfaces.web_ui            -> http://127.0.0.1:7860  (this PC only)
      python -m polaris.interfaces.web_ui --port 8000 --model qwen2.5:3b
Listens on 127.0.0.1 only. To use it from another device prefer a VPN/Tailscale over --host 0.0.0.0."""
import argparse
import json
import queue
import threading
import time

import gradio as gr

from polaris import agent_loop
from polaris.tools.ollama_manager import list_models


def _models():
    ms = list_models()
    names = [m["name"] for m in ms] if isinstance(ms, list) else []
    return names or [agent_loop.DEFAULT_MODEL]


def _log_entry(name, args, result):
    try:
        pretty = json.dumps(json.loads(result), indent=2, ensure_ascii=False)
    except (ValueError, TypeError):
        pretty = str(result)
    return (f"### {time.strftime('%H:%M:%S')}  `{name}`\n"
            f"**args:** `{json.dumps(args, ensure_ascii=False)}`\n```json\n{pretty[:6000]}\n```\n")


def respond(message, chat, state, model, allow_pull, logs):
    """Streams: user message appears at once, tool calls show up in the log tab live, then the answer."""
    message = (message or "").strip()
    if not message:
        yield "", chat, state, logs
        return
    chat = chat + [{"role": "user", "content": message}, {"role": "assistant", "content": "…"}]
    yield "", chat, state, logs
    events, box = queue.Queue(), {}

    def work():
        try:
            box["answer"], box["history"] = agent_loop.ask(
                message, model, state or None, on_tool=lambda n, a, r: events.put((n, a, r)), allow_pull=allow_pull)
        except Exception as e:
            box["answer"] = f"⚠️ Error: {e}"
        events.put(None)

    threading.Thread(target=work, daemon=True).start()
    while True:
        ev = events.get()
        if ev is None:
            break
        name, args, _ = ev
        logs = _log_entry(*ev) + "\n" + logs
        chat[-1]["content"] = f"🔧 `{name}` çalışıyor… {json.dumps(args, ensure_ascii=False)[:120]}"
        yield "", chat, state, logs
    chat[-1]["content"] = box.get("answer") or "(empty answer)"
    yield "", chat, box.get("history", state), logs


def build(default_model):
    with gr.Blocks(title="Polaris Agent") as ui:
        gr.Markdown("## 🛰️ Polaris Agent\nYerel Ollama modeli + web / Reddit / Ollama araçları")
        state = gr.State(None)                      # agent_loop message history (incl. tool messages)
        with gr.Row():
            models = _models()
            model = gr.Dropdown(models, value=default_model if default_model in models else models[0],
                                label="Model", scale=3)
            allow_pull = gr.Checkbox(False, label="Model indirmelerine izin ver", scale=2)
            clear = gr.Button("🗑️ Yeni sohbet", scale=1)
        with gr.Tabs():
            with gr.Tab("💬 Sohbet"):
                chat = gr.Chatbot(height=520)                 # Gradio 6: messages format is the default
                with gr.Row():
                    box = gr.Textbox(placeholder="Bir şey sor… (güncel bilgi gerekiyorsa araçları kendisi çağırır)",
                                     show_label=False, scale=8, autofocus=True)
                    send = gr.Button("Gönder", variant="primary", scale=1)
            with gr.Tab("🧪 Developer Logs"):
                gr.Markdown("Tetiklenen araçlar ve dönen ham JSON (en yenisi üstte).")
                logs = gr.Markdown("_Henüz araç çağrısı yok._")
                clear_logs = gr.Button("Logları temizle")
        inputs = [box, chat, state, model, allow_pull, logs]
        outputs = [box, chat, state, logs]
        box.submit(respond, inputs, outputs)
        send.click(respond, inputs, outputs)
        clear.click(lambda: ([], None), None, [chat, state])
        clear_logs.click(lambda: "_Loglar temizlendi._", None, logs)
    return ui


def main():
    ap = argparse.ArgumentParser(description="Polaris agent web UI")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=7860)
    ap.add_argument("--model", default=agent_loop.DEFAULT_MODEL)
    a = ap.parse_args()
    build(a.model).queue().launch(server_name=a.host, server_port=a.port, inbrowser=True, theme=gr.themes.Soft())


if __name__ == "__main__":
    main()
