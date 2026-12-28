"""Answers one customer message: look things up, draft, check, reply.

    customer message -> [ model step -> lookups ]* -> draft -> check in code -> review by the model, if there is room or doubt -> reply
                                         no draft that passed the code check in time -> human
"""
import datetime
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

import psycopg
import psycopg_pool
from rapidfuzz import fuzz

from . import config, prompts
from .database import Database, Result, UnsafeQuery
from .explore import Schema, get_schema, words
from .grounding import INDIAN_SCRIPT, Evidence, figures_in, meanings_in, problems, same_word, words_in
from .llm import ModelError, ask, can_afford_extra

log = logging.getLogger("bot")
# Everyday English and Hinglish words that are never worth comparing with stored names.
FILLER = set("""a an and any are at be by can cost do does for from get give have hi how i in is it me much my need of ok on or
please price show some tell than thanks that the there this to u ur want what when where which who will with you your
aap aapka aapke aur bhai bhi chahiye de do hai hain haan hoga hota ho ja jaldi ji ka kab kahan kaise kal karo karna ke ki kitna
kitne kitni kis kaun konsa kya ko koi le liye mein mera mere mujhe nahi nahin par pe raha rahe se tak wala wale wali woh yeh""".split())

# "Cheapest" and the like must be decided by the database, not by the model reading down a list.
SUPERLATIVE = re.compile(r"\b(?:cheapest|lowest|highest|longest|shortest|earliest|soonest|oldest|newest|biggest|largest|smallest"
                         r"|(?:most|least) (?:expensive|costly|experienced|popular|affordable)|sasta|sasti|saste"
                         r"|sabse (?:kam|zyada|jyada|mehnga|mehngi|bada|badi|chota|choti|lamba|lambi|jaldi|accha|acchi))\b", re.I)
RANKED = re.compile(r"\border by\b|\bmin\s*\(|\bmax\s*\(|\brank\s*\(", re.I)

# A reply that admits this is a hand-off, even when the model filed it as an answer.
NOT_KNOWN = re.compile(r"\b(?:do not|don't|don’t) have (?:any |the |that |this )?(?:information|details)\b", re.I)


@dataclass
class Turn:
    message: str
    reply: str = ""
    question: str = ""            # the message as the model understood it, complete with details from earlier turns
    queries: list[str] = field(default_factory=list)
    results: list[Result] = field(default_factory=list)
    guesses: dict[str, str] = field(default_factory=dict)   # {word as typed: stored value it resembles}
    told_to_rank: bool = False    # the rule about "cheapest" is mentioned once: "you are the cheapest!" needs no query
    needs_review: bool = False    # a query found nothing or failed, or a draft was wrong, so do not skip the review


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
    turn = Turn(message)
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
    messages = [{"role": "user", "content": opening(schema, session, turn)}]
    ready = handoff()   # what to send if we have to stop now: a person, or the latest draft that passed the check in code
    reviewed = False    # whether the model has re-checked the current draft

    for steps_left in reversed(range(config.MAX_STEPS)):
        remaining = deadline - time.monotonic()
        if remaining < 2:
            break
        try:
            step = ask(system, messages, timeout=remaining)
        except ModelError as error:
            log.warning("stopping early: %s", error)
            break
        draft, ready = ready, handoff()   # the model has moved on, so an earlier draft no longer stands
        messages.append({"role": "assistant", "content": as_text(step)})
        turn.question = step["question"] or turn.question

        if step["action"] == "lookup":
            feedback, reviewed = look_up(db, schema, step, turn, deadline), False
        elif step["action"] == "handoff" and reviewed and states_a_figure(step["reply"], turn.message) \
                and not faults(step["reply"], schema, session, turn):
            return draft   # the review repeated the facts and only filed them as a hand-off, so the answer stands
        elif step["action"] == "handoff" or admits_ignorance(step["reply"], turn.message):
            return handoff(step["reply"])
        elif wrong := faults(step["reply"], schema, session, turn):
            feedback, reviewed = prompts.NOT_SUPPORTED.format(problems="\n".join(f"- {fault}" for fault in wrong)), False
            turn.needs_review = True
        else:
            ready = Reply(plain_text(step["reply"]), False)
            doubtful = turn.needs_review or turn.guesses or skips_a_figure(step["reply"], turn) \
                or INDIAN_SCRIPT.search(step["reply"])
            if reviewed or not (doubtful or can_afford_extra()):
                break
            feedback, reviewed = prompts.REVIEW, True

        if steps_left <= 2 or deadline - time.monotonic() < 9:
            feedback += prompts.LAST_STEP   # leaves room for a draft and its review
        messages.append({"role": "user", "content": feedback})
    return ready


def admits_ignorance(reply: str, message: str) -> bool:
    """True for "I don't have details on that", unless an answer with a figure of its own comes first."""
    admission = NOT_KNOWN.search(reply)
    return bool(admission) and not states_a_figure(reply[:admission.start()], message)


def states_a_figure(reply: str, message: str) -> bool:
    """True when the reply contains a figure that the customer did not give."""
    return bool(set(re.findall(r"\d+", reply)) - set(re.findall(r"\d+", message)))


def skips_a_figure(reply: str, turn: Turn) -> bool:
    """True when the customer gave a figure that neither the results nor the reply mention: "Model X 2.0" is not Model X."""
    seen = " ".join([reply, *(result.as_text() for result in turn.results)])
    known = meanings_in(seen)
    return any(not figure.meanings & known for figure in figures_in(turn.message))


def faults(reply: str, schema: Schema, session: Session, turn: Turn) -> list[str]:
    """Everything that plain code can find wrong with a draft."""
    past = session.turns
    customer_text = " ".join([turn.message, *(t.message for t in past)])
    names = words_in(" ".join([*turn.guesses.values(), *(value for t in past for value in t.guesses.values())]))
    background = [*schema.full_tables, *(table for t in past for table in t.results)]
    found = problems(reply, Evidence(turn.results, background, customer_text, schema.words | names))

    asked_with_sql = " ".join(turn.queries).lower()
    for typed, value in turn.guesses.items():
        meant = closest_word(typed, value)
        if meant in words_in(asked_with_sql) and not any(same_word(meant, word) for word in words_in(reply)):
            found.append(f"the customer wrote '{typed}' and you took it to mean '{value}'. Name '{value}' in the reply, so they can tell")
    if SUPERLATIVE.search(turn.message) and not RANKED.search(asked_with_sql) and not turn.told_to_rank:
        turn.told_to_rank = True
        found.append("cheapest, longest and so on must come from a query with ORDER BY, MIN or MAX")
    return found


def opening(schema: Schema, session: Session, turn: Turn) -> str:
    """The first thing the model reads: earlier turns, likely matches, and the new message."""
    history = ""
    if session.turns:
        lines = []
        for past in session.turns:
            lines += [f"Customer: {past.message}"] + ([f"(meaning: {past.question})"] if past.question else []) + [f"You: {past.reply}"]
            lines += [f"(found with: {query})" for query in past.queries[-2:]]
        history = "Conversation so far:\n" + "\n".join(lines) + "\n\n"
    matches = "\n".join(similar_values(schema, turn)) or "none"
    today = datetime.datetime.now(ZoneInfo(config.TIMEZONE))
    return prompts.CUSTOMER_TURN.format(history=history, matches=matches, message=turn.message,
                                        today=today.strftime("%A, %Y-%m-%d, %H:%M"))


def similar_values(schema: Schema, turn: Turn) -> list[str]:
    """Compare the customer's words, and neighbouring pairs of them, with values in the database.

    Each line says whether the words fit exactly or only roughly. Rough fits are kept in `turn.guesses`.
    """
    tokens = re.findall(r"[\w'+.-]+", turn.message.lower())[:40]
    phrases = [" ".join(pair) for pair in zip(tokens, tokens[1:]) if not FILLER & set(pair)]
    phrases += [t for t in tokens if t not in FILLER and len(t) > 2]
    lines, seen = [], set()
    for phrase in phrases:
        matches = schema.matches(phrase, limit=4)
        exact = any(set(words(phrase)) <= set(words(value)) for value, _, _ in matches)
        hits = [hit for hit in matches if hit[:2] not in seen]
        seen |= {hit[:2] for hit in hits}
        if not hits:
            continue
        value = hits[0][0]
        looks_misspelt = phrase.isalpha() and len(phrase) >= 5 and fuzz.ratio(phrase, closest_word(phrase, value)) >= 72
        if looks_misspelt and not exact and phrase not in schema.words and len(value) <= 40:
            turn.guesses[phrase] = value
        fits = "; ".join(f"{column} = '{value}'" for value, column, _ in hits)
        lines.append(f"'{phrase}' {'matches' if exact else 'is only similar to'}: {fits}")
    return lines[:15]


def closest_word(typed: str, value: str) -> str:
    return max(words_in(value) or {""}, key=lambda word: fuzz.ratio(typed, word))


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
        clean = False
        try:
            found = future.result(timeout=0)
            result = found.as_text() if found.rows else prompts.NO_ROWS
            turn.queries.append(query)
            turn.results.append(found)
            clean = bool(found.rows) and not found.truncated
        except UnsafeQuery as error:
            result = f"REFUSED: {error}"
        except (TimeoutError, psycopg_pool.PoolTimeout):
            result = "ERROR: the query took too long. Try a simpler one."
        except psycopg.Error as error:
            result = f"ERROR: {error.diag.message_primary or type(error).__name__}. {error.diag.message_hint or ''}"
        turn.needs_review |= not clean
        parts.append(f"{query}\n{result}")
    return "\n\n".join(parts) or "Nothing was looked up. Give a query, a search phrase, an answer or a handoff."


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
        return f"({step['question']})\nlookup\n" + "\n".join(step["search_phrases"] + step["queries"])
    return f"{step['action']}\n{step['reply']}"
