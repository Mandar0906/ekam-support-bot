# Any-database support bot

A chat API that answers customer questions from a PostgreSQL database it has never seen, and hands off to a human when the answer is not there. Built by [Mandar0906](https://github.com/Mandar0906) for the Ekam AI Build Sprint.

## How it works

1. **Explore** (`bot/explore.py`). `/connect` reads the catalogue, profiles every column, and finds relationships. Undeclared links need a matching name or code, and matching values. Small tables, such as policies, are read whole.
2. **Match** (`bot/explore.py`). Misspelt words are compared with real stored values, so "warrenty on matress" finds `Mattress`.
3. **Look up** (`bot/agent.py`). The model writes SQL, sees the results or the error, and tries again if needed. It does all arithmetic in SQL.
4. **Check** (`bot/grounding.py`). Plain code confirms that every number and date in the draft exists in the evidence. The model then reviews its own draft, unless the service is under pressure.
5. **Reply or hand off**. Errors, timeouts and unsupported figures go to a human, never to a guess.

Several models back each other up (`bot/llm.py`): when one is slow, busy or over its limit, the next is asked, all inside one 26 second limit.

SQL must parse as one SELECT and runs in a read-only session with a timeout (`bot/database.py`). Conversations and schemas stay in memory. Nothing from a connected database is logged or saved.

## Run it

```
pip install -r requirements-dev.txt
cp .env.example .env          # add a Gemini, OpenAI or Anthropic key
uvicorn bot.api:app --env-file .env
```

`POST /connect {"db_url"}` returns `{"source_id"}`. `POST /chat {"source_id", "session_id", "message"}` returns `{"answer", "handoff"}`. The base URL opens a chat page for trying it by hand.

## Test it

`pytest` checks the code. `evals/run.py` scores the bot on three invented businesses and the practice data; see [evals](evals/README.md).
