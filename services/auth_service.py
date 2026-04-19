import datetime as dt
import logging
import os
import re
import sqlite3
import uuid

import bcrypt
import jwt

from utils.db import get_connection

logger = logging.getLogger(__name__)

JWT_SECRET = os.environ.get("JWT_SECRET", "")
JWT_ALGORITHM = "HS256"
JWT_EXPIRY_DAYS = 7
MIN_PASSWORD_LENGTH = 8

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class AuthError(Exception):
    """Raised for registration, login, and token errors."""


def _require_secret() -> str:
    if not JWT_SECRET:
        raise AuthError("JWT_SECRET environment variable is not set")
    return JWT_SECRET


def _normalize_email(email: str) -> str:
    email = (email or "").strip().lower()
    if not EMAIL_PATTERN.match(email):
        raise AuthError("Invalid email")
    return email


def _hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def _verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except ValueError:
        return False


def issue_token(email: str) -> str:
    secret = _require_secret()
    now = dt.datetime.now(dt.timezone.utc)
    payload = {
        "sub": email,
        "iat": now,
        "exp": now + dt.timedelta(days=JWT_EXPIRY_DAYS),
    }
    return jwt.encode(payload, secret, algorithm=JWT_ALGORITHM)


def verify_token(token: str) -> str:
    secret = _require_secret()
    try:
        payload = jwt.decode(token, secret, algorithms=[JWT_ALGORITHM])
    except jwt.ExpiredSignatureError as exc:
        raise AuthError("Token expired") from exc
    except jwt.InvalidTokenError as exc:
        raise AuthError(f"Invalid token: {exc}") from exc

    email = payload.get("sub")
    if not email or not isinstance(email, str):
        raise AuthError("Token missing 'sub' claim")
    return email


def register_user(email: str, password: str) -> str:
    email = _normalize_email(email)
    if len(password) < MIN_PASSWORD_LENGTH:
        raise AuthError(
            f"Password must be at least {MIN_PASSWORD_LENGTH} characters"
        )

    password_hash = _hash_password(password)
    with get_connection() as conn:
        existing = conn.execute(
            "SELECT password_hash FROM users WHERE email = ?", (email,)
        ).fetchone()

        if existing is None:
            conn.execute(
                "INSERT INTO users (email, password_hash) VALUES (?, ?)",
                (email, password_hash),
            )
        elif existing[0]:
            raise AuthError("Email already registered")
        else:
            # User pre-exists from a Stripe webhook with no password set yet.
            conn.execute(
                "UPDATE users SET password_hash = ? WHERE email = ?",
                (password_hash, email),
            )
        conn.commit()

    logger.info("Registered user %s", email)
    return issue_token(email)


def authenticate(email: str, password: str) -> str:
    email = _normalize_email(email)
    with get_connection() as conn:
        row = conn.execute(
            "SELECT password_hash FROM users WHERE email = ?", (email,)
        ).fetchone()

    if not row or not row[0] or not _verify_password(password, row[0]):
        raise AuthError("Invalid email or password")

    logger.info("Authenticated user %s", email)
    return issue_token(email)


def record_video(email: str, output_path: str, youtube_url: str | None = None) -> str:
    """Attach a generated video to a user. Creates the user row on demand so
    videos never orphan."""
    email = email.lower()
    video_id = uuid.uuid4().hex
    with get_connection() as conn:
        try:
            conn.execute(
                "INSERT INTO videos (id, email, output_path, youtube_url) "
                "VALUES (?, ?, ?, ?)",
                (video_id, email, output_path, youtube_url),
            )
        except sqlite3.IntegrityError:
            conn.execute(
                "INSERT OR IGNORE INTO users (email) VALUES (?)", (email,)
            )
            conn.execute(
                "INSERT INTO videos (id, email, output_path, youtube_url) "
                "VALUES (?, ?, ?, ?)",
                (video_id, email, output_path, youtube_url),
            )
        conn.commit()
    return video_id


def list_videos(email: str) -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT id, output_path, youtube_url, created_at "
            "FROM videos WHERE email = ? ORDER BY created_at DESC",
            (email.lower(),),
        ).fetchall()
    return [
        {
            "id": r[0],
            "output_path": r[1],
            "youtube_url": r[2],
            "created_at": r[3],
        }
        for r in rows
    ]
