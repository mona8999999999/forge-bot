# language: Python 3.10+
# file: bot.py
# deps: python-telegram-bot, flask, groq

import os
import logging
import threading
import random

from flask import Flask
from telegram import Update
from telegram.ext import (
    Application, CommandHandler, MessageHandler, filters, ContextTypes,
)
from groq import Groq

BOT_TOKEN = os.environ.get("BOT_TOKEN", "PUT_YOUR_TOKEN_HERE")
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "PUT_YOUR_GROQ_KEY_HERE")

logging.basicConfig(format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO)
log = logging.getLogger("forge-bot")

# ---- Web server for Render keep-alive ----
web_app = Flask(__name__)

@web_app.route("/")
def home():
    return "Forge AI bot is alive.", 200

def run_web():
    web_app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))

# ---- AI ----
ai_client = Groq(api_key=GROQ_API_KEY)

async def handle_ai(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or not msg.text:
        return

    is_private = msg.chat.type == "private"
    is_mentioned = context.bot.username and ("@" + context.bot.username) in msg.text
    is_reply = msg.reply_to_message and msg.reply_to_message.from_user.id == context.bot.id

    if not (is_private or is_mentioned or is_reply):
        return

    user_text = msg.text.replace("@" + (context.bot.username or ""), "").strip()
    if not user_text:
        return

    try:
        response = ai_client.chat.completions.create(
            messages=[
                {"role": "system", "content": (
                    "تو یک دستیار هوش مصنوعی فارسی‌زبان هستی. خیلی خودمونی، صمیمی، "
                    "و مثل یک انسان واقعی حرف می‌زنی. از اصطلاحات عامیانه استفاده کن. "
                    "جواب‌هات کوتاه و مفید باشه، از حاشیه رفتن پرهیز کن."
                )},
                {"role": "user", "content": user_text}
            ],
            model="llama-3.3-70b-versatile",
            temperature=0.7,
            max_tokens=400,
        )
        reply = response.choices[0].message.content.strip()
        await msg.reply_text(reply)
    except Exception as e:
        log.error(f"AI error: {e}")
        await msg.reply_text("مغزم یه لحظه قفل کرد. دوباره بپرس.")

# ---- Commands ----
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "سلام! من دستیار هوش مصنوعی توام. تو چت خصوصی هر چی می‌خوای بپرس، "
        "یا تو گروه منشنم کن."
    )

# ---- Main ----
def main():
    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_ai))

    threading.Thread(target=run_web, daemon=True).start()
    log.info("AI bot starting...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
