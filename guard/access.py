"""Bot admission and ID-only profile links. A link grants no additional permissions."""

import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .protocol import MAX_ACCOUNTS


@dataclass(frozen=True)
class Member:
    user_id: int
    state: str
    revision: int


@dataclass(frozen=True)
class Binding:
    id: int
    owner_id: int
    profile_id: int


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
        # Never recycle an ID referenced by an older Telegram unlink button.
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS bindings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id INTEGER NOT NULL CHECK (owner_id > 0),
                profile_id INTEGER NOT NULL UNIQUE CHECK (profile_id > 0)
            )
        """)
        self.db.execute("CREATE INDEX IF NOT EXISTS bindings_owner ON bindings(owner_id)")

    @contextmanager
    def _write(self):
        # Reserve the writer before checking approval or counting links.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            yield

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
        with self._write():
            changed = (
                self.db.execute(
                    """UPDATE members SET state = ?, revision = revision + 1
                   WHERE user_id = ? AND revision = ? AND state != ?""",
                    (state, user_id, revision, state),
                ).rowcount
                == 1
            )
            if changed and state == "denied":
                self.db.execute(
                    "DELETE FROM bindings WHERE owner_id = ? OR profile_id = ?", (user_id, user_id)
                )
            return changed

    def bind(self, owner_id: int, profile_id: int) -> Binding | None:
        if not (0 < owner_id < 2**63 and 0 < profile_id < 2**63):
            return None
        with self._write():
            if self.state(owner_id) != "approved" or self.state(profile_id) != "approved":
                return None
            cursor = self.db.execute(
                """INSERT OR IGNORE INTO bindings(owner_id, profile_id)
                   SELECT ?, ? WHERE (SELECT count(*) FROM bindings WHERE owner_id = ?) < ?""",
                (owner_id, profile_id, owner_id, MAX_ACCOUNTS),
            )
            if cursor.rowcount != 1:
                return None
            return Binding(cursor.lastrowid, owner_id, profile_id)

    def bindings(self, owner_id: int) -> list[Binding]:
        rows = self.db.execute(
            "SELECT id, owner_id, profile_id FROM bindings WHERE owner_id = ? ORDER BY id",
            (owner_id,),
        )
        return [Binding(*row) for row in rows]

    def binding(self, profile_id: int) -> Binding | None:
        row = self.db.execute(
            "SELECT id, owner_id, profile_id FROM bindings WHERE profile_id = ?", (profile_id,)
        ).fetchone()
        return Binding(*row) if row else None

    def unbind(self, actor: int, binding_id: int) -> Binding | None:
        if not 0 < binding_id < 2**63:
            return None
        with self._write():
            row = self.db.execute(
                "SELECT id, owner_id, profile_id FROM bindings WHERE id = ?", (binding_id,)
            ).fetchone()
            if not row or actor not in (row[1], row[2]):
                return None
            self.db.execute("DELETE FROM bindings WHERE id = ?", (binding_id,))
            return Binding(*row)
