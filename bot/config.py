"""All settings, read once from environment variables (see .env.example)."""
import os

# --- Model -----------------------------------------------------------------
# The provider is picked from whichever key is present, unless LLM_PROVIDER says otherwise.
KEY_NAMES = {"gemini": "GEMINI_API_KEY", "openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}
DEFAULT_MODELS = {"gemini": "gemini-3.8-flash", "openai": "", "anthropic": "claude-opus-5-6"}

LLM_PROVIDER = os.getenv("LLM_PROVIDER") or next(
    (name for name, key in KEY_NAMES.items() if os.getenv(key)), "gemini")
LLM_API_KEY = os.getenv(KEY_NAMES[LLM_PROVIDER], "")
LLM_MODEL = os.getenv("LLM_MODEL") or DEFAULT_MODELS[LLM_PROVIDER]
# Asked when the main model errors or is slow. Best a model that is quick and rarely busy.
LLM_BACKUP_MODEL = os.getenv("LLM_BACKUP_MODEL") or ("gemini-3.5-flash-lite" if LLM_PROVIDER == "gemini" else "")
LLM_EFFORT = os.getenv("LLM_EFFORT", "medium")  # low | medium | high
HEDGE_AFTER = float(os.getenv("HEDGE_AFTER_SECONDS", "7"))  # how long the main model may stay silent
RETRY_PAUSE = 2                                            # seconds to wait when every model has failed
COOL_OFF = 60                                              # seconds a failing model is not asked first

# --- Answering -------------------------------------------------------------
MAX_STEPS = int(os.getenv("MAX_STEPS", "7"))              # model turns per customer message
TIME_LIMIT = float(os.getenv("TIME_LIMIT_SECONDS", "26"))  # replies are due within 30 seconds
REVIEW = os.getenv("REVIEW", "1") == "1"                  # the model re-checks its draft before it is sent
HISTORY_TURNS = 6                                          # earlier turns shown to the model

# --- Database --------------------------------------------------------------
MAX_ROWS = 50                 # rows of a query result shown to the model
STATEMENT_TIMEOUT_MS = 8000
DB_CONNECTIONS = 5            # per customer database
SCHEMA_TTL = 15 * 60          # seconds before a database is explored again
PROFILE_ROWS = 20_000         # rows per table read when profiling columns

# --- API -------------------------------------------------------------------
MAX_ANSWER_CHARS = 1000
SESSION_TTL = 3 * 60 * 60     # conversations live in memory only, and are forgotten after this
# Encrypts the connection string inside source_id. Set it, so ids stay valid across restarts.
SECRET_KEY = os.getenv("SECRET_KEY", "") or os.urandom(32).hex()
