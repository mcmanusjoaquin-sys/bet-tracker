from pathlib import Path

import pytest

from bet_tracker.models import Bet
from bet_tracker.repository import BetRepository


@pytest.fixture
def make_bet():
    def make(**overrides) -> Bet:
        fields = {
            "sport": "Baseball",
            "league": "MLB",
            "event": "Yankees @ Red Sox",
            "pick": "Yankees -1.5",
            "book": "DraftKings",
            "line": "-1.5",
            "american_odds": -150,
            "stake": "30",
            "timestamp": "2026-07-04T19:05:00-04:00",
        }
        return Bet(**fields | overrides)

    return make


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "bets.db"


@pytest.fixture
def repository(db_path: Path) -> BetRepository:
    return BetRepository(db_path)
