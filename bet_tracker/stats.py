"""Payout, closing line value (CLV), and summary calculations."""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from bet_tracker.models import Bet, Result

CENT = Decimal("0.01")


def decimal_odds(american_odds: int) -> Decimal:
    """Convert American odds to decimal odds, e.g. +150 -> 2.5."""
    if american_odds > 0:
        return 1 + Decimal(american_odds) / 100
    return 1 + Decimal(100) / -american_odds


def profit(bet: Bet) -> Decimal | None:
    """Return profit or loss in dollars, or None while the bet is pending."""
    match bet.result:
        case Result.WON:
            winnings = bet.stake * (decimal_odds(bet.american_odds) - 1)
            return winnings.quantize(CENT, ROUND_HALF_UP)
        case Result.LOST:
            return -bet.stake
        case Result.PUSH:
            return Decimal("0.00")
        case _:
            return None


def clv(bet: Bet) -> Decimal | None:
    """Return CLV as a percentage, or None without closing odds."""
    if bet.closing_odds is None:
        return None
    taken = decimal_odds(bet.american_odds)
    return (taken / decimal_odds(bet.closing_odds) - 1) * 100


def filter_bets(
    bets: Iterable[Bet],
    sport: str | None = None,
    book: str | None = None,
    result: Result | None = None,
    archived: bool | None = None,
) -> list[Bet]:
    """Return bets matching every given filter; text matching ignores case.

    A filter left as None matches everything.
    """

    def matches(value: str, wanted: str | None) -> bool:
        return wanted is None or value.casefold() == wanted.strip().casefold()

    return [
        bet
        for bet in bets
        if matches(bet.sport, sport)
        and matches(bet.book, book)
        and (result is None or bet.result == result)
        and (archived is None or bet.archived == archived)
    ]


@dataclass
class Summary:
    total: int
    won: int
    lost: int
    push: int
    pending: int
    staked: Decimal  # Every bet, including pending
    settled_stake: Decimal  # Won, lost, and push only
    net_profit: Decimal
    roi: Decimal | None  # Net profit / settled stake; None if nothing is settled
    average_clv: Decimal | None  # None if no bet has closing odds
    clv_count: int


def summarize(bets: Iterable[Bet]) -> Summary:
    bets = list(bets)
    results = Counter(bet.result for bet in bets)
    settled = [bet for bet in bets if bet.result != Result.PENDING]
    settled_stake = sum((bet.stake for bet in settled), Decimal(0))
    net_profit = sum((profit(bet) for bet in settled), Decimal(0))
    clvs = [value for bet in bets if (value := clv(bet)) is not None]
    return Summary(
        total=len(bets),
        won=results[Result.WON],
        lost=results[Result.LOST],
        push=results[Result.PUSH],
        pending=results[Result.PENDING],
        staked=sum((bet.stake for bet in bets), Decimal(0)),
        settled_stake=settled_stake,
        net_profit=net_profit,
        roi=net_profit / settled_stake * 100 if settled else None,
        average_clv=sum(clvs) / len(clvs) if clvs else None,
        clv_count=len(clvs),
    )
