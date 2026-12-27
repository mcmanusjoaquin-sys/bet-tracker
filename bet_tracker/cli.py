"""Command-line interface."""

import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import wraps
from pathlib import Path

import click

from bet_tracker.csv_export import to_csv
from bet_tracker.formatting import format_percent, format_profit
from bet_tracker.grader import auto_settle as settle_finished
from bet_tracker.grader import fill_closing_odds
from bet_tracker.live_scores import LiveScores
from bet_tracker.models import (
    Bet,
    BetType,
    Result,
    default_line,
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


def prompt_bet(current: Bet | None = None, bet_type: BetType | None = None) -> Bet:
    """Prompt for every field but the bet type.

    Defaults are the current bet's values if given.
    """

    def ask_text(label: str, name: str, default: str | None = None) -> str:
        return ask(label, parse_text, getattr(current, name) if current else default)

    bet = Bet(
        sport=ask_text("Sport", "sport"),
        league=ask_text("League", "league"),
        event=ask_text("Event", "event"),
        pick=ask_text("Pick", "pick"),
        book=ask_text("Book", "book"),
        line=ask_text(
            "Line (e.g. -1.5 or -150)", "line", default_line("", bet_type) or None
        ),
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
        bet_type=bet_type,
    )
    if current:
        bet.id = current.id
        bet.archived = current.archived
        closing = current.closing_odds
        bet.closing_odds = ask(
            "Closing odds ('none' to clear)",
            parse_closing_odds,
            "none" if closing is None else f"{closing:+d}",
        )
    return bet


def archive_options(command: Callable) -> Callable:
    """Add the archive flags, passed on as filter_bets' archived argument."""

    @wraps(command)
    def wrapper(include_archived: bool, archived_only: bool, **kwargs) -> None:
        if include_archived and archived_only:
            raise click.UsageError(
                "Use either --include-archived or --archived-only, not both."
            )
        archived = None if include_archived else archived_only
        command(archived=archived, **kwargs)

    for flag, text in (
        ("--archived-only", "Only include archived bets."),
        ("--include-archived", "Include archived bets as well as active ones."),
    ):
        wrapper = click.option(flag, is_flag=True, help=text)(wrapper)
    return wrapper


def format_table(bets: list[Bet], show_archived: bool = False) -> str:
    headers = HEADERS + (("Archived",) if show_archived else ())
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
        + (("yes" if bet.archived else "no",) if show_archived else ())
        for bet in bets
    ]
    widths = [max(map(len, column)) for column in zip(headers, *rows)]

    def render(cells: tuple[str, ...]) -> str:
        return "  ".join(
            cell.rjust(width) if header in RIGHT_ALIGNED else cell.ljust(width)
            for header, cell, width in zip(headers, cells, widths)
        ).rstrip()

    divider = "  ".join("-" * width for width in widths)
    return "\n".join([render(headers), divider, *map(render, rows)])


def describe(bet: Bet) -> str:
    """Return a one-line summary of a bet."""
    return (
        f"Bet #{bet.id}: {bet.timestamp:%Y-%m-%d} {bet.sport}, {bet.event}, "
        f"{bet.pick}{f' [{bet.bet_type.label}]' if bet.bet_type else ''}"
        f" at {bet.american_odds:+d} ({bet.book}), "
        f"${bet.stake:,.2f}, {bet.result.value}"
        f"{', archived' if bet.archived else ''}"
    )


def not_found(bet_id: int) -> click.ClickException:
    return click.ClickException(f"No bet with ID {bet_id}.")


@click.group()
def cli() -> None:
    """Log and review sports bets."""


@cli.command()
@click.option(
    "--bet-type",
    type=click.Choice([t.value for t in BetType], case_sensitive=False),
    help="Kind of bet. For a moneyline, the line defaults to ML.",
)
def add(bet_type: str | None) -> None:
    """Prompt for a bet's details and save it."""
    bet = prompt_bet(bet_type=BetType(bet_type) if bet_type else None)
    with open_repository() as repository:
        bet_id = repository.add(bet)
    click.echo(f"Saved bet #{bet_id}.")


@cli.command(name="list")
@archive_options
def list_bets(archived: bool | None) -> None:
    """Print saved bets, leaving out archived ones by default."""
    with open_repository() as repository:
        all_bets = repository.list_all()
    if bets := filter_bets(all_bets, archived=archived):
        click.echo(format_table(bets, show_archived=archived is None))
    else:
        click.echo("No matching bets." if all_bets else "No bets saved yet.")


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


@cli.command(name="auto-settle")
@click.option("--dry-run", is_flag=True, help="Show the results without saving them.")
def auto_settle(dry_run: bool) -> None:
    """Settle active pending bets whose games have finished.

    Uses ESPN's final scores, and only for full-game totals, spreads, and
    moneylines that are completely clear. The rest are listed with the reason.
    Closing odds are saved too, when known, for bets that have none.
    """
    with open_repository() as repository:
        bets = filter_bets(
            repository.list_all(), result=Result.PENDING, archived=False
        )
        outcome = settle_finished(repository, LiveScores(), bets, dry_run=dry_run)
    if not bets:
        click.echo("No pending bets.")
        return
    verb = "Would settle" if dry_run else "Settled"
    for bet, grade in outcome.settled:
        closing = outcome.closing.get(bet.id)
        click.echo(
            f"{verb} #{bet.id} {grade.result.value}: {bet.pick} ({grade.reason})"
            + (f", {closing}" if closing else "")
        )
    for bet, reason in outcome.skipped:
        click.echo(f"Skipped #{bet.id}: {bet.pick} ({reason})")
    count = len(outcome.settled)
    results = f" ({outcome.results()})" if count else ""
    click.echo(
        f"{verb} {count} {'bet' if count == 1 else 'bets'}{results},"
        f" skipped {len(outcome.skipped)}."
    )


@cli.command(name="fetch-closing-odds")
@click.option("--dry-run", is_flag=True, help="Show the odds without saving them.")
def fetch_closing_odds(dry_run: bool) -> None:
    """Fill in missing closing odds for active bets, settled ones included.

    Uses the closing odds ESPN lists for games that have started. They are saved
    only if the line closed where you bet it, and never replace odds already saved.
    """
    with open_repository() as repository:
        bets = filter_bets(repository.list_all(), archived=False)
        outcome = fill_closing_odds(repository, LiveScores(), bets, dry_run=dry_run)
    verb = "Would update" if dry_run else "Updated"
    for bet, closing in outcome.updated:
        click.echo(f"{verb} #{bet.id}: {bet.pick}, {closing} ({closing.provider})")
    for bet, reason in outcome.skipped:
        click.echo(f"Skipped #{bet.id}: {bet.pick} ({reason})")
    count = len(outcome.updated)
    click.echo(
        f"{verb} {count} {'bet' if count == 1 else 'bets'},"
        f" skipped {len(outcome.skipped)}."
    )
    if already := sum(bet.closing_odds is not None for bet in bets):
        click.echo(f"{already} already had closing odds.")


@cli.command()
@click.argument("bet_id", type=int)
@click.option(
    "--bet-type",
    type=click.Choice([*(t.value for t in BetType), "none"], case_sensitive=False),
    help="Change the kind of bet, or none to clear it. Kept as it is if omitted.",
)
def edit(bet_id: int, bet_type: str | None) -> None:
    """Change any of a bet's details.

    Press Enter to keep the value shown in brackets. Nothing is saved until the
    last prompt is answered.
    """
    with open_repository() as repository:
        current = repository.get(bet_id)
        if current is None:
            raise not_found(bet_id)
        new_type = current.bet_type
        if bet_type:
            new_type = None if bet_type == "none" else BetType(bet_type)
        bet = prompt_bet(current, new_type)
        if not repository.update_bet(bet):
            raise not_found(bet_id)
    click.echo(f"Updated {describe(bet)}")


@cli.command()
@click.argument("bet_id", type=int)
def archive(bet_id: int) -> None:
    """Hide a bet from the default views without deleting it."""
    set_archived(bet_id, True)


@cli.command()
@click.argument("bet_id", type=int)
def unarchive(bet_id: int) -> None:
    """Return an archived bet to the default views."""
    set_archived(bet_id, False)


def set_archived(bet_id: int, archived: bool) -> None:
    with open_repository() as repository:
        if not repository.set_archived(bet_id, archived):
            raise not_found(bet_id)
    click.echo(f"{'Archived' if archived else 'Unarchived'} bet #{bet_id}.")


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
@archive_options
def stats(sport: str | None, book: str | None, archived: bool | None) -> None:
    """Print record, profit, ROI, and average CLV."""
    with open_repository() as repository:
        bets = repository.list_all()
    bets = filter_bets(bets, sport=sport, book=book, archived=archived)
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
@click.argument(
    "output_path",
    type=click.Path(dir_okay=False, path_type=Path),
    default="bets.csv",
)
@click.option("--sport", help="Only include this sport (case-insensitive).")
@click.option("--book", help="Only include this sportsbook (case-insensitive).")
@click.option(
    "--result",
    type=click.Choice([r.value for r in Result], case_sensitive=False),
    help="Only include bets with this result.",
)
@archive_options
def export(
    output_path: Path,
    sport: str | None,
    book: str | None,
    result: str | None,
    archived: bool | None,
) -> None:
    """Write bets to a CSV file, replacing it if it exists.

    OUTPUT_PATH defaults to bets.csv in the current folder.
    """
    with open_repository() as repository:
        bets = filter_bets(
            repository.list_all(),
            sport=sport,
            book=book,
            result=Result(result) if result else None,
            archived=archived,
        )
    if output_path.resolve() == repository.db_path.resolve():
        raise click.ClickException("That is the bet database; choose another file.")
    try:
        output_path.write_text(to_csv(bets, bet_type=True), encoding="utf-8", newline="")
    except OSError as exc:
        raise click.ClickException(f"Could not write {output_path}: {exc.strerror}")
    noun = "bet" if len(bets) == 1 else "bets"
    click.echo(f"Exported {len(bets)} {noun} to {output_path}.")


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
