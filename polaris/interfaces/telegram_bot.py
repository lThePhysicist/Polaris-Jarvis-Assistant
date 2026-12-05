"""Telegram control for the Polaris agent (python-telegram-bot v21+, async).
Env:  TELEGRAM_BOT_TOKEN  (from @BotFather)
      ALLOWED_CHAT_ID     (your numeric Telegram id; several allowed, comma separated)
Run:  python -m polaris.interfaces.telegram_bot
Commands: /search <query>  web research  ·  /models  ·  /pull <model>  ·  /screenshot  ·  /status  ·  /net
          /reset  new conversation  ·  /id  show your chat id  ·  plain text  chat with the agent
Anyone not in ALLOWED_CHAT_ID gets silence for every command (logged); only /id answers, showing the sender
their own chat id so you can set it up. It reveals nothing about the system."""
import asyncio
import json
import logging
import os
import time

from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

from polaris import agent_loop
from polaris.tools.ollama_manager import list_models, update_ollama_model
from polaris.tools.system_tools import network_overview, system_status, take_screenshot

log = logging.getLogger("polaris.telegram")
MODEL = os.environ.get("POLARIS_MODEL", agent_loop.DEFAULT_MODEL)
MAX_MSG = 4000                                   # Telegram limit is 4096 characters


def _allowed_ids():
    raw = os.environ.get("ALLOWED_CHAT_ID", "")
    return {int(x) for x in raw.replace(" ", "").split(",") if x.lstrip("-").isdigit()}


ALLOWED = _allowed_ids()


def authorized(fn):
    """Only ALLOWED_CHAT_ID may use the bot; /id still answers so you can find your id during setup."""
    async def wrapper(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        chat = update.effective_chat
        if chat is None or chat.id not in ALLOWED:
            user = update.effective_user
            log.warning("unauthorized: chat %s user %s (%s)", chat and chat.id, user and user.id,
                        user and user.username)
            return
        return await fn(update, ctx)
    return wrapper


async def send_long(update, text):
    text = text or "(empty answer)"
    for i in range(0, len(text), MAX_MSG):
        await update.effective_message.reply_text(text[i:i + MAX_MSG], disable_web_page_preview=True)


async def typing(update, ctx):
    await ctx.bot.send_chat_action(update.effective_chat.id, ChatAction.TYPING)


def _tool_note(notes, photos=None):
    def note(name, args, result):
        notes.append(f"🔧 {name} {json.dumps(args, ensure_ascii=False)[:150]}")
        if name == "take_screenshot" and photos is not None:        # the agent took one: send it back
            try:
                r = json.loads(result)
                if r.get("ok"):
                    photos.append(r["path"])
            except ValueError:
                pass
    return note


# ---------- commands ----------
async def cmd_id(update: Update, ctx):
    await update.effective_message.reply_text(f"Chat id: {update.effective_chat.id}")


@authorized
async def cmd_start(update: Update, ctx):
    await update.effective_message.reply_text(
        "Polaris agent ready.\n/search <query> – web research\n/models – installed models\n"
        "/pull <model> – download/update a model\n/screenshot – screen capture\n/status – CPU, RAM, disks, "
        "processes\n/net – open ports and connections\n/reset – new conversation\nOr just write a message.")


@authorized
async def cmd_search(update: Update, ctx):
    query = " ".join(ctx.args).strip()
    if not query:
        await update.effective_message.reply_text("Usage: /search <query>")
        return
    await typing(update, ctx)
    notes = []
    try:
        answer = await asyncio.to_thread(agent_loop.search_and_answer, query, MODEL, _tool_note(notes))
    except Exception as e:
        answer = f"⚠️ Error: {e}"
    await send_long(update, "\n".join(notes + ["", answer]).strip())


@authorized
async def cmd_models(update: Update, ctx):
    ms = await asyncio.to_thread(list_models)
    if isinstance(ms, dict):
        await update.effective_message.reply_text(f"⚠️ Ollama: {ms.get('error')}")
        return
    lines = [f"• {m['name']} ({m['size_gb']} GB){'  ← active' if m['name'] == MODEL else ''}" for m in ms]
    await update.effective_message.reply_text("Installed models:\n" + "\n".join(lines))


@authorized
async def cmd_pull(update: Update, ctx):
    name = " ".join(ctx.args).strip()
    if not name:
        await update.effective_message.reply_text("Usage: /pull <model>, e.g. /pull qwen3:4b-instruct")
        return
    await update.effective_message.reply_text(f"⏬ Pulling {name}… this can take a while.")
    res = await asyncio.to_thread(update_ollama_model, name, False)
    msg = f"✅ {name} ready ({res.get('seconds')} s)" if res.get("ok") else f"❌ {name}: {res.get('error')}"
    await update.effective_message.reply_text(msg)


async def send_photo(update, path, caption=""):
    with open(path, "rb") as f:
        await update.effective_message.reply_photo(f, caption=caption[:1000])


@authorized
async def cmd_screenshot(update: Update, ctx):
    res = await asyncio.to_thread(take_screenshot)
    if not res.get("ok"):
        await update.effective_message.reply_text(f"❌ Screenshot failed: {res.get('error')}")
        return
    await send_photo(update, res["path"], f"🖥️ {time.strftime('%H:%M:%S')} · {res['size']}")


def _status_text(s):
    if "error" in s:
        return f"❌ {s['error']}"
    lines = [f"🖥️ CPU {s['cpu_pct']:.0f}% ({s['cores']} cores) · RAM {s['memory']['used_pct']:.0f}% "
             f"({s['memory']['used_gb']}/{s['memory']['total_gb']} GB) · up {s['uptime']}"]
    if s.get("battery"):
        lines.append(f"🔋 {s['battery']['pct']}%{' (charging)' if s['battery']['plugged'] else ''}")
    lines += [f"💾 {d['drive']} {d['used_pct']:.0f}% used, {d['free_gb']} GB free" for d in s["disks"]]
    lines.append("\nTop CPU:")
    lines += [f"  {p['name']} ({p['pid']}): {p['cpu']:.0f}%" for p in s["top_cpu"]]
    lines.append("Top memory:")
    lines += [f"  {p['name']} ({p['pid']}): {p['mem_mb']} MB" for p in s["top_memory"]]
    return "\n".join(lines)


@authorized
async def cmd_status(update: Update, ctx):
    await update.effective_message.reply_text(_status_text(await asyncio.to_thread(system_status)))


@authorized
async def cmd_net(update: Update, ctx):
    n = await asyncio.to_thread(network_overview)
    if "error" in n:
        await update.effective_message.reply_text(f"❌ {n['error']}")
        return
    lines = [f"🌐 Listening ports: {n['listening_count']} ({n['localhost_only_count']} localhost-only) · "
             f"established connections: {n['established_count']}", "\n⚠️ Reachable from the network:"]
    lines += [f"  :{l['port']} on {l['addr']} – {l['process']} ({l['pid']})" for l in n["exposed_to_network"]] or ["  none"]
    lines.append("\nConnections per process:")
    lines += [f"  {k}: {v}" for k, v in n["connections_per_process"].items()]
    await send_long(update, "\n".join(lines))


@authorized
async def cmd_reset(update: Update, ctx):
    ctx.chat_data.pop("history", None)
    await update.effective_message.reply_text("New conversation.")


@authorized
async def on_text(update: Update, ctx):
    text = (update.effective_message.text or "").strip()
    if not text:
        return
    await typing(update, ctx)
    notes, photos = [], []
    try:
        # plain chat may still use tools; model downloads only via the explicit /pull command
        answer, history = await asyncio.to_thread(agent_loop.ask, text, MODEL, ctx.chat_data.get("history"),
                                                  False, _tool_note(notes, photos), False)
        ctx.chat_data["history"] = history[:1] + history[-39:] if len(history) > 40 else history   # keep system
    except Exception as e:
        answer = f"⚠️ Error: {e}"
    for p in photos:
        await send_photo(update, p)
    await send_long(update, "\n".join(notes + ([""] if notes else []) + [answer]))


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)            # httpx logs the URL, which contains the token
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        raise SystemExit("Set TELEGRAM_BOT_TOKEN (from @BotFather).")
    if not ALLOWED:
        log.warning("ALLOWED_CHAT_ID is not set: the bot answers nobody. Send /id to it, then set that number.")
    app = Application.builder().token(token).concurrent_updates(False).build()
    app.add_handler(CommandHandler("id", cmd_id))
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_start))
    app.add_handler(CommandHandler("search", cmd_search))
    app.add_handler(CommandHandler("models", cmd_models))
    app.add_handler(CommandHandler("pull", cmd_pull))
    app.add_handler(CommandHandler("reset", cmd_reset))
    app.add_handler(CommandHandler("screenshot", cmd_screenshot))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CommandHandler("net", cmd_net))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    log.info("Telegram bot running (model %s, allowed chats %s)", MODEL, sorted(ALLOWED) or "none")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
