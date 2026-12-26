"""CSV export shared by the CLI and the web UI."""

import csv
import io
from collections.abc import Iterable

from bet_tracker.models import Bet
from bet_tracker.stats import clv, profit

COLUMNS = (
    "id", "timestamp", "sport", "league", "event", "pick", "book", "line",
    "american_odds", "closing_odds", "stake", "result", "profit_loss", "clv_pct",
    "archived",
)


def to_csv(bets: Iterable[Bet]) -> str:
    """Return the bets as CSV text; values that don't apply are left empty."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(COLUMNS)
    for bet in bets:
        clv_pct = clv(bet)
        writer.writerow(
            (
                bet.id,
                bet.timestamp.isoformat(),
                bet.sport,
                bet.league,
                bet.event,
                bet.pick,
                bet.book,
                bet.line,
                bet.american_odds,
                bet.closing_odds,  # csv writes None as an empty field
                bet.stake,
                bet.result.value,
                profit(bet),
                None if clv_pct is None else f"{clv_pct:.2f}",
                "true" if bet.archived else "false",
            )
        )
    return output.getvalue()
