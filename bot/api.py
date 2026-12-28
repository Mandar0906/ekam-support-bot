"""The two endpoints the scorer calls: POST /connect and POST /chat."""
import base64
import hashlib
import logging
import pathlib
import threading
import time

import psycopg
import psycopg_pool
from cryptography.fernet import Fernet, InvalidToken
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from . import config
from .agent import Session, respond
from .database import connect
from .explore import get_schema

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logging.getLogger("psycopg.pool").setLevel(logging.ERROR)   # its warnings name the customer's host
app = FastAPI(title="Any-database support bot")

# source_id is the connection string, encrypted. Nothing is written to disk, and an id from
# before a restart keeps working as long as SECRET_KEY stays the same.
_cipher = Fernet(base64.urlsafe_b64encode(hashlib.sha256(config.SECRET_KEY.encode()).digest()))

_sessions: dict[tuple[str, str], Session] = {}
_sessions_lock = threading.Lock()


class ConnectRequest(BaseModel):
    db_url: str


class ConnectResponse(BaseModel):
    source_id: str


class ChatRequest(BaseModel):
    source_id: str
    session_id: str
    message: str


class ChatResponse(BaseModel):
    answer: str
    handoff: bool


# These are plain `def`, so FastAPI runs each request in its own thread and they do not block each other.

@app.post("/connect")
def connect_database(request: ConnectRequest) -> ConnectResponse:
    try:
        get_schema(connect(request.db_url))
    except (ValueError, psycopg.Error, psycopg_pool.PoolTimeout) as error:
        raise HTTPException(400, f"Could not read that database ({type(error).__name__}).")
    return ConnectResponse(source_id=_cipher.encrypt(request.db_url.encode()).decode())


@app.post("/chat")
def chat(request: ChatRequest) -> ChatResponse:
    try:
        db_url = _cipher.decrypt(request.source_id.encode()).decode()
    except InvalidToken:
        raise HTTPException(404, "Unknown source_id. Call /connect first.")
    reply = respond(connect(db_url), get_session(db_url, request.session_id), request.message)
    return ChatResponse(answer=reply.answer, handoff=reply.handoff)


@app.get("/")
def demo_page():
    """A small chat page for trying the bot by hand."""
    return FileResponse(pathlib.Path(__file__).with_name("demo.html"))


@app.api_route("/health", methods=["GET", "HEAD"])   # uptime monitors often send HEAD
def health():
    return {"ok": True, "models": [model.name for model in config.MODELS], "key_set": bool(config.MODELS)}


def get_session(db_url: str, session_id: str) -> Session:
    with _sessions_lock:
        for key in [k for k, s in _sessions.items() if time.time() - s.last_used > config.SESSION_TTL]:
            del _sessions[key]
        return _sessions.setdefault((db_url, session_id), Session())
