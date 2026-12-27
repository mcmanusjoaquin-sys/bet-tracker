"""SQLite persistence for bets."""

import sqlite3
from contextlib import closing
from pathlib import Path

from bet_tracker.models import Bet, Result

DB_PATH = Path(__file__).resolve().parent.parent / "bets.db"

# stake is TEXT so that exact decimal values survive the round trip.
SCHEMA = """
CREATE TABLE IF NOT EXISTS bets (
    id            INTEGER PRIMARY KEY,
    sport         TEXT NOT NULL,
    league        TEXT NOT NULL,
    event         TEXT NOT NULL,
    pick          TEXT NOT NULL,
    book          TEXT NOT NULL,
    line          TEXT NOT NULL,
    american_odds INTEGER NOT NULL,
    stake         TEXT NOT NULL,
    timestamp     TEXT NOT NULL,
    result        TEXT NOT NULL DEFAULT 'pending'
                  CHECK (result IN ('pending', 'won', 'lost', 'push')),
    closing_odds  INTEGER,
    archived      INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1)),
    bet_type      TEXT
)
"""

# Columns added since the first version, for upgrading older databases.
ADDED_COLUMNS = {
    "closing_odds": "INTEGER",
    "archived": "INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1))",
    "bet_type": "TEXT",
}


class BetRepository:
    def __init__(self, db_path: Path = DB_PATH) -> None:
        self.db_path = db_path
        with closing(self._connect()) as conn, conn:
            conn.execute(SCHEMA)
            self._migrate(conn)

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        """Add columns missing from databases made by earlier versions."""
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(bets)")}
        for name, definition in ADDED_COLUMNS.items():
            if name not in columns:
                conn.execute(f"ALTER TABLE bets ADD COLUMN {name} {definition}")

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    @staticmethod
    def _values(bet: Bet) -> tuple[str | int | None, ...]:
        """Return the bet's column values, without the id, in table order."""
        return (
            bet.sport,
            bet.league,
            bet.event,
            bet.pick,
            bet.book,
            bet.line,
            bet.american_odds,
            str(bet.stake),
            bet.timestamp.isoformat(),
            bet.result.value,
            bet.closing_odds,
            int(bet.archived),
            bet.bet_type.value if bet.bet_type else None,
        )

    def add(self, bet: Bet) -> int:
        """Save a bet, set its id, and return that id."""
        with closing(self._connect()) as conn, conn:
            cursor = conn.execute(
                """
                INSERT INTO bets (sport, league, event, pick, book, line,
                                  american_odds, stake, timestamp, result,
                                  closing_odds, archived, bet_type)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                self._values(bet),
            )
        bet.id = cursor.lastrowid
        return bet.id

    def get(self, bet_id: int) -> Bet | None:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM bets WHERE id = ?", (bet_id,)).fetchone()
        return Bet(**dict(row)) if row else None

    def settle(
        self,
        bet_id: int,
        result: Result,
        closing_odds: int | None = None,
        *,
        keep_closing_odds: bool = True,
    ) -> Bet | None:
        """Set a bet's result and return the updated bet, or None if not found.

        When no closing odds are given, any already on the bet are kept, or
        cleared if keep_closing_odds is False.
        """
        fallback = "closing_odds" if keep_closing_odds else "NULL"
        with closing(self._connect()) as conn, conn:
            conn.execute(
                f"""
                UPDATE bets
                SET result = ?, closing_odds = COALESCE(?, {fallback})
                WHERE id = ?
                """,
                (result.value, closing_odds, bet_id),
            )
        return self.get(bet_id)

    def settle_pending(
        self, bet_id: int, result: Result, closing_odds: int | None = None
    ) -> bool:
        """Settle a bet only if it's still pending; return whether it was.

        The closing odds are only used if the bet has none.
        """
        with closing(self._connect()) as conn, conn:
            cursor = conn.execute(
                """
                UPDATE bets
                SET result = ?, closing_odds = COALESCE(closing_odds, ?)
                WHERE id = ? AND result = ?
                """,
                (result.value, closing_odds, bet_id, Result.PENDING.value),
            )
        return cursor.rowcount == 1

    def fill_closing_odds(self, bet_id: int, closing_odds: int) -> bool:
        """Save closing odds only if the bet has none; return whether it did so."""
        with closing(self._connect()) as conn, conn:
            cursor = conn.execute(
                "UPDATE bets SET closing_odds = ?"
                " WHERE id = ? AND closing_odds IS NULL",
                (closing_odds, bet_id),
            )
        return cursor.rowcount == 1

    def update_bet(self, bet: Bet) -> bool:
        """Overwrite the saved bet that has bet.id; return False if not found."""
        with closing(self._connect()) as conn, conn:
            cursor = conn.execute(
                """
                UPDATE bets
                SET sport = ?, league = ?, event = ?, pick = ?, book = ?, line = ?,
                    american_odds = ?, stake = ?, timestamp = ?, result = ?,
                    closing_odds = ?, archived = ?, bet_type = ?
                WHERE id = ?
                """,
                (*self._values(bet), bet.id),
            )
        return cursor.rowcount == 1

    def set_archived(self, bet_id: int, archived: bool) -> bool:
        """Archive or unarchive a bet; return False if not found."""
        with closing(self._connect()) as conn, conn:
            cursor = conn.execute(
                "UPDATE bets SET archived = ? WHERE id = ?", (int(archived), bet_id)
            )
        return cursor.rowcount == 1

    def delete_bet(self, bet_id: int) -> bool:
        """Delete a bet; return False if not found."""
        with closing(self._connect()) as conn, conn:
            cursor = conn.execute("DELETE FROM bets WHERE id = ?", (bet_id,))
        return cursor.rowcount == 1

    def distinct_books(self) -> list[str]:
        """Return each sportsbook used, archived bets included, most used first.

        Names that differ only by case count as one, in their latest spelling.
        """
        with closing(self._connect()) as conn:
            # With MAX(id), SQLite takes the other columns from that latest row.
            rows = conn.execute(
                """
                SELECT book, MAX(id) FROM bets
                GROUP BY book COLLATE NOCASE
                ORDER BY COUNT(*) DESC, book COLLATE NOCASE
                """
            )
            return [row["book"] for row in rows]

    def list_all(self) -> list[Bet]:
        """Return every bet, archived ones included, oldest first."""
        with closing(self._connect()) as conn:
            # datetime() normalises UTC offsets so mixed timezones sort correctly.
            rows = conn.execute("SELECT * FROM bets ORDER BY datetime(timestamp), id")
            return [Bet(**dict(row)) for row in rows]
