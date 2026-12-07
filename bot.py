# language: Python 3.10+
# file: bot.py
# deps: python-telegram-bot[job-queue], flask, gunicorn, requests, groq

import os
import sqlite3
import logging
import threading
import random
from datetime import timedelta

from flask import Flask
from telegram import Update
from telegram.ext import (
    Application, CommandHandler, MessageHandler, filters, ContextTypes,
)
from groq import Groq

# ---- تنظیمات ----
BOT_TOKEN = os.environ.get("BOT_TOKEN", "PUT_YOUR_TOKEN_HERE")
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "PUT_YOUR_GROQ_KEY_HERE")
DB_PATH = "bot.db"

logging.basicConfig(format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO)
log = logging.getLogger("forge-bot")

# ---- وب‌سرور برای بیدار نگه داشتن ----
web_app = Flask(__name__)
@web_app.route("/")
def home(): return "Forge bot is alive.", 200
def run_web(): web_app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))

# ---- دیتابیس ----
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with db() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS scheduled (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                interval_min INTEGER NOT NULL,
                active INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS keywords (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                word TEXT NOT NULL UNIQUE
            );
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
        """)

def get_setting(key, default=None):
    with db() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default

def set_setting(key, value):
    with db() as conn:
        conn.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))

# ---- زمان‌بندی فوروارد ----
async def job_forward(context: ContextTypes.DEFAULT_TYPE):
    data = context.job.data
    group_id = get_setting("group_id")
    if not group_id: return
    try:
        await context.bot.forward_message(chat_id=int(group_id), from_chat_id=data["user_id"], message_id=data["message_id"])
    except Exception as e: log.warning("forward failed id=%s: %s", data["id"], e)

def schedule_job(app: Application, row):
    name = f"fwd_{row['id']}"
    for j in app.job_queue.get_jobs_by_name(name): j.schedule_removal()
    if not row["active"]: return
    app.job_queue.run_repeating(job_forward, interval=timedelta(minutes=row["interval_min"]),
        first=timedelta(minutes=row["interval_min"]), name=name,
        data={"id": row["id"], "user_id": row["user_id"], "message_id": row["message_id"]})

def reload_jobs(app: Application):
    with db() as conn:
        rows = conn.execute("SELECT * FROM scheduled WHERE active=1").fetchall()
    for row in rows: schedule_job(app, row)

# ---- هوش مصنوعی (Groq) ----
ai_client = Groq(api_key=GROQ_API_KEY)

async def handle_ai(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or not msg.text: return
    
    # فقط تو گروه‌ها یا چت خصوصی که ربات رو صدا زدن یا ریپلای کردن
    is_private = msg.chat.type == "private"
    is_mentioned = "@" + context.bot.username in msg.text
    is_reply = msg.reply_to_message and msg.reply_to_message.from_user.id == context.bot.id
    
    if not (is_private or is_mentioned or is_reply): return

    user_text = msg.text.replace("@" + context.bot.username, "").strip()
    if not user_text: return

    try:
        response = ai_client.chat.completions.create(
            messages=[
                {"role": "system", "content": "تو یک دوست ایرانی صمیمی، خوش‌برخورد و کمی شوخ هستی. فارسی رو خیلی خودمونی، با اصطلاحات عامیانه و مثل یک آدم واقعی حرف بزن. جواب‌هات کوتاه و مختصر باشه."},
                {"role": "user", "content": user_text}
            ],
            model="llama-3.3-70b-versatile",
            temperature=0.7,
            max_tokens=300,
        )
        reply = response.choices[0].message.content
        await msg.reply_text(reply)
    except Exception as e:
        log.error(f"AI error: {e}")
        await msg.reply_text("ذهن من الان قفل کرده، یه بار دیگه امتحان کن.")

# ---- دستورات بات ----
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("سلام! من بات هوشمند توام. هر چی می‌خوای بپرس یا منشنم کن.")

async def cmd_setgroup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    gid = chat.id if chat.type in ("group", "supergroup") else (int(context.args[0]) if context.args else None)
    if not gid: return
    set_setting("group_id", gid)
    await update.message.reply_text(f"گروه هدف: {gid}")

async def on_forward(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg.forward_origin: return
    context.user_data["pending_msg_id"] = msg.message_id
    context.user_data["pending_user_id"] = msg.from_user.id
    await msg.reply_text("هر چند دقیقه یه بار فوروارد بشه؟")

async def on_interval(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if "pending_msg_id" not in context.user_data: return
    if not update.message.text.isdigit(): return
    interval = int(update.message.text)
    with db() as conn:
        cur = conn.execute("INSERT INTO scheduled(user_id,message_id,interval_min) VALUES(?,?,?)",
            (context.user_data["pending_user_id"], context.user_data["pending_msg_id"], interval))
        row_id = cur.lastrowid
        row = conn.execute("SELECT * FROM scheduled WHERE id=?", (row_id,)).fetchone()
    schedule_job(context.application, row)
    context.user_data.pop("pending_msg_id", None)
    context.user_data.pop("pending_user_id", None)
    await update.message.reply_text(f"ثبت شد. id={row_id}")

# ---- main ----
def main():
    init_db()
    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("setgroup", cmd_setgroup))
    app.add_handler(MessageHandler(filters.FORWARDED & filters.ChatType.PRIVATE, on_forward))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE, on_interval))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_ai))

    reload_jobs(app)
    threading.Thread(target=run_web, daemon=True).start()
    log.info("bot starting with AI...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
