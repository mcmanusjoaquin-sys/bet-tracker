import sqlite3
from contextlib import closing
from decimal import Decimal

from bet_tracker.models import Result
from bet_tracker.repository import BetRepository

PHASE_ONE_SCHEMA = """
CREATE TABLE bets (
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
                  CHECK (result IN ('pending', 'won', 'lost', 'push'))
)
"""


def test_add_and_list_round_trip(repository, make_bet):
    bet = make_bet(stake="25.50", closing_odds=-160)
    assert repository.add(bet) == 1
    assert repository.list_all() == [bet]


def test_list_is_chronological_across_utc_offsets(repository, make_bet):
    repository.add(make_bet(pick="later", timestamp="2026-07-04T20:00:00-04:00"))
    repository.add(make_bet(pick="earlier", timestamp="2026-07-04T21:00:00+00:00"))
    assert [bet.pick for bet in repository.list_all()] == ["earlier", "later"]


def test_settle_updates_only_the_given_bet(repository, make_bet):
    repository.add(make_bet())
    repository.add(make_bet())
    settled = repository.settle(1, Result.WON, -160)
    first, second = repository.list_all()
    assert first == settled
    assert (first.result, first.closing_odds) == (Result.WON, -160)
    assert (second.result, second.closing_odds) == (Result.PENDING, None)


def test_settle_again_updates_or_keeps_closing_odds(repository, make_bet):
    repository.add(make_bet())
    assert repository.settle(1, Result.WON).closing_odds is None
    assert repository.settle(1, Result.WON, -160).closing_odds == -160
    corrected = repository.settle(1, Result.LOST)
    assert (corrected.result, corrected.closing_odds) == (Result.LOST, -160)


def test_settle_unknown_bet(repository):
    assert repository.settle(99, Result.WON) is None


def test_migrates_phase_one_database(db_path):
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute(PHASE_ONE_SCHEMA)
        conn.execute(
            "INSERT INTO bets VALUES (7, 'Baseball', 'MLB', 'Yankees @ Red Sox',"
            " 'Yankees -1.5', 'DraftKings', '-1.5', -150, '25.50',"
            " '2026-07-04T19:05:00-04:00', 'won')"
        )

    BetRepository(db_path)
    repository = BetRepository(db_path)  # Migrating twice is harmless

    [bet] = repository.list_all()
    assert (bet.id, bet.stake, bet.result) == (7, Decimal("25.50"), Result.WON)
    assert bet.closing_odds is None
    assert repository.settle(7, Result.WON, -160).closing_odds == -160


def test_update_bet(repository, make_bet):
    repository.add(make_bet(result="won", closing_odds=-160))
    repository.add(make_bet())
    changed = make_bet(
        id=1,
        sport="Basketball",
        league="NBA",
        event="Lakers @ Celtics",
        pick="Celtics ML",
        book="FanDuel",
        line="+120",
        american_odds=120,
        stake="12.34",
        timestamp="2026-12-25T17:00:00-05:00",
    )
    assert repository.update_bet(changed) is True
    assert repository.get(1) == changed  # Includes pending and no closing odds
    assert repository.get(2) == make_bet(id=2)


def test_delete_bet(repository, make_bet):
    repository.add(make_bet())
    repository.add(make_bet())
    assert repository.delete_bet(1) is True
    assert repository.get(1) is None
    assert [bet.id for bet in repository.list_all()] == [2]


def test_update_and_delete_unknown_bet(repository, make_bet):
    repository.add(make_bet())
    assert repository.update_bet(make_bet(id=99, pick="Other")) is False
    assert repository.delete_bet(99) is False
    assert repository.list_all() == [make_bet(id=1)]


def test_migrates_archived_column(db_path):
    """Upgrade a database that already has closing_odds but not archived."""
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute(PHASE_ONE_SCHEMA)
        conn.execute("ALTER TABLE bets ADD COLUMN closing_odds INTEGER")
        conn.execute(
            "INSERT INTO bets VALUES (7, 'Baseball', 'MLB', 'Yankees @ Red Sox',"
            " 'Yankees -1.5', 'DraftKings', '-1.5', -150, '25.50',"
            " '2026-07-04T19:05:00-04:00', 'won', -160)"
        )

    BetRepository(db_path)
    repository = BetRepository(db_path)  # Migrating twice is harmless

    [bet] = repository.list_all()
    assert (bet.id, bet.closing_odds, bet.archived) == (7, -160, False)
    assert repository.set_archived(7, True) is True
    assert BetRepository(db_path).get(7).archived is True


def test_archived_is_stored_as_integer(repository, db_path, make_bet):
    repository.add(make_bet())
    repository.add(make_bet(archived=True))
    with closing(sqlite3.connect(db_path)) as conn:
        rows = conn.execute("SELECT archived, typeof(archived) FROM bets").fetchall()
    assert rows == [(0, "integer"), (1, "integer")]


def test_archive_and_unarchive(repository, make_bet):
    repository.add(make_bet())
    assert repository.set_archived(1, True) is True
    assert repository.get(1) == make_bet(id=1, archived=True)
    assert repository.set_archived(1, False) is True
    assert repository.get(1) == make_bet(id=1)
    assert repository.set_archived(99, True) is False
