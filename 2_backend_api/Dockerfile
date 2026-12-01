FROM python:3.11-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY 2_backend_api/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
ARG INSTALL_DENSE_RUNTIME=false
RUN if [ "$INSTALL_DENSE_RUNTIME" = "true" ]; then \
      pip install --no-cache-dir sentence-transformers==3.3.1; \
    fi

COPY 2_backend_api/app.py ./app.py
COPY 2_backend_api/bootstrap_demo.py ./bootstrap_demo.py
COPY 3_database/001_init.sql /app/demo-db/001_init.sql
COPY 3_database/002_user_state_columns.sql /app/demo-db/002_user_state_columns.sql
COPY 3_database/seed_mock_data.sql /app/demo-db/seed_mock_data.sql

ENV DEMO_SQL_DIR=/app/demo-db

EXPOSE 8000

CMD ["sh", "-c", "if [ \"${SEED_DEMO_DATA:-false}\" = \"true\" ]; then python bootstrap_demo.py; fi; exec uvicorn app:app --host 0.0.0.0 --port \"${PORT:-8000}\""]
