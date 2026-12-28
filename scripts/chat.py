"""Chat with a running bot in the terminal.

    python scripts/chat.py http://localhost:8000 postgresql://user:pass@host/db
"""
import sys
import time

import httpx

base, db_url = sys.argv[1].rstrip("/"), sys.argv[2]
source_id = httpx.post(f"{base}/connect", json={"db_url": db_url}, timeout=60).raise_for_status().json()["source_id"]
session = f"terminal-{time.time():.0f}"
print("Connected. Type a message, /new for a new conversation, or Ctrl+C to stop.")
while True:
    message = input("\nCustomer: ").strip()
    if message == "/new":
        session = f"terminal-{time.time():.0f}"
    elif message:
        body = {"source_id": source_id, "session_id": session, "message": message}
        reply = httpx.post(f"{base}/chat", json=body, timeout=60).raise_for_status().json()
        print(f"Bot{' [HANDOFF]' if reply['handoff'] else ''}: {reply['answer']}")
