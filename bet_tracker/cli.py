"""Command-line interface."""

import sqlite3
from collections.abc import Callable

import click

from bet_tracker.models import (
    Bet,
    Result,
    now,
    parse_odds,
    parse_stake,
    parse_text,
    parse_timestamp,
)
from bet_tracker.repository import BetRepository

HEADERS = ("Date", "Sport", "Pick", "Book", "Line", "Odds", "Stake", "Result")
RIGHT_ALIGNED = {"Line", "Odds", "Stake"}


def ask[T](label: str, parse: Callable[[str], T], default: str | None = None) -> T:
    """Prompt until the parser accepts the answer."""

    def convert(value: str) -> T:
        try:
            return parse(value)
        except ValueError as exc:
            raise click.UsageError(f"value {exc}") from None

    return click.prompt(label, default=default, value_proc=convert)


def format_table(bets: list[Bet]) -> str:
    rows = [
        (
            f"{bet.timestamp:%Y-%m-%d}",
            bet.sport,
            bet.pick,
            bet.book,
            bet.line,
            f"{bet.american_odds:+d}",
            f"${bet.stake:,.2f}",
            bet.result.value,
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


@click.group()
def cli() -> None:
    """Log and review sports bets."""


@cli.command()
def add() -> None:
    """Prompt for a bet's details and save it."""
    bet = Bet(
        sport=ask("Sport", parse_text),
        league=ask("League", parse_text),
        event=ask("Event", parse_text),
        pick=ask("Pick", parse_text),
        book=ask("Book", parse_text),
        line=ask("Line (e.g. -1.5 or -150)", parse_text),
        american_odds=ask("American odds (e.g. -150)", parse_odds),
        stake=ask("Stake ($)", parse_stake),
        timestamp=ask("Timestamp (ISO 8601)", parse_timestamp, now().isoformat()),
        result=click.prompt(
            "Result",
            type=click.Choice([r.value for r in Result], case_sensitive=False),
            default=Result.PENDING.value,
        ),
    )
    try:
        bet_id = BetRepository().add(bet)
    except sqlite3.Error as exc:
        raise click.ClickException(f"Could not save bet: {exc}") from exc
    click.echo(f"Saved bet #{bet_id}.")


@cli.command(name="list")
def list_bets() -> None:
    """Print all saved bets."""
    try:
        bets = BetRepository().list_all()
    except sqlite3.Error as exc:
        raise click.ClickException(f"Could not read bets: {exc}") from exc
    click.echo(format_table(bets) if bets else "No bets saved yet.")
