FROM python:3.11-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    SAIL_DB_PATH=/tmp/sail_regatta.db \
    SAIL_CONFIG_DIR=/app/configs

COPY pyproject.toml requirements.txt ./
COPY src ./src
COPY configs ./configs
COPY sample_data ./sample_data
COPY docs ./docs
COPY tests ./tests

EXPOSE 8000

CMD ["python3", "-m", "sail_regatta_rank.cli", "serve", "--host", "0.0.0.0", "--port", "8000"]
