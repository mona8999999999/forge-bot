# language: Python 3.10+
# file: bot.py
# deps: python-telegram-bot==22.8, flask, groq

import os
import logging
import threading
import sqlite3

from flask import Flask
from telegram import Update
from telegram.ext import (
    Application, CommandHandler, MessageHandler, filters, ContextTypes,
)
from groq import Groq

BOT_TOKEN = os.environ.get("BOT_TOKEN", "PUT_YOUR_TOKEN_HERE")
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "PUT_YOUR_GROQ_KEY_HERE")
DB_PATH = "bot.db"

logging.basicConfig(format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO)
log = logging.getLogger("forge-bot")

# ---- Web server ----
web_app = Flask(__name__)
@web_app.route("/")
def home(): return "Forge AI bot is alive.", 200
def run_web(): web_app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))

# ---- Database (Memory & Prompts) ----
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with db() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS memory (
                chat_id INTEGER,
                role TEXT,
                content TEXT,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
            );
        """)

def get_setting(key, default="تو یک دستیار هوش مصنوعی فارسی‌زبان، صمیمی و خودمونی هستی."):
    with db() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default

def set_setting(key, value):
    with db() as conn:
        conn.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))

def save_memory(chat_id, role, content):
    with db() as conn:
        conn.execute("INSERT INTO memory(chat_id, role, content) VALUES(?,?,?)", (chat_id, role, content))
        # Keep only last 10 messages per chat to save space
        conn.execute("""DELETE FROM memory WHERE chat_id=? AND id NOT IN 
                        (SELECT id FROM memory WHERE chat_id=? ORDER BY timestamp DESC LIMIT 10)""", (chat_id, chat_id))

def get_memory(chat_id):
    with db() as conn:
        rows = conn.execute("SELECT role, content FROM memory WHERE chat_id=? ORDER BY timestamp ASC", (chat_id,)).fetchall()
    return [{"role": r["role"], "content": r["content"]} for r in rows]

# ---- AI Handler ----
ai_client = Groq(api_key=GROQ_API_KEY)

async def handle_ai(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or not msg.text: return

    is_private = msg.chat.type == "private"
    is_mentioned = context.bot.username and ("@" + context.bot.username) in msg.text
    is_reply = msg.reply_to_message and msg.reply_to_message.from_user.id == context.bot.id

    if not (is_private or is_mentioned or is_reply): return

    user_text = msg.text.replace("@" + (context.bot.username or ""), "").strip()
    if not user_text: return

    # Save user message to memory
    save_memory(msg.chat_id, "user", user_text)

    # Build messages for API
    system_prompt = get_setting("system_prompt")
    messages = [{"role": "system", "content": system_prompt}]
    messages.extend(get_memory(msg.chat_id))

    try:
        response = ai_client.chat.completions.create(
            messages=messages,
            model="openai/gpt-oss-120b",
            temperature=0.7,
            max_tokens=500,
        )
        reply = response.choices[0].message.content.strip()
        
        # Save AI response to memory
        save_memory(msg.chat_id, "assistant", reply)
        await msg.reply_text(reply)
    except Exception as e:
        log.error(f"AI error: {e}")
        await msg.reply_text("مغزم یه لحظه قفل کرد. دوباره بپرس.")

# ---- Commands ----
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("سلام! من دستیار توام. تو چت خصوصی هر چی می‌خوای بپرس، یا تو گروه منشنم کن.\n\nبرای تغییر شخصیتم از /setprompt استفاده کن.")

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
    log.info("AI bot starting...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
