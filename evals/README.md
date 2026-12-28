# Testing on businesses the bot was not built for

`businesses/` holds four small made-up databases with test conversations. Each is awkward in its own way:

- `clinic`: declared keys, plus links under unusual names (`seen_by`, `held_at`) and array columns
- `tours`: a careless spreadsheet import with no keys, names with spaces, and prices and dates stored as text
- `courses`: its own schema with cryptic short names (`crs`, `ttl`, `disc_pct`)
- `salon`: amounts in paise, status codes explained in another table, withdrawn services, JSON and a view

```
createdb clinic && psql clinic -f evals/businesses/clinic.sql
uvicorn bot.api:app &
python evals/run.py http://localhost:8000 postgresql://localhost/clinic evals/businesses/clinic.json
```

The practice data works the same way after `python scripts/load_excel.py`.
