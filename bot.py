# language: Python 3.10+
# file: bot.py
# deps: python-telegram-bot==22.8, flask, openai

import os
import logging
import threading
import sqlite3

from flask import Flask
from telegram import Update
from telegram.ext import (
    Application, CommandHandler, MessageHandler, filters, ContextTypes,
)
from openai import OpenAI

BOT_TOKEN = os.environ.get("BOT_TOKEN", "PUT_YOUR_TOKEN_HERE")
DEEPSEEK_API_KEY = os.environ.get("DEEPSEEK_API_KEY", "PUT_YOUR_DEEPSEEK_KEY_HERE")
DB_PATH = "bot.db"

logging.basicConfig(format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO)
log = logging.getLogger("forge-bot")

# ---- Web server ----
web_app = Flask(__name__)
@web_app.route("/")
def home(): return "Forge AI bot is alive.", 200
def run_web(): web_app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))

# ---- Database ----
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with db() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")

def get_setting(key, default="تو یک دستیار هوش مصنوعی فارسی‌زبان، صمیمی و خودمونی هستی."):
    with db() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default

def set_setting(key, value):
    with db() as conn:
        conn.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))

# ---- AI (DeepSeek) ----
ai_client = OpenAI(
    api_key=DEEPSEEK_API_KEY,
    base_url="https://api.deepseek.com",
)

async def handle_ai(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or not msg.text: return

    is_private = msg.chat.type == "private"
    is_mentioned = context.bot.username and ("@" + context.bot.username) in msg.text
    is_reply = msg.reply_to_message and msg.reply_to_message.from_user.id == context.bot.id

    if not (is_private or is_mentioned or is_reply): return

    user_text = msg.text.replace("@" + (context.bot.username or ""), "").strip()
    if not user_text: return

    system_prompt = get_setting("system_prompt")
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_text}
    ]

    try:
        response = ai_client.chat.completions.create(
            messages=messages,
            model="deepseek-chat",
            temperature=0.9,
            max_tokens=800,
        )
        reply = response.choices[0].message.content.strip()
        await msg.reply_text(reply)
    except Exception as e:
        log.error(f"AI error: {e}")
        await msg.reply_text("مغزم یه لحظه قفل کرد. دوباره بپرس.")

# ---- Commands ----
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("سلام! من دستیار DeepSeek توام. برای تغییر شخصیتم /setprompt رو بزن.")

async def cmd_setprompt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        current = get_setting("system_prompt")
        await update.message.reply_text(f"پرامپت فعلی:\n`{current}`\n\nبرای تغییر: `/setprompt [متن جدید]`", parse_mode="Markdown")
        return
    new_prompt = " ".join(context.args)
    set_setting("system_prompt", new_prompt)
    await update.message.reply_text("شخصیت جدید ذخیره شد!")

# ---- Main ----
def main():
    init_db()
    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("setprompt", cmd_setprompt))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_ai))

    threading.Thread(target=run_web, daemon=True).start()
    log.info("DeepSeek bot starting...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
