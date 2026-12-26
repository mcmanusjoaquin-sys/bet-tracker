"""The Bet data model and its validation rules."""

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum


MAX_ODDS = 2**63 - 1  # The largest integer SQLite can store


class Result(StrEnum):
    PENDING = "pending"
    WON = "won"
    LOST = "lost"
    PUSH = "push"


class BetType(StrEnum):
    SPREAD = "spread"
    MONEYLINE = "moneyline"
    TOTAL = "total"
    PLAYER_PROP = "player_prop"
    OTHER = "other"

    @property
    def label(self) -> str:
        if self is BetType.TOTAL:
            return "Total (over/under)"
        return self.value.replace("_", " ").capitalize()


def parse_bet_type(value: str | None) -> BetType | None:
    """Parse an optional bet type; None or blank means it isn't set."""
    if value is None or not value.strip():
        return None
    try:
        return BetType(value.strip().casefold())
    except ValueError:
        raise ValueError(
            "must be spread, moneyline, total, player_prop, or other"
        ) from None


def default_line(line: str, bet_type: BetType | None) -> str:
    """Return "ML" for a moneyline bet without a line, otherwise the line as is."""
    return "ML" if bet_type == BetType.MONEYLINE and not line.strip() else line


def parse_text(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("cannot be blank")
    return value


def parse_odds(value: str | int) -> int:
    try:
        odds = int(value)
    except ValueError:
        raise ValueError("must be a whole number, e.g. -150 or +120") from None
    if abs(odds) < 100:
        raise ValueError("must be -100 or lower, or +100 or higher")
    if abs(odds) > MAX_ODDS:
        raise ValueError("is too large")
    return odds


def parse_closing_odds(value: str) -> int | None:
    """Parse optional odds; blank or "none" means there are no closing odds."""
    value = value.strip()
    return None if value.casefold() in ("", "none") else parse_odds(value)


def parse_stake(value: str | Decimal) -> Decimal:
    try:
        stake = Decimal(value)
    except InvalidOperation:
        raise ValueError("must be a dollar amount, e.g. 25 or 25.50") from None
    if not stake.is_finite() or stake <= 0:
        raise ValueError("must be greater than zero")
    try:
        cents = stake.quantize(Decimal("0.01"))
    except InvalidOperation:
        raise ValueError("is too large") from None
    if cents != stake:
        raise ValueError("cannot have more than two decimal places")
    return cents


def parse_timestamp(value: str | datetime) -> datetime:
    """Parse ISO 8601; values without a UTC offset are taken as local time."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.strip())
        except ValueError:
            raise ValueError("must be ISO 8601, e.g. 2026-01-31T19:30:00") from None
    try:
        return value if value.tzinfo else value.astimezone()
    except (OverflowError, OSError):
        raise ValueError("is out of range") from None


def now() -> datetime:
    return datetime.now().astimezone().replace(microsecond=0)


@dataclass
class Bet:
    sport: str
    league: str
    event: str
    pick: str
    book: str
    line: str  # Free text: a spread/total ("-1.5"), or "ML" for a moneyline
    american_odds: int
    stake: Decimal
    timestamp: datetime = field(default_factory=now)
    result: Result = Result.PENDING
    id: int | None = None  # Assigned by the database
    closing_odds: int | None = None  # American odds when the market closed
    archived: bool = False  # Hidden from the default views
    bet_type: BetType | None = None

    def __post_init__(self) -> None:
        self.bet_type = parse_bet_type(self.bet_type)
        self.line = default_line(self.line, self.bet_type)
        for name in ("sport", "league", "event", "pick", "book", "line"):
            setattr(self, name, parse_text(getattr(self, name)))
        self.american_odds = parse_odds(self.american_odds)
        if self.closing_odds is not None:
            self.closing_odds = parse_odds(self.closing_odds)
        self.stake = parse_stake(self.stake)
        self.timestamp = parse_timestamp(self.timestamp)
        self.result = Result(self.result)
        self.archived = bool(self.archived)  # SQLite stores 0 or 1
