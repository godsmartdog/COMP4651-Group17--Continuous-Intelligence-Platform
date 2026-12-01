import os
import time
from pathlib import Path

import psycopg2


_SQL_FILES = (
    "001_init.sql",
    "002_user_state_columns.sql",
    "seed_mock_data.sql",
)
_CONNECT_ATTEMPTS = 12
_RETRY_SECONDS = 5


def _database_url() -> str:
    value = os.getenv("DATABASE_URL", "").strip()
    if not value:
        raise RuntimeError("DATABASE_URL is required to initialize the demo database.")
    if value.startswith("postgres://"):
        value = value.replace("postgres://", "postgresql://", 1)
    return value


def initialize_demo_database() -> None:
    sql_dir = Path(os.getenv("DEMO_SQL_DIR", Path(__file__).resolve().parents[1] / "3_database"))
    scripts = [(sql_dir / name, (sql_dir / name).read_text(encoding="utf-8")) for name in _SQL_FILES]

    connection = None
    for attempt in range(1, _CONNECT_ATTEMPTS + 1):
        try:
            connection = psycopg2.connect(_database_url(), connect_timeout=5)
            break
        except psycopg2.OperationalError as exc:
            if attempt == _CONNECT_ATTEMPTS:
                raise RuntimeError("Could not connect to PostgreSQL to initialize the demo database.") from exc
            print(f"Waiting for PostgreSQL before demo initialization ({attempt}/{_CONNECT_ATTEMPTS}).")
            time.sleep(_RETRY_SECONDS)

    if connection is None:
        raise RuntimeError("PostgreSQL connection was not established.")

    try:
        with connection:
            with connection.cursor() as cursor:
                for path, script in scripts:
                    cursor.execute(script)
                    print(f"Applied demo database script: {path.name}")
    finally:
        connection.close()


if __name__ == "__main__":
    initialize_demo_database()
