import logging
import sqlite3  # noqa: F401  — also used in init_schema
from pathlib import Path

logger = logging.getLogger(__name__)

DB_PATH = Path("data/app.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    email TEXT PRIMARY KEY,
    password_hash TEXT,
    plan TEXT NOT NULL DEFAULT 'free',
    stripe_customer_id TEXT,
    stripe_subscription_id TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS videos (
    id TEXT PRIMARY KEY,
    email TEXT NOT NULL,
    output_path TEXT NOT NULL,
    youtube_url TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (email) REFERENCES users(email) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_videos_email ON videos(email);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    email TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    progress TEXT,
    request TEXT NOT NULL,
    result TEXT,
    error TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_jobs_email ON jobs(email);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);

CREATE TABLE IF NOT EXISTS connections (
    email TEXT NOT NULL,
    platform TEXT NOT NULL,
    tokens TEXT NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (email, platform),
    FOREIGN KEY (email) REFERENCES users(email) ON DELETE CASCADE
);
"""


def get_connection() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_schema() -> None:
    with get_connection() as conn:
        conn.executescript(SCHEMA)
        # Back-compat: old DBs may not have the progress column.
        try:
            conn.execute("ALTER TABLE jobs ADD COLUMN progress TEXT")
        except sqlite3.OperationalError:
            pass
        conn.commit()
    logger.info("DB schema initialized at %s", DB_PATH)
