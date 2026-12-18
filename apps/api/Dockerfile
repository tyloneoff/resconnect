FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
COPY alembic.ini ./
COPY alembic ./alembic
RUN pip install --no-cache-dir .
CMD ["sh", "-c", "alembic upgrade head && uvicorn res_connect_api.main:app --host 0.0.0.0 --port 8000 --no-access-log"]
