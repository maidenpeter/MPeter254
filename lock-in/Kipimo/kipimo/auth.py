"""Dashboard accounts and sessions. Standard library only.

Two roles: `admin` sees every agent; `agent` is tied to one agent_id and sees
only that agent's pages. Passwords are hashed with scrypt. A session cookie
holds a random token; the database stores only its SHA-256, so a copy of the
database does not let anyone log in.

Five wrong passwords in a row lock an account for 15 minutes.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta

SESSION_DAYS = 7
MAX_FAILED = 5
LOCK_MINUTES = 15
MIN_PASSWORD = 10
_N, _R, _P = 2 ** 14, 8, 1
USERNAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]{1,39}")


@dataclass(frozen=True)
class User:
    username: str
    role: str
    agent_id: str | None

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    def can_see(self, agent_id: str) -> bool:
        return self.is_admin or self.agent_id == agent_id


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return f"scrypt${_N}${_R}${_P}${salt.hex()}${dk.hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, want = stored.split("$")
        if algo != "scrypt":
            return False
        dk = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r),
                            p=int(p), dklen=len(want) // 2)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(dk.hex(), want)


_DUMMY: str | None = None


def _dummy_hash() -> str:
    global _DUMMY
    if _DUMMY is None:
        _DUMMY = hash_password(secrets.token_hex(8))
    return _DUMMY


def has_users(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None


def add_user(conn: sqlite3.Connection, username: str, password: str, role: str,
             agent_id: str | None = None, now: datetime | None = None) -> User:
    username = username.strip().lower()
    if not USERNAME_RE.fullmatch(username):
        raise ValueError("username: 2 to 40 characters, letters, digits, dot, dash or underscore")
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"password must be at least {MIN_PASSWORD} characters")
    if role not in ("admin", "agent"):
        raise ValueError("role must be admin or agent")
    if role == "agent":
        if not agent_id or not conn.execute("SELECT 1 FROM agents WHERE agent_id=?", (agent_id,)).fetchone():
            raise ValueError(f"no agent with id {agent_id!r}")
    else:
        agent_id = None
    if conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
        raise ValueError(f"user {username} already exists")
    conn.execute("INSERT INTO users (username, pw_hash, role, agent_id, created_at) VALUES (?,?,?,?,?)",
                 (username, hash_password(password), role, agent_id,
                  (now or datetime.now()).isoformat(timespec="seconds")))
    conn.commit()
    return User(username, role, agent_id)


def set_password(conn: sqlite3.Connection, username: str, password: str) -> None:
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"password must be at least {MIN_PASSWORD} characters")
    cur = conn.execute("UPDATE users SET pw_hash=?, failed=0, locked_until=NULL WHERE username=?",
                       (hash_password(password), username.lower()))
    if not cur.rowcount:
        raise ValueError(f"no user {username}")
    conn.execute("DELETE FROM sessions WHERE username=?", (username.lower(),))
    conn.commit()


def remove_user(conn: sqlite3.Connection, username: str) -> bool:
    n = conn.execute("DELETE FROM users WHERE username=?", (username.lower(),)).rowcount
    conn.execute("DELETE FROM sessions WHERE username=?", (username.lower(),))
    conn.commit()
    return bool(n)


def list_users(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT username, role, agent_id, created_at, locked_until FROM users "
                        "ORDER BY role, username").fetchall()


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def login(conn: sqlite3.Connection, username: str, password: str,
          now: datetime) -> tuple[str | None, str]:
    """Returns (session token, "") on success, or (None, reason for the user)."""
    username = (username or "").strip().lower()
    row = conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    if row is None:
        check_password(password or "", _dummy_hash())  # same work either way
        return None, "Wrong username or password."
    if row["locked_until"] and datetime.fromisoformat(row["locked_until"]) > now:
        return None, f"Too many wrong tries. Try again after {row['locked_until'][11:16]}."
    if not check_password(password or "", row["pw_hash"]):
        failed = (row["failed"] or 0) + 1
        lock = (now + timedelta(minutes=LOCK_MINUTES)).isoformat(timespec="seconds") if failed >= MAX_FAILED else None
        conn.execute("UPDATE users SET failed=?, locked_until=? WHERE username=?",
                     (0 if lock else failed, lock, username))
        conn.commit()
        return None, ("Too many wrong tries. Account locked for 15 minutes." if lock
                      else "Wrong username or password.")
    token = secrets.token_urlsafe(32)
    conn.execute("UPDATE users SET failed=0, locked_until=NULL WHERE username=?", (username,))
    conn.execute("DELETE FROM sessions WHERE expires_at<?", (now.isoformat(),))
    conn.execute("INSERT INTO sessions (token_hash, username, created_at, expires_at) VALUES (?,?,?,?)",
                 (_token_hash(token), username, now.isoformat(timespec="seconds"),
                  (now + timedelta(days=SESSION_DAYS)).isoformat(timespec="seconds")))
    conn.commit()
    return token, ""


def session_user(conn: sqlite3.Connection, token: str | None, now: datetime) -> User | None:
    if not token:
        return None
    row = conn.execute(
        """SELECT u.username, u.role, u.agent_id, s.expires_at FROM sessions s
           JOIN users u ON u.username = s.username WHERE s.token_hash=?""",
        (_token_hash(token),)).fetchone()
    if row is None or datetime.fromisoformat(row["expires_at"]) <= now:
        return None
    return User(row["username"], row["role"], row["agent_id"])


def logout(conn: sqlite3.Connection, token: str | None) -> None:
    if token:
        conn.execute("DELETE FROM sessions WHERE token_hash=?", (_token_hash(token),))
        conn.commit()
