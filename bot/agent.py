"""Answers one customer message: look things up, draft, check, reply.

    customer message -> [ model step -> lookups ]* -> draft -> number check -> review -> reply
                                                          any failure or timeout -> human
"""
import datetime
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field

import psycopg
import psycopg_pool

from . import config, prompts
from .database import Database, UnsafeQuery
from .explore import Schema, get_schema
from .grounding import unsupported
from .llm import ModelError, ask, busy

log = logging.getLogger("bot")
FILLER = set("""a an and are at be by can do does for from have hai how i in is it ka ke ki kya ko me mein much my of on
or please show tell the there this to u want what when where which who will with you your""".split())

# A reply that admits this is a hand-off, even when the model filed it as an answer.
NOT_KNOWN = re.compile(r"\b(?:do not|don't|don’t) have (?:any |the |that |this )?(?:information|details)\b", re.I)


@dataclass
class Turn:
    message: str
    reply: str
    queries: list[str] = field(default_factory=list)
    results: str = ""


@dataclass
class Session:
    turns: list[Turn] = field(default_factory=list)
    last_used: float = field(default_factory=time.time)


@dataclass
class Reply:
    answer: str
    handoff: bool


def respond(db: Database, session: Session, message: str) -> Reply:
    """Answer the message and remember the exchange. Never raises."""
    turn = Turn(message, "")
    try:
        reply = work_out_reply(db, session, turn, deadline=time.monotonic() + config.TIME_LIMIT)
    except Exception as error:  # whatever went wrong, the customer gets a person rather than an error page
        # Only the kind of error is logged: details could contain data from the customer's database.
        log.warning("handing off after %s", error if isinstance(error, ModelError) else type(error).__name__)
        reply = handoff()
    turn.reply = reply.answer
    session.turns = (session.turns + [turn])[-config.HISTORY_TURNS:]
    session.last_used = time.time()
    return reply


def work_out_reply(db: Database, session: Session, turn: Turn, deadline: float) -> Reply:
    schema = get_schema(db)
    system = prompts.SYSTEM.format(schema=schema.text)
    messages = [{"role": "user", "content": opening(schema, session, turn.message)}]
    reviewed = False

    for steps_left in reversed(range(config.MAX_STEPS)):
        remaining = deadline - time.monotonic()
        if remaining < 2:
            break
        step = ask(system, messages, timeout=remaining)
        messages.append({"role": "assistant", "content": as_text(step)})

        if step["action"] == "lookup":
            feedback = look_up(db, schema, step, turn, deadline)
        elif step["action"] == "handoff" or NOT_KNOWN.search(step["reply"]):
            return handoff(step["reply"])
        else:
            figures = unsupported(step["reply"], evidence(schema, session, turn))
            if figures:
                feedback = prompts.NOT_GROUNDED.format(figures=", ".join(figures))
            elif config.REVIEW and not reviewed and turn.queries and not busy() \
                    and deadline - time.monotonic() > 10:
                reviewed = True
                feedback = prompts.REVIEW
            else:
                return Reply(plain_text(step["reply"]), False)
        if steps_left == 1 or deadline - time.monotonic() < 8:
            feedback += prompts.LAST_STEP
        messages.append({"role": "user", "content": feedback})

    log.warning("handing off: no checked answer in time")
    return handoff()


def opening(schema: Schema, session: Session, message: str) -> str:
    """The first thing the model reads: earlier turns, likely matches, and the new message."""
    history = ""
    if session.turns:
        lines = []
        for past in session.turns:
            lines += [f"Customer: {past.message}", f"You: {past.reply}"]
            lines += [f"(found with: {query})" for query in past.queries[-2:]]
        history = "Conversation so far:\n" + "\n".join(lines) + "\n\n"
    matches = "; ".join(similar_values(schema, message)) or "none"
    today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=5, minutes=30)))
    return prompts.CUSTOMER_TURN.format(history=history, matches=matches, message=message,
                                        today=today.strftime("%A, %Y-%m-%d, %H:%M IST"))


def similar_values(schema: Schema, message: str) -> list[str]:
    """Compare single words and neighbouring pairs in the message with values in the database."""
    tokens = re.findall(r"[\w'+.-]+", message.lower())[:40]
    phrases = [" ".join(pair) for pair in zip(tokens, tokens[1:]) if not FILLER & set(pair)]
    phrases += [t for t in tokens if t not in FILLER and len(t) > 2]
    found = dict.fromkeys(hit for phrase in phrases for hit in schema.find_similar(phrase, limit=4))
    return list(found)[:25]


def look_up(db: Database, schema: Schema, step: dict, turn: Turn, deadline: float) -> str:
    """Run the requested searches and queries, and write up the results for the model."""
    parts = []
    for phrase in step["search_phrases"][:6]:
        parts.append(f"Stored values like '{phrase}': " + ("; ".join(schema.find_similar(phrase)) or "none"))
    queries = step["queries"][:6]
    # Side by side, and never past the deadline: a query that is still running then is left behind.
    pool = ThreadPoolExecutor(max(1, len(queries)))
    running = [pool.submit(db.run_model_query, query) for query in queries]
    pool.shutdown(wait=False)
    wait(running, timeout=max(0, deadline - time.monotonic() - 3))
    for query, future in zip(queries, running):
        try:
            found = future.result(timeout=0)
            result = found.as_text() if found.rows else prompts.NO_ROWS
            turn.queries.append(query)
            turn.results += found.as_text() + "\n"
        except UnsafeQuery as error:
            result = f"REFUSED: {error}"
        except (TimeoutError, psycopg_pool.PoolTimeout):
            result = "ERROR: the query took too long. Try a simpler one."
        except psycopg.Error as error:
            result = f"ERROR: {error.diag.message_primary or type(error).__name__}. {error.diag.message_hint or ''}"
        parts.append(f"{query}\n{result}")
    return "\n\n".join(parts) or "Nothing was looked up. Give a query, a search phrase, an answer or a handoff."


def evidence(schema: Schema, session: Session, turn: Turn) -> str:
    """Everything a figure in the reply may legitimately come from."""
    past = [text for t in session.turns for text in (t.message, t.results)]
    return "\n".join([schema.full_rows, turn.results, turn.message, *past])


def handoff(reply: str = "") -> Reply:
    """A model-written hand-off line is used only if it states no figures."""
    reply = plain_text(reply)
    return Reply(reply if reply and not re.search(r"\d", reply) else prompts.HANDOFF_REPLY, True)


def plain_text(reply: str) -> str:
    """The API promises plain text of at most 1,000 characters."""
    reply = re.sub(r"\*\*|__|`|^#+ |^\s*[*•-] ", "", reply, flags=re.M).strip()
    if len(reply) <= config.MAX_ANSWER_CHARS:
        return reply
    cut = reply[:config.MAX_ANSWER_CHARS]
    end = max(cut.rfind(". "), cut.rfind("\n"))
    return cut[:end + 1].strip() if end > 200 else cut


def as_text(step: dict) -> str:
    if step["action"] == "lookup":
        return "lookup\n" + "\n".join(step["search_phrases"] + step["queries"])
    return f"{step['action']}\n{step['reply']}"
