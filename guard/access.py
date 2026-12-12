"""Persistent bot admission. No account details, messages or credentials."""

import sqlite3
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Member:
    user_id: int
    state: str
    revision: int


class Access:
    def __init__(self, path: Path, admin_id: int):
        self.admin_id = admin_id
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS members (
                user_id INTEGER PRIMARY KEY CHECK (user_id > 0),
                state TEXT NOT NULL CHECK (state IN ('pending', 'approved', 'denied')),
                revision INTEGER NOT NULL DEFAULT 1
            )
        """)

    def close(self) -> None:
        self.db.close()

    def state(self, user_id: int) -> str | None:
        if not self.admin_id:
            return None
        if user_id == self.admin_id:
            return "approved"
        row = self.db.execute("SELECT state FROM members WHERE user_id = ?", (user_id,)).fetchone()
        return row[0] if row else None

    def request(self, user_id: int) -> bool:
        if not self.admin_id or user_id == self.admin_id:
            return False
        return (
            self.db.execute(
                "INSERT OR IGNORE INTO members(user_id, state) VALUES (?, 'pending')",
                (user_id,),
            ).rowcount
            == 1
        )

    def page(self, state: str, offset: int, count: int) -> list[Member]:
        rows = self.db.execute(
            """SELECT user_id, state, revision FROM members
               WHERE state = ? AND user_id != ? ORDER BY user_id LIMIT ? OFFSET ?""",
            (state, self.admin_id, count, offset),
        )
        return [Member(*row) for row in rows]

    def decide(self, actor: int, user_id: int, revision: int, state: str) -> bool:
        # An older inline button must never undo a later moderation decision.
        if not self.admin_id or actor != self.admin_id or user_id == actor:
            return False
        if state not in ("approved", "denied"):
            return False
        return (
            self.db.execute(
                """UPDATE members SET state = ?, revision = revision + 1
               WHERE user_id = ? AND revision = ? AND state != ?""",
                (state, user_id, revision, state),
            ).rowcount
            == 1
        )
