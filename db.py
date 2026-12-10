import os
import threading
import mysql.connector
from dotenv import load_dotenv

load_dotenv()

_schema_lock = threading.Lock()
_schema_initialized = False
_SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sql", "init_schema.sql")


def _ensure_schema(connection):
    """Create missing FixNear tables once per process on initial connection."""
    global _schema_initialized
    if _schema_initialized or not os.path.isfile(_SCHEMA_PATH):
        return

    with _schema_lock:
        if _schema_initialized:
            return
        with open(_SCHEMA_PATH, "r", encoding="utf-8") as schema_file:
            statements = [
                stmt.strip()
                for stmt in schema_file.read().split(";")
                if stmt.strip() and not all(
                    line.strip().startswith("--") or not line.strip()
                    for line in stmt.strip().splitlines()
                )
            ]

        cursor = connection.cursor()
        try:
            for statement in statements:
                cursor.execute(statement)
            connection.commit()
            _schema_initialized = True
        finally:
            cursor.close()


def get_db_connection():
    """Open a MySQL connection using DB_* vars or Railway MYSQL* defaults."""
    connection = mysql.connector.connect(
        host=os.getenv("DB_HOST") or os.getenv("MYSQLHOST") or "localhost",
        port=int(os.getenv("DB_PORT") or os.getenv("MYSQLPORT") or 3306),
        user=os.getenv("DB_USER") or os.getenv("MYSQLUSER") or "root",
        password=os.getenv("DB_PASSWORD") or os.getenv("MYSQLPASSWORD") or "",
        database=os.getenv("DB_NAME") or os.getenv("MYSQLDATABASE") or "railway",
    )
    _ensure_schema(connection)
    return connection