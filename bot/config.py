"""All settings, read once from environment variables (see .env.example)."""
import os
from dataclasses import dataclass, field

# --- Models ----------------------------------------------------------------


@dataclass(frozen=True)
class Provider:
    key_name: str                 # the environment variable that holds its key
    url: str | None = None        # for those that copy OpenAI's API
    models: dict[str, int] = field(default_factory=dict)   # {name: requests per minute}, just under the free limit


@dataclass(frozen=True)
class Model:
    provider: str
    name: str
    per_minute: int


# Everything here that has a key takes part, from top to bottom. The later ones step in when the earlier are slow or used up.
PROVIDERS = {
    "gemini": Provider("GEMINI_API_KEY", "https://generativelanguage.googleapis.com/v1beta/openai/",
                       {"gemini-3.5-flash-lite": 14, "gemini-3.1-flash-lite": 14, "gemini-3-flash-preview": 4}),
    "openai": Provider("OPENAI_API_KEY"),
    "anthropic": Provider("ANTHROPIC_API_KEY", models={"claude-opus-5-6": 50}),
    "cohere": Provider("COHERE_API_KEY", "https://api.cohere.ai/compatibility/v1", {"command-a-plus-05-2026": 18}),
}


def choose_models(settings) -> list[Model]:
    """LLM_PROVIDER limits the choice to one provider. LLM_MODELS replaces the models of the first one."""
    if settings.get("LLM_PROVIDER"):
        chosen = [settings["LLM_PROVIDER"]]
    else:
        chosen = [name for name, provider in PROVIDERS.items() if settings.get(provider.key_name)]
    models = []
    for name in chosen:
        limits = PROVIDERS[name].models
        if name == chosen[0] and settings.get("LLM_MODELS"):
            wanted = [model.strip() for model in settings["LLM_MODELS"].split(",") if model.strip()]
            limits = {model: limits.get(model, int(settings.get("REQUESTS_PER_MINUTE") or 10)) for model in wanted}
        models += [Model(name, model, limit) for model, limit in limits.items()]
    return models


MODELS = choose_models(os.environ)
LLM_EFFORT = os.getenv("LLM_EFFORT", "medium")  # low | medium | high
HEDGE_AFTER = float(os.getenv("HEDGE_AFTER_SECONDS", "8"))  # how long a model may stay silent before another is asked too
RETRY_PAUSE = 2                                            # seconds before a model that failed is asked again
COOL_OFF = 20                                              # seconds a failing model goes to the back of the queue
DAY_LIMIT_COOL_OFF = 600                                   # the same, once its free requests for the day are used up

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
