"""Command-line interface."""

import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager

import click

from bet_tracker.formatting import format_percent, format_profit
from bet_tracker.models import (
    Bet,
    Result,
    now,
    parse_closing_odds,
    parse_odds,
    parse_stake,
    parse_text,
    parse_timestamp,
)
from bet_tracker.repository import BetRepository
from bet_tracker.stats import clv, filter_bets, profit, summarize

HEADERS = (
    "ID", "Date", "Sport", "Pick", "Book", "Line", "Odds", "Stake", "Result", "CLV"
)
RIGHT_ALIGNED = {"ID", "Line", "Odds", "Stake", "CLV"}


@contextmanager
def open_repository() -> Iterator[BetRepository]:
    """Yield the repository, reporting database errors without a traceback."""
    try:
        yield BetRepository()
    except sqlite3.Error as exc:
        raise click.ClickException(f"Database error: {exc}") from exc


def odds_option(
    ctx: click.Context, param: click.Parameter, value: str | None
) -> int | None:
    try:
        return None if value is None else parse_odds(value)
    except ValueError as exc:
        raise click.BadParameter(str(exc)) from None


def ask[T](label: str, parse: Callable[[str], T], default: str | None = None) -> T:
    """Prompt until the parser accepts the answer."""

    def convert(value: str) -> T:
        try:
            return parse(value)
        except ValueError as exc:
            raise click.UsageError(f"value {exc}") from None

    return click.prompt(label, default=default, value_proc=convert)


def prompt_bet(current: Bet | None = None) -> Bet:
    """Prompt for every field, defaulting to the current bet's values if given."""

    def ask_text(label: str, name: str) -> str:
        return ask(label, parse_text, getattr(current, name) if current else None)

    bet = Bet(
        sport=ask_text("Sport", "sport"),
        league=ask_text("League", "league"),
        event=ask_text("Event", "event"),
        pick=ask_text("Pick", "pick"),
        book=ask_text("Book", "book"),
        line=ask_text("Line (e.g. -1.5 or -150)", "line"),
        american_odds=ask(
            "American odds (e.g. -150)",
            parse_odds,
            f"{current.american_odds:+d}" if current else None,
        ),
        stake=ask("Stake ($)", parse_stake, str(current.stake) if current else None),
        timestamp=ask(
            "Timestamp (ISO 8601)",
            parse_timestamp,
            (current.timestamp if current else now()).isoformat(),
        ),
        result=click.prompt(
            "Result",
            type=click.Choice([r.value for r in Result], case_sensitive=False),
            default=(current.result if current else Result.PENDING).value,
        ),
    )
    if current:
        bet.id = current.id
        closing = current.closing_odds
        bet.closing_odds = ask(
            "Closing odds ('none' to clear)",
            parse_closing_odds,
            "none" if closing is None else f"{closing:+d}",
        )
    return bet


def format_table(bets: list[Bet]) -> str:
    rows = [
        (
            str(bet.id),
            f"{bet.timestamp:%Y-%m-%d}",
            bet.sport,
            bet.pick,
            bet.book,
            bet.line,
            f"{bet.american_odds:+d}",
            f"${bet.stake:,.2f}",
            bet.result.value,
            format_percent(clv(bet)),
        )
        for bet in bets
    ]
    widths = [max(map(len, column)) for column in zip(HEADERS, *rows)]

    def render(cells: tuple[str, ...]) -> str:
        return "  ".join(
            cell.rjust(width) if header in RIGHT_ALIGNED else cell.ljust(width)
            for header, cell, width in zip(HEADERS, cells, widths)
        ).rstrip()

    divider = "  ".join("-" * width for width in widths)
    return "\n".join([render(HEADERS), divider, *map(render, rows)])


def describe(bet: Bet) -> str:
    """Return a one-line summary of a bet."""
    return (
        f"Bet #{bet.id}: {bet.timestamp:%Y-%m-%d} {bet.sport}, {bet.event}, "
        f"{bet.pick} at {bet.american_odds:+d} ({bet.book}), "
        f"${bet.stake:,.2f}, {bet.result.value}"
    )


def not_found(bet_id: int) -> click.ClickException:
    return click.ClickException(f"No bet with ID {bet_id}.")


@click.group()
def cli() -> None:
    """Log and review sports bets."""


@cli.command()
def add() -> None:
    """Prompt for a bet's details and save it."""
    bet = prompt_bet()
    with open_repository() as repository:
        bet_id = repository.add(bet)
    click.echo(f"Saved bet #{bet_id}.")


@cli.command(name="list")
def list_bets() -> None:
    """Print all saved bets."""
    with open_repository() as repository:
        bets = repository.list_all()
    click.echo(format_table(bets) if bets else "No bets saved yet.")


@cli.command()
@click.argument("bet_id", type=int)
@click.argument(
    "result",
    type=click.Choice(
        [Result.WON.value, Result.LOST.value, Result.PUSH.value], case_sensitive=False
    ),
)
@click.option(
    "--closing-odds",
    callback=odds_option,
    metavar="ODDS",
    help="American odds at close, e.g. -160 or +120.",
)
def settle(bet_id: int, result: str, closing_odds: int | None) -> None:
    """Record a bet's result, and optionally its closing odds.

    Run it again on a settled bet to correct the result or closing odds.
    """
    with open_repository() as repository:
        bet = repository.settle(bet_id, Result(result), closing_odds)
    if bet is None:
        raise not_found(bet_id)
    message = f"Bet #{bet.id} {bet.result.value}: {format_profit(profit(bet))}"
    if bet.closing_odds is not None:
        message += f", CLV {format_percent(clv(bet))}"
    click.echo(message)


@cli.command()
@click.argument("bet_id", type=int)
def edit(bet_id: int) -> None:
    """Change any of a bet's details.

    Press Enter to keep the value shown in brackets. Nothing is saved until the
    last prompt is answered.
    """
    with open_repository() as repository:
        current = repository.get(bet_id)
        if current is None:
            raise not_found(bet_id)
        bet = prompt_bet(current)
        if not repository.update_bet(bet):
            raise not_found(bet_id)
    click.echo(f"Updated {describe(bet)}")


@cli.command()
@click.argument("bet_id", type=int)
@click.option("-y", "--yes", is_flag=True, help="Delete without asking.")
def delete(bet_id: int, yes: bool) -> None:
    """Permanently delete a bet."""
    with open_repository() as repository:
        bet = repository.get(bet_id)
        if bet is None:
            raise not_found(bet_id)
        click.echo(describe(bet))
        if not yes:
            click.confirm("Delete this bet?", abort=True)
        if not repository.delete_bet(bet_id):
            raise not_found(bet_id)
    click.echo(f"Deleted bet #{bet_id}.")


@cli.command()
@click.option("--sport", help="Only include this sport (case-insensitive).")
@click.option("--book", help="Only include this sportsbook (case-insensitive).")
def stats(sport: str | None, book: str | None) -> None:
    """Print record, profit, ROI, and average CLV."""
    with open_repository() as repository:
        bets = repository.list_all()
    bets = filter_bets(bets, sport=sport, book=book)
    if not bets:
        click.echo("No matching bets.")
        return

    summary = summarize(bets)
    record = f"{summary.won}-{summary.lost}-{summary.push}"
    rows = [
        ("Total bets", str(summary.total)),
        ("Record (W-L-P)", f"{record} ({summary.pending} pending)"),
        (
            "Total staked",
            f"${summary.staked:,.2f} (${summary.settled_stake:,.2f} settled)",
        ),
        ("Net profit/loss", format_profit(summary.net_profit)),
        ("ROI", format_percent(summary.roi)),
        (
            "Average CLV",
            f"{format_percent(summary.average_clv)}"
            f" ({summary.clv_count} with closing odds)",
        ),
    ]
    for label, value in rows:
        click.echo(f"{label:<17}{value}")


@cli.command()
@click.option(
    "--port",
    type=click.IntRange(1, 65535),
    default=5000,
    show_default=True,
    help="Port to listen on.",
)
def web(port: int) -> None:
    """Run the web UI, reachable only from this computer."""
    from bet_tracker.web import create_app  # Only this command needs Flask

    with open_repository() as repository:
        app = create_app(repository)
    click.echo(f"Open http://127.0.0.1:{port} (Ctrl+C to stop)")
    app.run(host="127.0.0.1", port=port, debug=False, load_dotenv=False)
