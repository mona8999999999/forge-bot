import sqlite3
conn = sqlite3.connect("bot.db")
conn.execute("DROP TABLE IF EXISTS memory")
conn.commit()
conn.close()
print("memory table dropped")
