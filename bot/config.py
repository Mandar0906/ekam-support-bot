"""All settings, read once from environment variables (see .env.example)."""
import os

# --- Model -----------------------------------------------------------------
# The provider is picked from whichever key is present, unless LLM_PROVIDER says otherwise.
KEY_NAMES = {"gemini": "GEMINI_API_KEY", "openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY",
             "cohere": "COHERE_API_KEY"}
BASE_URLS = {"gemini": "https://generativelanguage.googleapis.com/v1beta/openai/",
             "cohere": "https://api.cohere.ai/compatibility/v1"}
COHERE_MODEL = "command-a-plus-05-2026"
DEFAULT_MODELS = {   # in the order they are tried; the later ones step in when the first is slow, busy or over its limit
    "gemini": "gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-3-flash-preview",
    "openai": "", "anthropic": "claude-opus-5-6", "cohere": COHERE_MODEL}

LLM_PROVIDER = os.getenv("LLM_PROVIDER") or next(
    (name for name, key in KEY_NAMES.items() if os.getenv(key)), "gemini")
LLM_API_KEY = os.getenv(KEY_NAMES[LLM_PROVIDER], "")
MODELS = [m.strip() for m in (os.getenv("LLM_MODELS") or DEFAULT_MODELS[LLM_PROVIDER]).split(",") if m.strip()]
if LLM_PROVIDER != "cohere" and os.getenv("COHERE_API_KEY") and not os.getenv("LLM_MODELS"):
    MODELS.append(f"cohere:{COHERE_MODEL}")   # another provider, asked last, for when the first one's free requests run out

# Free requests per minute, set just below the provider's limit so that none is sent only to be refused.
DEFAULT_PER_MINUTE = int(os.getenv("REQUESTS_PER_MINUTE", "10"))
REQUESTS_PER_MINUTE = {f"cohere:{COHERE_MODEL}": 18}
if not os.getenv("REQUESTS_PER_MINUTE"):
    REQUESTS_PER_MINUTE |= {"gemini-3.5-flash-lite": 14, "gemini-3.1-flash-lite": 14}
LLM_EFFORT = os.getenv("LLM_EFFORT", "medium")  # low | medium | high
HEDGE_AFTER = float(os.getenv("HEDGE_AFTER_SECONDS", "8"))  # how long a model may stay silent
RETRY_PAUSE = 2                                            # seconds to wait when no model can be asked
COOL_OFF = 20                                              # seconds a failing model is not asked first
DAY_LIMIT_COOL_OFF = 600                                   # the same, once its free requests for the day are used up


def split_model(model: str) -> tuple[str, str]:
    """'cohere:name' names its own provider. A plain name belongs to LLM_PROVIDER."""
    provider, separator, name = model.partition(":")
    return (provider, name) if separator and provider in KEY_NAMES else (LLM_PROVIDER, model)


# --- Answering -------------------------------------------------------------
MAX_STEPS = int(os.getenv("MAX_STEPS", "8"))              # model turns per customer message
TIME_LIMIT = float(os.getenv("TIME_LIMIT_SECONDS", "26"))  # replies are due within 30 seconds
HISTORY_TURNS = 6                                          # earlier turns shown to the model

# --- Database --------------------------------------------------------------
MAX_ROWS = 50                 # a query result is cut off here, inside the database
MAX_CELL_CHARS = 1500         # and so is each cell
MAX_RESULT_CHARS = 15_000     # and what is left of the whole result
TIMEZONE = "Asia/Kolkata"
STATEMENT_TIMEOUT_MS = 8000
DB_CONNECTIONS = 5            # per customer database
SCHEMA_TTL = 15 * 60          # seconds before a database is explored again
EXPLORE_SECONDS = 40          # /connect must return within 60
PROFILE_ROWS = 20_000         # rows per table read when profiling columns

# --- API -------------------------------------------------------------------
MAX_ANSWER_CHARS = 1000
SESSION_TTL = 3 * 60 * 60     # conversations live in memory only, and are forgotten after this
# Encrypts the connection string inside source_id. Set it, so ids stay valid across restarts.
SECRET_KEY = os.getenv("SECRET_KEY", "") or os.urandom(32).hex()
