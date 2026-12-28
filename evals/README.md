# Testing on businesses the bot was not built for

`businesses/` holds four small made-up databases with test conversations. Each is awkward in its own way:

- `clinic`: declared keys, plus links under unusual names (`seen_by`, `held_at`) and array columns
- `tours`: a careless spreadsheet import with no keys, names with spaces, and prices and dates stored as text
- `courses`: its own schema with cryptic short names (`crs`, `ttl`, `disc_pct`)
- `salon`: amounts in paise, status codes explained in another table, withdrawn services, JSON and a view

Each also has odd table names, and some have a broken view or an empty table. About a third of the questions need a hand-off.

```
createdb clinic && psql clinic -f evals/businesses/clinic.sql
uvicorn bot.api:app &
python evals/run.py http://localhost:8000 postgresql://localhost/clinic evals/businesses/clinic.json
```

`pytest` needs all four loaded, plus an empty database called `blank`. It never calls a real model.

The practice data works the same way after `python scripts/load_excel.py`.
