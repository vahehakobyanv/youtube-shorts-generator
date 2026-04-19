import json
import logging

from utils.db import get_connection

logger = logging.getLogger(__name__)


def save_connection(email: str, platform: str, tokens: dict) -> None:
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO connections (email, platform, tokens)
            VALUES (?, ?, ?)
            ON CONFLICT(email, platform) DO UPDATE SET
                tokens = excluded.tokens,
                updated_at = CURRENT_TIMESTAMP
            """,
            (email.lower(), platform, json.dumps(tokens)),
        )
        conn.commit()
    logger.info("Stored %s connection for %s", platform, email)


def get_connection_tokens(email: str, platform: str) -> dict | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT tokens FROM connections WHERE email = ? AND platform = ?",
            (email.lower(), platform),
        ).fetchone()
    if not row:
        return None
    try:
        return json.loads(row[0])
    except json.JSONDecodeError:
        logger.warning("Corrupt tokens row for %s/%s", email, platform)
        return None


def list_connections(email: str) -> list[str]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT platform FROM connections WHERE email = ? ORDER BY platform",
            (email.lower(),),
        ).fetchall()
    return [r[0] for r in rows]


def delete_connection(email: str, platform: str) -> bool:
    with get_connection() as conn:
        cur = conn.execute(
            "DELETE FROM connections WHERE email = ? AND platform = ?",
            (email.lower(), platform),
        )
        conn.commit()
    return cur.rowcount > 0
