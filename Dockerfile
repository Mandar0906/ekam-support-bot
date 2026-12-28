FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot bot
# One process, because conversations are kept in its memory. Requests run in threads.
CMD ["sh", "-c", "uvicorn bot.api:app --host 0.0.0.0 --port ${PORT:-8000} --no-access-log"]
