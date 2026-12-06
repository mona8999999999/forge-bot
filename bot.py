# language: Python 3.10+
# file: bot.py
# deps: python-telegram-bot[job-queue], flask, gunicorn

import os
import sqlite3
import logging
import threading
from datetime import timedelta

from flask import Flask
from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    filters,
    ContextTypes,
)

BOT_TOKEN = os.environ.get("BOT_TOKEN", "PUT_YOUR_TOKEN_HERE")
DB_PATH = "bot.db"

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
log = logging.getLogger("forge-bot")

# ---------- web (keep-alive) ----------
web_app = Flask(__name__)

@web_app.route("/")
def home():
    return "Forge bot is alive.", 200

def run_web():
    web_app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))

# ---------- db ----------

def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with db() as conn:
        conn.executescript(
            """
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
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT
            );
            """
        )

def get_setting(key, default=None):
    with db() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default

def set_setting(key, value):
    with db() as conn:
        conn.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )

# ---------- job ----------

async def job_forward(context: ContextTypes.DEFAULT_TYPE):
    data = context.job.data
    group_id = get_setting("group_id")
    if not group_id:
        log.warning("group_id not set, skip id=%s", data["id"])
        return
    try:
        await context.bot.forward_message(
            chat_id=int(group_id),
            from_chat_id=data["user_id"],
            message_id=data["message_id"],
        )
        log.info("forwarded id=%s to %s", data["id"], group_id)
    except Exception as e:
        log.warning("forward failed id=%s: %s", data["id"], e)

def schedule_job(app: Application, row):
    name = f"fwd_{row['id']}"
    for j in app.job_queue.get_jobs_by_name(name):
        j.schedule_removal()
    if not row["active"]:
        return
    app.job_queue.run_repeating(
        job_forward,
        interval=timedelta(minutes=row["interval_min"]),
        first=timedelta(minutes=row["interval_min"]),
        name=name,
        data={
            "id": row["id"],
            "user_id": row["user_id"],
            "message_id": row["message_id"],
        },
    )

def reload_jobs(app: Application):
    with db() as conn:
        rows = conn.execute("SELECT * FROM scheduled WHERE active=1").fetchall()
    for row in rows:
        schedule_job(app, row)
    log.info("reloaded %d scheduled job(s)", len(rows))

# ---------- handlers ----------

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (
        "سلام he. آماده‌ام.\n\n"
        "۱) تو گروه هدف بزن:\n"
        "`/setgroup`\n\n"
        "۲) یه پیام رو برام فوروارد کن — فاصله زمانی (دقیقه) رو می‌پرسم.\n\n"
        "دستورها:\n"
        "/list — لیست پیام‌های زمان‌بندی‌شده\n"
        "/remove <id> — حذف یکی\n"
        "/addkw <کلمه> — اضافه کردن کلمه برای پاک‌سازی خودکار\n"
        "/delkw <کلمه> — حذف کلمه\n"
        "/keywords — لیست کلمات\n"
        "/setgroup — تعیین گروه هدف"
    )
    await update.message.reply_text(text, parse_mode="Markdown")

async def cmd_setgroup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    if context.args:
        try:
            gid = int(context.args[0])
        except ValueError:
            await update.message.reply_text("chat_id باید عدد باشه.")
            return
    elif chat.type in ("group", "supergroup"):
        gid = chat.id
    else:
        await update.message.reply_text(
            "تو گروه بزن /setgroup یا با عدد: /setgroup -1001234567890"
        )
        return
    set_setting("group_id", gid)
    await update.message.reply_text(f"گروه هدف ست شد: {gid}")

async def on_forward(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or not msg.forward_origin:
        return
    context.user_data["pending_msg_id"] = msg.message_id
    context.user_data["pending_user_id"] = msg.from_user.id
    await msg.reply_text("هر چند دقیقه یه بار فوروارد بشه؟ (عدد بفرست)")

async def on_interval(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or not msg.text:
        return
    if "pending_msg_id" not in context.user_data:
        return
    text = msg.text.strip()
    if not text.isdigit():
        await msg.reply_text("فقط عدد بفرست (دقیقه).")
        return
    interval = int(text)
    if interval < 1:
        await msg.reply_text("حداقل ۱ دقیقه.")
        return

    with db() as conn:
        cur = conn.execute(
            "INSERT INTO scheduled(user_id,message_id,interval_min) VALUES(?,?,?)",
            (context.user_data["pending_user_id"],
             context.user_data["pending_msg_id"],
             interval),
        )
        row_id = cur.lastrowid
        row = conn.execute("SELECT * FROM scheduled WHERE id=?", (row_id,)).fetchone()

    schedule_job(context.application, row)
    context.user_data.pop("pending_msg_id", None)
    context.user_data.pop("pending_user_id", None)

    await msg.reply_text(f"ثبت شد. id={row_id} — هر {interval} دقیقه.")

async def on_group_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or not msg.text:
        return
    gid = get_setting("group_id")
    if not gid or int(gid) != msg.chat_id:
        return

    with db() as conn:
        words = [r["word"] for r in conn.execute("SELECT word FROM keywords").fetchall()]
    if not words:
        return

    low = msg.text.lower()
    if any(w.lower() in low for w in words):
        try:
            await msg.delete()
            log.info("deleted msg %s in %s", msg.message_id, msg.chat_id)
        except Exception as e:
            log.warning("delete failed: %s", e)

async def cmd_list(update: Update, context: ContextTypes.DEFAULT_TYPE):
    with db() as conn:
        rows = conn.execute("SELECT * FROM scheduled ORDER BY id").fetchall()
    if not rows:
        await update.message.reply_text("لیست خالیه.")
        return
    lines = []
    for r in rows:
        state = "فعال" if r["active"] else "غیرفعال"
        lines.append(
            f"id={r['id']} | هر {r['interval_min']} دقیقه | {state} | msg={r['message_id']}"
        )
    await update.message.reply_text("\n".join(lines))

async def cmd_remove(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("مثال: /remove 3")
        return
    try:
        rid = int(context.args[0])
    except ValueError:
        await update.message.reply_text("id باید عدد باشه.")
        return

    name = f"fwd_{rid}"
    for j in context.application.job_queue.get_jobs_by_name(name):
        j.schedule_removal()

    with db() as conn:
        conn.execute("DELETE FROM scheduled WHERE id=?", (rid,))
    await update.message.reply_text(f"حذف شد: id={rid}")

async def cmd_addkw(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("مثال: /addkw تبلیغ")
        return
    word = " ".join(context.args).strip()
    with db() as conn:
        try:
            conn.execute("INSERT INTO keywords(word) VALUES(?)", (word,))
        except sqlite3.IntegrityError:
            await update.message.reply_text("این کلمه از قبل هست.")
            return
    await update.message.reply_text(f"اضافه شد: {word}")

async def cmd_delkw(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("مثال: /delkw تبلیغ")
        return
    word = " ".join(context.args).strip()
    with db() as conn:
        conn.execute("DELETE FROM keywords WHERE word=?", (word,))
    await update.message.reply_text(f"حذف شد: {word}")

async def cmd_keywords(update: Update, context: ContextTypes.DEFAULT_TYPE):
    with db() as conn:
        rows = conn.execute("SELECT word FROM keywords ORDER BY word").fetchall()
    if not rows:
        await update.message.reply_text("کلمه‌ای ثبت نشده.")
        return
    await update.message.reply_text("\n".join(r["word"] for r in rows))

# ---------- main ----------

def main():
    init_db()
    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("setgroup", cmd_setgroup))
    app.add_handler(CommandHandler("list", cmd_list))
    app.add_handler(CommandHandler("remove", cmd_remove))
    app.add_handler(CommandHandler("addkw", cmd_addkw))
    app.add_handler(CommandHandler("delkw", cmd_delkw))
    app.add_handler(CommandHandler("keywords", cmd_keywords))

    app.add_handler(
        MessageHandler(filters.FORWARDED & filters.ChatType.PRIVATE, on_forward)
    )
    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE,
            on_interval,
        )
    )
    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND & filters.ChatType.GROUPS,
            on_group_message,
        )
    )

    reload_jobs(app)

    # وب‌سرور تو یه ترد جدا اجرا می‌شه تا Koyeb فکر نکنه سرویس مرده
    threading.Thread(target=run_web, daemon=True).start()
    log.info("bot starting...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
