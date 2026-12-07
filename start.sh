#!/bin/bash
python bot.py &
gunicorn --bind 0.0.0.0:$PORT bot:web_app
