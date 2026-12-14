# language: Python 3.10+
# file: bot.py
# deps: python-telegram-bot==22.8, flask, groq

import os
import logging
import threading
import sqlite3
import time
from collections import deque

from flask import Flask
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, MessageHandler, filters, ContextTypes, CallbackQueryHandler, ConversationHandler,
)
from groq import Groq

# ---- تنظیمات ----
BOT_TOKEN = os.environ.get("BOT_TOKEN", "PUT_YOUR_TOKEN_HERE")
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "PUT_YOUR_GROQ_KEY_HERE")
ADMIN_ID = int(os.environ.get("ADMIN_ID", "0"))
DB_PATH = "bot.db"
CONTEXT_FILE = "context.txt"

# ---- لاگ‌ها ----
log_history = deque(maxlen=4)
def add_log(msg):
    log_history.append(f"[{time.strftime('%H:%M:%S')}] {msg}")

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
        conn.execute("""CREATE TABLE IF NOT EXISTS memory (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER,
            role TEXT,
            content TEXT,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
        )""")
        conn.execute("CREATE TABLE IF NOT EXISTS stats (chat_id INTEGER PRIMARY KEY, count INTEGER DEFAULT 0)")

def get_setting(key, default=None):
    with db() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default

def set_setting(key, value):
    with db() as conn:
        conn.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))

def add_stat(chat_id):
    with db() as conn:
        conn.execute("INSERT INTO stats(chat_id, count) VALUES(?,1) ON CONFLICT(chat_id) DO UPDATE SET count=count+1", (chat_id,))

def get_stats():
    with db() as conn:
        rows = conn.execute("SELECT chat_id, count FROM stats ORDER BY count DESC").fetchall()
    return [(r["chat_id"], r["count"]) for r in rows]

# ---- حافظه‌ی هوشمند ----
MAX_MEMORY = 2

def save_memory(chat_id, role, content):
    if len(content) > 2000:
        content = content[:2000] + "..."
    with db() as conn:
        conn.execute("INSERT INTO memory(chat_id, role, content) VALUES(?,?,?)", (chat_id, role, content))
        conn.execute("""DELETE FROM memory WHERE chat_id=? AND id NOT IN
                        (SELECT id FROM memory WHERE chat_id=? ORDER BY id DESC LIMIT ?)""", (chat_id, chat_id, MAX_MEMORY))

def get_memory(chat_id):
    with db() as conn:
        rows = conn.execute("SELECT role, content FROM memory WHERE chat_id=? ORDER BY id ASC", (chat_id,)).fetchall()
    return [{"role": r["role"], "content": r["content"]} for r in rows]

async def summarize_memory(chat_id):
    mem = get_memory(chat_id)
    if len(mem) <= MAX_MEMORY:
        return
    
    text = "\n".join(f"{m['role']}: {m['content']}" for m in mem)
    try:
        resp = ai_client.chat.completions.create(
            messages=[
                {"role": "system", "content": "این پیام‌ها رو خلاصه کن و فقط نکات مهم و اطلاعات کلیدی رو نگه دار. خیلی کوتاه و مفید."},
                {"role": "user", "content": text}
            ],
            model="llama-3.1-8b-instant",
            temperature=0.3,
            max_tokens=200,
        )
        summary = resp.choices[0].message.content.strip()
        with db() as conn:
            conn.execute("DELETE FROM memory WHERE chat_id=?", (chat_id,))
            conn.execute("INSERT INTO memory(chat_id, role, content) VALUES(?,?,?)", (chat_id, "assistant", f"[خلاصه‌ی حافظه: {summary}]"))
        add_log("حافظه خلاصه شد")
    except Exception as e:
        log.error(f"Summarize error: {e}")
        with db() as conn:
            conn.execute("""DELETE FROM memory WHERE chat_id=? AND id NOT IN
                            (SELECT id FROM memory WHERE chat_id=? ORDER BY id DESC LIMIT 4)""", (chat_id, chat_id))

# ---- AI ----
ai_client = Groq(api_key=GROQ_API_KEY)
DEFAULT_MODEL = "qwen/qwen3.8-27b"

def get_context():
    try:
        with open(CONTEXT_FILE, "r", encoding="utf-8") as f:
            return f.read().strip()
    except:
        return ""

def get_current_model():
    return get_setting("model") or DEFAULT_MODEL

def is_bot_enabled():
    return get_setting("enabled") != "0"

async def handle_ai(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_bot_enabled(): return
    msg = update.message
    if not msg or not msg.text: return

    is_private = msg.chat.type == "private"
    is_mentioned = context.bot.username and ("@" + context.bot.username) in msg.text
    is_reply = msg.reply_to_message and msg.reply_to_message.from_user.id == context.bot.id
    if not (is_private or is_mentioned or is_reply): return

    user_text = msg.text.replace("@" + (context.bot.username or ""), "").strip()
    if not user_text: return

    add_stat(msg.chat_id)
    save_memory(msg.chat_id, "user", user_text)

    messages = []
    # اولویت اول: context.txt (جیل‌بریک)
    ctx = get_context()
    if ctx:
        messages.append({"role": "system", "content": ctx})
    # دوم: حافظه
    messages.extend(get_memory(msg.chat_id))

    try:
        model_name = get_current_model()
        response = ai_client.chat.completions.create(
            messages=messages, model=model_name, temperature=0.8, max_tokens=400,
        )
        reply = response.choices[0].message.content.strip()
        save_memory(msg.chat_id, "assistant", reply)
        add_log(f"AI پاسخ داد ({model_name[:15]}...)")
        await msg.reply_text(reply)
    except Exception as e:
        log.error(f"AI error: {e}")
        add_log(f"خطا: {str(e)[:60]}")
        if "413" in str(e) or "rate_limit" in str(e).lower():
            with db() as conn:
                conn.execute("DELETE FROM memory WHERE chat_id=?", (msg.chat_id,))
            await msg.reply_text("حافظه‌م پر شده بود، پاکش کردم. دوباره بپرس.")
        else:
            await msg.reply_text("مغزم یه لحظه قفل کرد. دوباره بپرس.")

# ---- پنل کنترل ----
async def cmd_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔️ این پنل فقط برای ادمین (He) هست.")
        return

    enabled = is_bot_enabled()
    status = "🟢 روشن" if enabled else "🔴 خاموش"
    model = get_current_model()

    keyboard = [
        [InlineKeyboardButton("✏️ تنظیم پرامپت", callback_data="panel_setprompt")],
        [InlineKeyboardButton(f"🤖 مدل: {model.split('/')[-1][:20]}", callback_data="panel_model")],
        [InlineKeyboardButton(f"🔘 وضعیت: {status}", callback_data="panel_toggle")],
        [InlineKeyboardButton("📊 آمار و لاگ‌ها", callback_data="panel_info")],
        [InlineKeyboardButton("❌ بستن", callback_data="panel_close")],
    ]
    await update.message.reply_text("🔧 **پنل کنترل**\n", reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

async def panel_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if query.data == "panel_close":
        await query.edit_message_text("پنل بسته شد.")
        return

    if query.data == "panel_toggle":
        current = get_setting("enabled") or "1"
        new_val = "0" if current == "1" else "1"
        set_setting("enabled", new_val)
        status = "🟢 روشن" if new_val == "1" else "🔴 خاموش"
        await query.edit_message_text(f"وضعیت بات به **{status}** تغییر کرد.", parse_mode="Markdown")
        return

    if query.data == "panel_model":
        models = ["qwen/qwen3.8-27b", "openai/gpt-oss-120b", "openai/gpt-oss-20b"]
        keyboard = [[InlineKeyboardButton(m, callback_data=f"model_{m}")] for m in models]
        keyboard.append([InlineKeyboardButton("🔙 برگشت", callback_data="panel_back")])
        await query.edit_message_text("🤖 **انتخاب مدل:**", reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")
        return

    if query.data.startswith("model_"):
        new_model = query.data.replace("model_", "")
        set_setting("model", new_model)
        await query.edit_message_text(f"✅ مدل به **{new_model}** تغییر کرد.", parse_mode="Markdown")
        return

    if query.data == "panel_back":
        await cmd_panel(update, context)
        return

    if query.data == "panel_info":
        stats = get_stats()
        info = "📊 **آمار و لاگ‌ها:**\n\n"
        info += "**۵ چت پرپیام:**\n"
        for cid, cnt in stats[:5]:
            info += f"`{cid}`: {cnt}\n"
        info += "\n**آخرین لاگ‌ها:**\n"
        for lg in log_history:
            info += f"`{lg}`\n"
        await query.edit_message_text(info, parse_mode="Markdown")
        return

    if query.data == "panel_setprompt":
        await query.edit_message_text("✏️ برای تغییر پرامپت، دستور زیر رو بزن:\n`/setprompt`\n\n(بعد متن رو بفرست، سپس `/done` رو بزن)", parse_mode="Markdown")
        return

# ---- پرامپت چندخطی ----
PROMPT_STATE = 1

async def cmd_setprompt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID: return
    context.user_data["prompt_lines"] = []
    await update.message.reply_text("✏️ پرامپت جدیدت رو بنویس. هر چند خط که خواستی. وقتی تموم شد، `/done` رو بزن.")
    return PROMPT_STATE

async def receive_prompt_line(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID: return
    text = update.message.text
    if text.strip() == "/done":
        full_prompt = "\n".join(context.user_data.get("prompt_lines", []))
        if not full_prompt:
            await update.message.reply_text("پرامپت خالی بود. لغو شد.")
            return ConversationHandler.END
        set_setting("system_prompt", full_prompt)
        await update.message.reply_text("✅ پرامپت جدید ذخیره شد!")
        return ConversationHandler.END
    else:
        context.user_data.setdefault("prompt_lines", []).append(text)
        await update.message.reply_text(f"✔️ خط {len(context.user_data['prompt_lines'])} ثبت شد. خط بعدی رو بفرست یا `/done` بزن.")
        return PROMPT_STATE

async def cancel_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("لغو شد.")
    return ConversationHandler.END

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("سلام! من دستیار Qwen توام.\nبرای پنل کنترل، `/panel` رو بزن.")

def main():
    init_db()
    app = Application.builder().token(BOT_TOKEN).build()

    conv = ConversationHandler(
        entry_points=[CommandHandler("setprompt", cmd_setprompt)],
        states={
            PROMPT_STATE: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_prompt_line)],
        },
        fallbacks=[CommandHandler("cancel", cancel_prompt), CommandHandler("done", receive_prompt_line)],
    )

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("panel", cmd_panel))
    app.add_handler(conv)
    app.add_handler(CallbackQueryHandler(panel_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_ai))

    threading.Thread(target=run_web, daemon=True).start()
    log.info("Bot with jailbreak context starting...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
