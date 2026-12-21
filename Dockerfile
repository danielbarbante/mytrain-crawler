FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app/src

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY src ./src
COPY sql ./sql
COPY certs ./certs

RUN useradd --system --uid 10001 app
USER app

# Execução única: uma rodada e sai (o agendamento é do EventBridge Scheduler).
# Outros comandos: backfill | sensores | validar --dias ... | init-db
ENTRYPOINT ["python", "-m", "termometria_cron"]
