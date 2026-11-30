import os

import psycopg2
from psycopg2.extras import RealDictCursor


def get_db_conn():
    database_url = os.getenv("DATABASE_URL", "").strip()
    if database_url:
        if database_url.startswith("postgres://"):
            database_url = database_url.replace("postgres://", "postgresql://", 1)
        return psycopg2.connect(database_url, cursor_factory=RealDictCursor)

    return psycopg2.connect(
        host=os.getenv("POSTGRES_HOST", "localhost"),
        port=int(os.getenv("POSTGRES_PORT", "5432")),
        dbname=os.getenv("POSTGRES_DB", "gitpulse_catalog"),
        user=os.getenv("POSTGRES_USER", "gitpulse"),
        password=os.getenv("POSTGRES_PASSWORD", "gitpulse_dev_pw"),
        cursor_factory=RealDictCursor,
    )
